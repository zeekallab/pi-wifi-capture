#!/usr/bin/env python3
"""Offline tests for webui/radios.py using real `iw phy info` captures from the Pi."""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "webui"))
os.environ["WIFI_GRE_CONF"] = tempfile.mkdtemp()
import radios  # noqa: E402


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name)) as f:
        return radios.parse_phy_info(f.read())


MT = fixture("iw-mt7612u.txt")
BR = fixture("iw-brcmfmac.txt")
ADAPTER = {"id": "00c0cabf7d41", "mac": "00:c0:ca:bf:7d:41", "driver": "mt76x2u",
           "iface": "mon00c0cabf7d41", "caps": MT}


def raises(fn, text):
    try:
        fn()
    except ValueError as e:
        assert text in str(e), e
        return
    raise AssertionError(f"expected ValueError containing {text!r}")


def main():
    n = 0
    # Capabilities parsed from the real MT7612U output.
    assert MT["monitor"] and MT["bands"] == ["2.4", "5"], MT["bands"]
    assert MT["ht40"] == {"2.4": True, "5": True} and MT["vht"].get("5"), (MT["ht40"], MT["vht"])
    assert MT["channels"][149]["freq"] == 5745 and not MT["channels"][149]["radar"]
    assert MT["channels"][12]["no_ir"] and not MT["channels"][12]["disabled"]
    assert BR["channels"][52]["radar"] and BR["monitor"]
    n += 1
    # Width specs.
    allowed = radios.legal(MT, dfs=True)
    ws = lambda ch, w: radios.width_spec(ch, w, MT, allowed)
    assert ws(149, 20) == "149" and ws(149, 40) == "149:HT40+" and ws(153, 40) == "153:HT40-"
    assert ws(165, 40) == "165" and ws(36, 80) == "36:80MHz" and ws(48, 80) == "48:80MHz"
    assert ws(1, 40) == "1:HT40+" and ws(11, 40) == "11:HT40-" and ws(6, 80) == "6:HT40+"
    assert ws(144, 40) == "144:HT40-" and ws(140, 40) == "140:HT40+"
    nodfs = radios.legal(MT, dfs=False)
    assert 52 not in nodfs and 149 in nodfs
    assert radios.width_spec(48, 80, MT, nodfs) == "48:80MHz" and radios.width_spec(165, 80, MT, nodfs) == "165"
    assert radios.width_spec(64, 40, MT, nodfs) == "64"          # not allowed itself -> plain
    n += 1
    # Plans.
    r = radios.validate_radio({"mode": "hop", "preset": "5-drone", "width": 20}, ADAPTER)
    fixed, hop = radios.plan(r, MT)
    assert hop == ["149", "153", "157", "161", "165"] and fixed == "149", hop
    r = radios.validate_radio({"mode": "hop", "preset": "5-all", "dfs": False}, ADAPTER)
    assert all(int(h) not in radios.DFS5 for h in radios.plan(r, MT)[1])
    r = radios.validate_radio({"mode": "hop", "preset": "5-all", "dfs": True}, ADAPTER)
    assert "100" in radios.plan(r, MT)[1]
    r = radios.validate_radio({"mode": "fixed", "band": "2.4", "channel": 6, "width": 40}, ADAPTER)
    assert radios.plan(r, MT) == ("6:HT40+", [])
    n += 1
    # Validation errors.
    raises(lambda: radios.validate_radio({"mode": "fixed", "band": "5", "channel": 52}, ADAPTER), "not usable")
    raises(lambda: radios.validate_radio({"mode": "fixed", "band": "5", "channel": 6}, ADAPTER), "not in the selected band")
    raises(lambda: radios.validate_radio({"width": 30}, ADAPTER), "width")
    raises(lambda: radios.validate_radio({"dwell_ms": 50}, ADAPTER), "dwell")
    raises(lambda: radios.validate_radio({"mode": "hop", "preset": "custom", "custom": ""}, ADAPTER), "custom")
    raises(lambda: radios.validate_radio({"mode": "hop", "preset": "custom", "custom": "52, 56"}, ADAPTER), "no usable")
    raises(lambda: radios.validate_radio({"name": "x" * 40}, ADAPTER), "name")
    raises(lambda: radios.validate_radio({"name": "a;rm -rf"}, ADAPTER), "name")
    raises(lambda: radios.validate_radio({"frames": "everything"}, ADAPTER), "frame")
    raises(lambda: radios.validate_dest("10.0.0.300"), "IPv4")
    raises(lambda: radios.validate_dest("224.0.0.1"), "unicast")
    raises(lambda: radios.validate_country("usa"), "two-letter")
    raises(lambda: radios.validate_config({"radios": {"../../etc": {}}}), "bad radio id")
    assert radios.validate_radio({"mode": "hop", "preset": "custom", "custom": "1, 6 11,6"}, ADAPTER)["custom"] == [1, 6, 11]
    two4 = dict(ADAPTER, caps=dict(MT, bands=["2.4"]))
    raises(lambda: radios.validate_radio({"mode": "fixed", "band": "5", "channel": 149}, two4), "does not support")
    n += 1
    # Env rendering: quoted values, frame flags, single-channel hop collapses to fixed.
    conf = radios.default_config()
    r = radios.validate_radio({"mode": "hop", "preset": "5-drone", "frames": "all", "width": 40, "dwell_ms": 250}, ADAPTER)
    env = radios.render_env("00c0cabf7d41", ADAPTER, r, conf)
    assert 'HOP_CHANNELS="149:HT40+ 153:HT40- 157:HT40+ 161:HT40- 165"' in env, env
    assert 'KEEP_CTRL="1"' in env and 'DWELL_MS="250"' in env and 'IFACE="mon00c0cabf7d41"' in env
    assert 'STATS_FILE="/run/wifi-gre/00c0cabf7d41.json"' in env and 'DEST="10.254.200.1"' in env
    assert 'TRANSPORT="gre"' in env
    vx = radios.validate_config(dict(conf, gre={"dest": "203.0.113.10", "transport": "VXLAN"}))
    assert vx["gre"] == {"dest": "203.0.113.10", "transport": "vxlan"}
    assert 'TRANSPORT="vxlan"' in radios.render_env("00c0cabf7d41", ADAPTER, r, vx)
    assert radios.validate_config({"gre": {"dest": "1.2.3.4"}})["gre"]["transport"] == "gre"  # old configs
    raises(lambda: radios.validate_transport("ipsec"), "GRE or VXLAN")
    r = radios.validate_radio({"mode": "hop", "preset": "custom", "custom": [157]}, ADAPTER)
    assert 'HOP_CHANNELS=""' in radios.render_env("00c0cabf7d41", ADAPTER, r, conf)
    r = radios.validate_radio({"frames": "mgmt"}, ADAPTER)
    env = radios.render_env("00c0cabf7d41", ADAPTER, r, conf)
    assert 'KEEP_MGMT="1"' in env and 'KEEP_DATA="0"' in env and 'KEEP_CTRL="0"' in env
    n += 1
    # Config round trip and persistence.
    conf["radios"]["00c0cabf7d41"] = radios.validate_radio({"name": "Alfa 5 GHz", "enabled": True}, ADAPTER)
    radios.save(conf)
    again = radios.load()
    assert again == radios.validate_config(conf) and again["radios"]["00c0cabf7d41"]["name"] == "Alfa 5 GHz"
    n += 1
    print(f"PASS: {n} radio config groups (capability parsing, width specs, plans, validation, env files, persistence)")


if __name__ == "__main__":
    main()
