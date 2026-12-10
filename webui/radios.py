"""Wi-Fi capture radios: adapter discovery, capabilities, presets, validation and
per-radio environment files for the wifi-radio@<id> systemd units.

An adapter is identified by its permanent MAC (/sys/class/ieee80211/phyN/macaddress);
its id is that MAC without colons, so settings follow the adapter across reboots and
USB ports.
"""
import copy
import glob
import ipaddress
import json
import os
import re
import subprocess

CONF_DIR = os.environ.get("WIFI_GRE_CONF", "/etc/wifi-gre")
CONF_FILE = os.path.join(CONF_DIR, "config.json")
RUN_DIR = os.environ.get("WIFI_GRE_RUN", "/run/wifi-gre")
CTL = os.environ.get("WIFI_GRE_CTL", "/usr/local/sbin/wifi-gre-ctl")

CH24 = list(range(1, 15))
CH5 = [36, 40, 44, 48, 52, 56, 60, 64, 100, 104, 108, 112, 116, 120, 124, 128,
       132, 136, 140, 144, 149, 153, 157, 161, 165, 169, 173, 177]
DFS5 = set(range(52, 145))  # fallback when iw does not mark radar channels

PRESETS = {
    "24-1-6-11": {"label": "2.4 GHz 1 / 6 / 11", "channels": [1, 6, 11]},
    "24-all": {"label": "2.4 GHz all channels", "channels": CH24},
    "5-drone": {"label": "5.8 GHz drone band 149-165", "channels": [149, 153, 157, 161, 165]},
    "5-nondfs": {"label": "All 5 GHz without radar channels",
                 "channels": [36, 40, 44, 48, 149, 153, 157, 161, 165]},
    "5-all": {"label": "All 5 GHz", "channels": CH5},
    "everything": {"label": "Everything (2.4 + 5 GHz)", "channels": CH24 + CH5},
    "custom": {"label": "Custom list", "channels": []},
}
FRAMES = {"mgmt": (1, 0, 0), "mgmt+data": (1, 1, 0), "all": (1, 1, 1)}  # mgmt, data, ctrl
WIDTHS = (20, 40, 80)
VHT80_BLOCKS = (36, 52, 100, 116, 132, 149)
COUNTRIES = ["US", "CA", "MX", "BR", "GB", "IE", "DE", "FR", "NL", "BE", "ES", "IT", "PT",
             "CH", "AT", "SE", "NO", "DK", "FI", "PL", "CZ", "IL", "AE", "SA", "IN", "SG",
             "JP", "KR", "TW", "HK", "AU", "NZ", "ZA"]
DEFAULT_DEST = "10.254.200.1"
TRANSPORTS = ("gre", "vxlan")

ID_RE = re.compile(r"^[0-9a-f]{12}$")
FREQ_RE = re.compile(r"\*\s+(\d+)(?:\.\d+)?\s+MHz\s+\[(\d+)\](.*)")


# ---------------------------------------------------------------- capabilities
def parse_phy_info(text):
    """Parse `iw phy X info` into bands, channels and width support."""
    caps = {"monitor": False, "bands": [], "channels": {}, "ht40": {}, "vht": {}}
    band = None
    in_modes = False
    for raw in text.splitlines():
        line = raw.strip()
        if raw.startswith("\tSupported interface modes"):
            in_modes = True
            continue
        if in_modes:
            if line.startswith("*"):
                if line[1:].strip() == "monitor":
                    caps["monitor"] = True
                continue
            in_modes = False
        m = re.match(r"\tBand (\d+):", raw)
        if m:
            band = m.group(1)
            continue
        if band is None:
            continue
        if "HT20/HT40" in line:
            caps["ht40"][band] = True
        if line.startswith("VHT Capabilities"):
            caps["vht"][band] = True
        m = FREQ_RE.search(line)
        if m:
            freq, ch, rest = int(m.group(1)), int(m.group(2)), m.group(3)
            if not (2400 <= freq < 2500 or 5000 <= freq < 5900):
                continue  # ignore 6 GHz / 60 GHz: not handled by this forwarder
            b = "2.4" if freq < 3000 else "5"
            caps["channels"][ch] = {"freq": freq, "band": b,
                                    "disabled": "disabled" in rest,
                                    "radar": "radar detection" in rest or (b == "5" and ch in DFS5),
                                    "no_ir": "no IR" in rest}
    # Map iw band numbers to 2.4/5 by their channels.
    by_num = {}
    band = None
    for raw in text.splitlines():
        m = re.match(r"\tBand (\d+):", raw)
        if m:
            band = m.group(1)
        m2 = FREQ_RE.search(raw.strip())
        if band and m2:
            by_num.setdefault(band, "2.4" if int(m2.group(1)) < 3000 else "5")
    caps["ht40"] = {by_num[k]: v for k, v in caps["ht40"].items() if k in by_num}
    caps["vht"] = {by_num[k]: v for k, v in caps["vht"].items() if k in by_num}
    caps["bands"] = sorted({c["band"] for c in caps["channels"].values() if not c["disabled"]},
                           key=lambda b: float(b))
    return caps


