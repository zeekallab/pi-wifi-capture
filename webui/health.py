"""Pi health for the status panel: temperature, CPU, memory, SD space, power."""
import os
import re
import subprocess
import time

_last_cpu = None

THROTTLE_BITS = {0: "under-voltage now", 1: "CPU frequency capped now", 2: "throttled now",
                 3: "soft temperature limit now", 16: "under-voltage since boot",
                 17: "frequency capped since boot", 18: "throttled since boot",
                 19: "soft temperature limit since boot"}
# Pi 4 has no power sensor: rough model from published idle/load figures.
PI4_IDLE_W, PI4_LOAD_W = 2.7, 6.4
USB_ADAPTER_W = 1.2      # typical USB Wi-Fi adapter receiving in monitor mode
PI4_USB_BUDGET_A = 1.2   # shared across all USB ports


def _read(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def cpu_percent():
    global _last_cpu
    fields = [int(x) for x in _read("/proc/stat").split("\n", 1)[0].split()[1:]]
    if not fields:
        return None
    idle, total = fields[3] + (fields[4] if len(fields) > 4 else 0), sum(fields)
    prev, _last_cpu = _last_cpu, (idle, total)
    if not prev or total == prev[1]:
        load1 = os.getloadavg()[0]
        return round(min(100.0, load1 / (os.cpu_count() or 1) * 100), 1)
    return round(100.0 * (1 - (idle - prev[0]) / (total - prev[1])), 1)


def memory():
    info = {}
    for line in _read("/proc/meminfo").splitlines():
        k, _, v = line.partition(":")
        info[k] = int(v.split()[0]) if v.split() else 0
    total, avail = info.get("MemTotal", 0), info.get("MemAvailable", 0)
    return {"total_mb": total // 1024, "used_mb": (total - avail) // 1024,
            "percent": round(100.0 * (total - avail) / total, 1) if total else None}


def disk(path="/"):
    s = os.statvfs(path)
    total, free = s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize
    return {"total_gb": round(total / 1e9, 1), "free_gb": round(free / 1e9, 1),
            "percent": round(100.0 * (total - free) / total, 1) if total else None}


def temperature():
    t = _read("/sys/class/thermal/thermal_zone0/temp").strip()
    return round(int(t) / 1000.0, 1) if t.isdigit() else None


def _vcgencmd(*args):
    try:
        r = subprocess.run(["vcgencmd", *args], capture_output=True, text=True, timeout=3)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def throttled():
    out = _vcgencmd("get_throttled")
    m = re.search(r"0x([0-9a-fA-F]+)", out)
    if not m:
        return None
    v = int(m.group(1), 16)
    return {"raw": hex(v), "flags": [msg for bit, msg in THROTTLE_BITS.items() if v & (1 << bit)]}


def core_volts():
    m = re.search(r"([\d.]+)V", _vcgencmd("measure_volts", "core"))
    return float(m.group(1)) if m else None


def pmic_watts():
    """Real board power on a Pi 5 (PMIC ADC), else None."""
    out = _vcgencmd("pmic_read_adc")
    if not out:
        return None
    amps, volts = {}, {}
    for line in out.splitlines():
        m = re.match(r"\s*(\S+)_(A|V)\s+\S+=([\d.]+)", line)
        if m:
            (amps if m.group(2) == "A" else volts)[m.group(1)] = float(m.group(3))
    w = sum(a * volts[k] for k, a in amps.items() if k in volts)
    return round(w, 2) if w else None


def model():
    return _read("/proc/device-tree/model").strip("\x00\n ") or "unknown"


def snapshot(usb_adapters=0):
    cpu = cpu_percent()
    real = pmic_watts()
    if real is not None:
        power = {"watts": real, "estimated": False}
    else:
        est = PI4_IDLE_W + (PI4_LOAD_W - PI4_IDLE_W) * ((cpu or 0) / 100.0) + USB_ADAPTER_W * usb_adapters
        power = {"watts": round(est, 1), "estimated": True}
    usb_a = round(usb_adapters * USB_ADAPTER_W / 5.0, 2)
    return {"model": model(), "temp_c": temperature(), "cpu_percent": cpu, "memory": memory(),
            "disk": disk(), "throttled": throttled(), "core_volts": core_volts(), "power": power,
            "usb": {"adapters": usb_adapters, "est_amps": usb_a, "budget_amps": PI4_USB_BUDGET_A,
                    "over_budget": usb_a > PI4_USB_BUDGET_A},
            "uptime_s": int(float(_read("/proc/uptime", "0").split()[0])), "ts": int(time.time())}