def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def discover():
    """Present adapters keyed by id."""
    found = {}
    for p in sorted(glob.glob("/sys/class/ieee80211/phy*")):
        mac = _read(os.path.join(p, "macaddress")).lower()
        if not re.match(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$", mac):
            continue
        rid = mac.replace(":", "")
        phy = os.path.basename(p)
        driver = os.path.basename(os.path.realpath(os.path.join(p, "device", "driver")))
        dev = os.path.realpath(os.path.join(p, "device"))
        try:
            info = subprocess.run(["iw", "phy", phy, "info"], capture_output=True, text=True,
                                  timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            info = ""
        found[rid] = {"id": rid, "mac": mac, "phy": phy, "driver": driver,
                      "bus": "usb" if "/usb" in dev else "onboard",
                      "netdevs": sorted(os.listdir(os.path.join(p, "device", "net")))
                      if os.path.isdir(os.path.join(p, "device", "net")) else [],
                      "iface": monitor_iface(rid, driver),
                      "caps": parse_phy_info(info)}
    return found


def monitor_iface(rid, driver):
    # Nexmon (onboard brcmfmac) uses airmon-ng's wlan0mon; others are renamed mon<id>.
    return "wlan0mon" if driver == "brcmfmac" else "mon" + rid


def reg_country():
    try:
        out = subprocess.run(["iw", "reg", "get"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(r"country (\w\w):", out)
    return m.group(1) if m else ""


# ---------------------------------------------------------------- channel logic
def legal(caps, dfs):
    out = []
    for ch, c in caps["channels"].items():
        if c["disabled"] or (c["radar"] and not dfs):
            continue
        out.append(ch)
    return sorted(out)


def width_spec(ch, width, caps, allowed):
    """iw channel argument (e.g. '149', '149:HT40+', '36:80MHz'); falls back to 20 MHz
    when the adapter or the channel layout does not allow the requested width."""
    info = caps["channels"].get(ch)
    if not info or width == 20:
        return str(ch)
    band = info["band"]
    if band == "2.4":
        if not caps["ht40"].get("2.4"):
            return str(ch)
        if ch <= 7 and ch + 4 in allowed:
            return f"{ch}:HT40+"
        if ch >= 5 and ch - 4 in allowed:
            return f"{ch}:HT40-"
        return str(ch)
    if width == 80 and caps["vht"].get("5"):
        for start in VHT80_BLOCKS:
            block = [start + 4 * i for i in range(4)]
            if ch in block and all(b in allowed for b in block):
                return f"{ch}:80MHz"
    if caps["ht40"].get("5"):
        # 40 MHz pairs: 36+40, 44+48, ... 140+144, then 149+153, 157+161 (165 has none).
        if 36 <= ch <= 144:
            base = 36
        elif 149 <= ch <= 161:
            base = 149
        else:
            return str(ch)
        low = ((ch - base) // 4) % 2 == 0
        partner = ch + 4 if low else ch - 4
        if partner in allowed:
            return f"{ch}:{'HT40+' if low else 'HT40-'}"
    return str(ch)


def plan(radio_conf, caps):
    """(fixed channel spec, hop list) for a radio config; raises ValueError if empty."""
    allowed = legal(caps, radio_conf["dfs"])
    width = radio_conf["width"]
    if radio_conf["mode"] == "fixed":
        ch = radio_conf["channel"]
        if ch not in allowed:
            raise ValueError(f"channel {ch} is not usable on this adapter with these settings")
        return width_spec(ch, width, caps, allowed), []
    chans = radio_conf["custom"] if radio_conf["preset"] == "custom" else PRESETS[radio_conf["preset"]]["channels"]
    hop = [width_spec(c, width, caps, allowed) for c in chans if c in allowed]
    if not hop:
        raise ValueError("no usable channels in this list for this adapter (check band support, country and radar setting)")
    return hop[0], hop


# ---------------------------------------------------------------- config
def default_radio(adapter=None):
    bands = (adapter or {}).get("caps", {}).get("bands", ["2.4"])
    five = "5" in bands
    return {"name": "", "enabled": False, "mode": "fixed", "band": "5" if five else "2.4",
            "channel": 149 if five else 6, "width": 20, "preset": "5-drone" if five else "24-1-6-11",
            "custom": [], "dwell_ms": 300, "dfs": False, "frames": "mgmt+data"}


def default_config():
    return {"version": 1, "country": "US", "gre": {"dest": DEFAULT_DEST, "transport": "gre"},
            "radios": {}}


def load():
    try:
        with open(CONF_FILE) as f:
            conf = json.load(f)
    except (OSError, ValueError):
        conf = default_config()
    return validate_config(conf)


def save(conf):
    tmp = CONF_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(conf, f, indent=2, sort_keys=True)
    os.replace(tmp, CONF_FILE)


def validate_country(c):
    c = str(c).upper()
    if not re.match(r"^[A-Z]{2}$", c) or c == "00":
        raise ValueError("country must be a two-letter code")
    return c


def validate_dest(d):
    try:
        ip = ipaddress.IPv4Address(str(d).strip())
    except ValueError:
        raise ValueError("GRE destination must be an IPv4 address")
    if ip.is_multicast or ip.is_unspecified or ip.is_loopback or str(ip) == "255.255.255.255":
        raise ValueError("GRE destination must be a unicast address")
    return str(ip)


def validate_transport(t):
    t = str(t).lower()
    if t not in TRANSPORTS:
        raise ValueError("transport must be GRE or VXLAN")
    return t


def validate_radio(r, adapter=None):
    """Normalise and check one radio config (adapter caps checked when present)."""
    if not isinstance(r, dict):
        raise ValueError("radio settings must be an object")
    base = default_radio(adapter)
    out = copy.deepcopy(base)
    name = str(r.get("name", "")).strip()
    if len(name) > 32 or not re.match(r"^[\w .,()+/-]*$", name):
        raise ValueError("name: up to 32 letters, digits, spaces or . , ( ) + / -")
    out["name"] = name
    out["enabled"] = bool(r.get("enabled", base["enabled"]))
    out["mode"] = r.get("mode", base["mode"])
    if out["mode"] not in ("fixed", "hop"):
        raise ValueError("mode must be fixed or hop")
    out["band"] = str(r.get("band", base["band"]))
    if out["band"] not in ("2.4", "5"):
        raise ValueError("band must be 2.4 or 5")
    try:
        out["channel"] = int(r.get("channel", base["channel"]))
        out["width"] = int(r.get("width", base["width"]))
        out["dwell_ms"] = int(r.get("dwell_ms", base["dwell_ms"]))
    except (TypeError, ValueError):
        raise ValueError("channel, width and dwell must be numbers")
    if out["width"] not in WIDTHS:
        raise ValueError("width must be 20, 40 or 80 MHz")
    if not 100 <= out["dwell_ms"] <= 2000:
        raise ValueError("dwell must be 100-2000 ms")
    out["preset"] = r.get("preset", base["preset"])
    if out["preset"] not in PRESETS:
        raise ValueError("unknown preset")
    custom = r.get("custom", [])
    if isinstance(custom, str):
        custom = [c for c in re.split(r"[\s,]+", custom) if c]
    try:
        custom = [int(c) for c in custom]
    except (TypeError, ValueError):
        raise ValueError("custom channels must be numbers")
    if len(custom) > 64 or any(c not in CH24 + CH5 for c in custom):
        raise ValueError("custom channels must be valid 2.4/5 GHz channel numbers (max 64)")
    out["custom"] = list(dict.fromkeys(custom))
    if out["preset"] == "custom" and out["mode"] == "hop" and not out["custom"]:
        raise ValueError("enter at least one custom channel")
    out["dfs"] = bool(r.get("dfs", base["dfs"]))
    out["frames"] = r.get("frames", base["frames"])
    if out["frames"] not in FRAMES:
        raise ValueError("unknown frame selection")
    if out["mode"] == "fixed":
        band_of = "2.4" if out["channel"] <= 14 else "5"
        if band_of != out["band"]:
            raise ValueError("channel is not in the selected band")
    if adapter is not None:
        caps = adapter["caps"]
        if out["mode"] == "fixed" and out["band"] not in caps["bands"]:
            raise ValueError(f"this adapter does not support {out['band']} GHz")
        plan(out, caps)  # raises if nothing usable
    return out


def validate_config(conf, adapters=None):
    if not isinstance(conf, dict):
        raise ValueError("config must be a JSON object")
    out = default_config()
    out["country"] = validate_country(conf.get("country", "US"))
    out["gre"]["dest"] = validate_dest((conf.get("gre") or {}).get("dest", DEFAULT_DEST))
    out["gre"]["transport"] = validate_transport((conf.get("gre") or {}).get("transport", "gre"))
    radios = conf.get("radios") or {}
    if not isinstance(radios, dict) or len(radios) > 16:
        raise ValueError("radios must be an object (max 16)")
    for rid, r in radios.items():
        if not ID_RE.match(str(rid)):
            raise ValueError(f"bad radio id {rid!r}")
        try:
            out["radios"][rid] = validate_radio(r, (adapters or {}).get(rid))
        except ValueError as e:
            raise ValueError(f"radio {rid}: {e}")
    return out


# ---------------------------------------------------------------- env files
def render_env(rid, adapter, radio, conf):
    fixed, hop = plan(radio, adapter["caps"])
    mgmt, data, ctrl = FRAMES[radio["frames"]]
    lines = {
        "RADIO_ID": rid,
        "RADIO_MAC": adapter["mac"],
        "DRIVER": adapter["driver"],
        "IFACE": adapter["iface"],
        "COUNTRY": conf["country"],
        "CHANNEL": fixed,
        "HOP_CHANNELS": " ".join(hop) if radio["mode"] == "hop" and len(hop) > 1 else "",
        "DWELL_MS": str(radio["dwell_ms"]),
        "DEST": conf["gre"]["dest"],
        "TRANSPORT": conf["gre"]["transport"],
        "KEEP_MGMT": str(mgmt), "KEEP_DATA": str(data), "KEEP_CTRL": str(ctrl),
        "STATS_EVERY": "60", "STALL_SECS": "60",
        "STATS_FILE": os.path.join(RUN_DIR, rid + ".json"),
    }
    return "".join(f'{k}="{v}"\n' for k, v in lines.items())


def write_env(rid, adapter, radio, conf):
    path = os.path.join(CONF_DIR, f"radio-{rid}.env")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(render_env(rid, adapter, radio, conf))
    os.replace(tmp, path)


def ctl(verb, rid=""):
    args = ["sudo", "-n", CTL, verb] + ([rid] if rid else [])
    r = subprocess.run(args, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"{verb} failed")


def apply_radio(rid, adapter, radio, conf):
    """Write the env file and start/stop the unit to match radio['enabled']."""
    if radio["enabled"]:
        write_env(rid, adapter, radio, conf)
        ctl("enable", rid)
        ctl("restart", rid)
    else:
        ctl("disable", rid)


def unit_state(rid):
    try:
        r = subprocess.run(["systemctl", "is-active", f"wifi-radio@{rid}"],
                           capture_output=True, text=True, timeout=5)
        return r.stdout.strip() or "unknown"
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"


def stats(rid):
    try:
        with open(os.path.join(RUN_DIR, rid + ".json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def logs(rid, n=40):
    r = subprocess.run(["journalctl", "-u", f"wifi-radio@{rid}", "-n", str(n), "--no-pager",
                        "-o", "short-iso"], capture_output=True, text=True, timeout=10)
    return r.stdout or r.stderr


# ---------------------------------------------------------------- migration
def _env(path):
    out = {}
    for line in _read(path).splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"')
    return out


def migrate():
    """Build config.json from the old single-purpose services, if any."""
    conf = default_config()
    adapters = discover()
    old24 = _env("/etc/default/wifi-gre-forwarder")
    old5 = _env("/etc/default/wifi-gre-forwarder-5g")
    if old24.get("DEST") or old5.get("DEST"):
        conf["gre"]["dest"] = validate_dest(old24.get("DEST") or old5.get("DEST"))
    for rid, a in adapters.items():
        r = default_radio(a)
        if a["driver"] == "brcmfmac" and old24:
            r.update(name="Onboard 2.4 GHz", enabled=True, mode="fixed", band="2.4",
                     channel=int(old24.get("CHANNEL", "6")))
        elif a["driver"] == "mt76x2u" and old5:
            hop = [int(c) for c in old5.get("HOP_CHANNELS", "").split()]
            r.update(name="Alfa 5 GHz", enabled=True, dwell_ms=int(old5.get("DWELL_MS", "300")))
            match = [k for k, p in PRESETS.items() if p["channels"] == hop]
            if hop and match:
                r.update(mode="hop", preset=match[0])
            elif hop:
                r.update(mode="hop", preset="custom", custom=hop)
            else:
                r.update(mode="fixed", band="5", channel=int(old5.get("CHANNEL", "149")))
        conf["radios"][rid] = validate_radio(r, a)
    return conf, adapters


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["migrate"]:
        if os.path.exists(CONF_FILE):
            print("config exists; not migrating")
            sys.exit(0)
        conf, adapters = migrate()
        save(conf)
        for rid, r in conf["radios"].items():
            if r["enabled"]:
                write_env(rid, adapters[rid], r, conf)
                print("enabled", rid, r["name"])
    elif sys.argv[1:] == ["discover"]:
        print(json.dumps(discover(), indent=2, default=str))
