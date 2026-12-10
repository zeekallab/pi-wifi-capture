#!/usr/bin/env python3
"""Forward 802.11 frames from a monitor interface as GRE (proto 0x8200, raw 802.11) to DEST.

TRANSPORT=gre sends the GRE packets directly (IP protocol 47). TRANSPORT=vxlan wraps the
same Ethernet/IPv4/GRE packet in VXLAN (UDP 4789) so it survives NAT and clouds that drop
GRE, such as Azure; Zeek-side parsers unwrap it to the identical GRE stream.

GRE key flag (0x2000) is set; key = (channel MHz << 16) | (antenna signal dBm & 0xffff),
both taken from the frame's radiotap header (0 when a field is absent).
"""
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time

IFACE = os.environ.get("IFACE", "wlan0mon")
DEST = os.environ.get("DEST", "10.254.200.1")
TRANSPORT = os.environ.get("TRANSPORT", "gre").lower()
VXLAN_PORT = 4789
VXLAN_VNI = 0x8200
KEEP_MGMT = os.environ.get("KEEP_MGMT", "1") == "1"
KEEP_DATA = os.environ.get("KEEP_DATA", "1") == "1"
KEEP_CTRL = os.environ.get("KEEP_CTRL", "0") == "1"
STATS_FILE = os.environ.get("STATS_FILE", "")
STATS_EVERY = int(os.environ.get("STATS_EVERY", "60"))
STALL_SECS = int(os.environ.get("STALL_SECS", "60"))
# Optional channel hopping: space-separated channel list, each held for DWELL_MS.
# An entry may carry an iw width: "149:HT40+", "36:80MHz" (falls back to 20 MHz).
HOP_CHANNELS = os.environ.get("HOP_CHANNELS", "").split()
DWELL_MS = int(os.environ.get("DWELL_MS", "300"))

ETH_P_ALL = 0x0003
GRE_FLAGS_KEY = 0x2000
GRE_PROTO_80211 = 0x8200
RT_FLAG_FCS = 0x10
RT_FLAG_BADFCS = 0x40
IP_MTU_DISCOVER = 10
IP_PMTUDISC_DONT = 0

# Radiotap fields 0-5 of the first presence word: (bit, size, alignment).
RT_FIELDS = ((0, 8, 8), (1, 1, 1), (2, 1, 1), (3, 4, 2), (4, 2, 1), (5, 1, 1))


def radiotap_info(pkt, rt_len):
    """Return (flags, freq_mhz, signal_dbm); each is None when absent."""
    present = struct.unpack_from("<I", pkt, 4)[0]
    cursor = 8
    word = present
    while word & 0x80000000:
        if cursor + 4 > rt_len:
            return None, None, None
        word = struct.unpack_from("<I", pkt, cursor)[0]
        cursor += 4

    flags = freq = signal = None
    for bit, size, align in RT_FIELDS:
        if not present & (1 << bit):
            continue
        cursor += (-cursor) % align
        if cursor + size > rt_len:
            break
        if bit == 1:
            flags = pkt[cursor]
        elif bit == 3:
            freq = struct.unpack_from("<H", pkt, cursor)[0]
        elif bit == 5:
            signal = struct.unpack_from("<b", pkt, cursor)[0]
        cursor += size
    return flags, freq, signal


current = {"channel": os.environ.get("CHANNEL", "").split(":")[0]}


def set_channel(iface, spec):
    """iw set channel; returns the error text or ''. Width falls back to 20 MHz."""
    ch, _, width = spec.partition(":")
    cmd = ["iw", "dev", iface, "set", "channel", ch] + ([width] if width else [])
    r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if r.returncode != 0 and width:
        r = subprocess.run(cmd[:-1], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if r.returncode == 0:
        current["channel"] = ch
        return ""
    return r.stderr.decode().strip() or "failed"


def hop(iface, channels, dwell):
    """Cycle the monitor interface through channels forever (daemon thread)."""
    failures = 0
    while True:
        for spec in channels:
            err = set_channel(iface, spec)
            if err:
                failures += 1
                if failures <= 5:
                    print(f"hop to {spec} failed: {err}", file=sys.stderr, flush=True)
            time.sleep(dwell)


def write_stats(stats, rates):
    if not STATS_FILE:
        return
    tmp = STATS_FILE + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump({"ts": int(time.time()), "iface": IFACE, "channel": current["channel"],
                       **stats, **rates}, f)
        os.replace(tmp, STATS_FILE)
    except OSError:
        pass


def ipv4_checksum(h):
    s = sum(struct.unpack("!10H", h))
    s = (s >> 16) + (s & 0xffff)
    s += s >> 16
    return ~s & 0xffff


class Sender:
    """send(gre_packet) over raw GRE or VXLAN."""

    def __init__(self):
        if TRANSPORT == "vxlan":
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.IPPROTO_IP, IP_MTU_DISCOVER, IP_PMTUDISC_DONT)
            self.sock.connect((DEST, VXLAN_PORT))
            src = socket.inet_aton(self.sock.getsockname()[0])
            self.dst = socket.inet_aton(DEST)
            self.src = src
            self.prefix = (struct.pack("!B3sI", 0x08, b"\0\0\0", VXLAN_VNI << 8)
                           + bytes.fromhex("020000008200") + b"\x02\x00" + src + b"\x08\x00")
            self.ident = 0
        else:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_GRE)
            self.sock.setsockopt(socket.IPPROTO_IP, IP_MTU_DISCOVER, IP_PMTUDISC_DONT)
            self.dest = (DEST, 0)

    def send(self, gre):
        if TRANSPORT != "vxlan":
            self.sock.sendto(gre, self.dest)
            return len(gre)
        self.ident = (self.ident + 1) & 0xffff
        h = struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(gre), self.ident, 0, 64, 47, 0,
                        self.src, self.dst)
        h = h[:10] + struct.pack("!H", ipv4_checksum(h)) + h[12:]
        pkt = self.prefix + h + gre
        self.sock.send(pkt)
        return len(pkt)


def main():
    rx = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8 * 1024 * 1024)
    rx.bind((IFACE, 0))
    rx.settimeout(1.0)

    tx = Sender()

    stats = dict(rx=0, sent=0, sent_bytes=0, badfcs=0, ctrl=0, skipped=0, short=0, err=0)
    last_stats = last_rx = last_rate = time.monotonic()
    prev = dict(stats)
    write_stats(stats, {"rx_ps": 0, "sent_ps": 0, "kbps": 0})
    via = f"VXLAN udp/{VXLAN_PORT}" if TRANSPORT == "vxlan" else "GRE"
    print(f"forwarding {IFACE} -> {via} 0x8200 key=freq<<16|dBm -> {DEST} "
          f"(mgmt={KEEP_MGMT} data={KEEP_DATA} ctrl={KEEP_CTRL} stall={STALL_SECS}s)", flush=True)
    if HOP_CHANNELS:
        print(f"hopping {' '.join(HOP_CHANNELS)} every {DWELL_MS} ms", flush=True)
        threading.Thread(target=hop, args=(IFACE, HOP_CHANNELS, DWELL_MS / 1000), daemon=True).start()

    while True:
        now = time.monotonic()
        if now - last_rate >= 2:
            span = now - last_rate
            write_stats(stats, {"rx_ps": round((stats["rx"] - prev["rx"]) / span),
                                "sent_ps": round((stats["sent"] - prev["sent"]) / span),
                                "kbps": round((stats["sent_bytes"] - prev["sent_bytes"]) * 8 / span / 1000)})
            prev, last_rate = dict(stats), now
        if now - last_stats >= STATS_EVERY:
            print(" ".join(f"{k}={v}" for k, v in stats.items()), flush=True)
            last_stats = now
        if now - last_rx >= STALL_SECS:
            print(f"no frames on {IFACE} for {STALL_SECS}s; exiting for a clean restart", flush=True)
            sys.exit(1)

        try:
            pkt = rx.recv(65535)
        except socket.timeout:
            continue
        stats["rx"] += 1
        last_rx = time.monotonic()

        if len(pkt) < 8 or pkt[0] != 0:
            stats["short"] += 1
            continue
        rt_len = struct.unpack_from("<H", pkt, 2)[0]
        if rt_len < 8 or len(pkt) < rt_len + 10:
            stats["short"] += 1
            continue
        flags, freq, signal = radiotap_info(pkt, rt_len)
        if flags is not None and flags & RT_FLAG_BADFCS:
            stats["badfcs"] += 1
            continue
        frame = pkt[rt_len:]
        if flags is not None and flags & RT_FLAG_FCS:
            frame = frame[:-4]

        fc = frame[0]
        ftype = (fc >> 2) & 0x3
        subtype = fc >> 4
        if ftype == 1:
            stats["ctrl"] += 1
            if not KEEP_CTRL:
                continue
        if (ftype == 0 and not KEEP_MGMT) or (ftype == 2 and (not KEEP_DATA or subtype & 0x4)) or ftype == 3:
            stats["skipped"] += 1
            continue

        key = ((freq or 0) & 0xffff) << 16 | ((signal or 0) & 0xffff)
        try:
            n = tx.send(struct.pack("!HHI", GRE_FLAGS_KEY, GRE_PROTO_80211, key) + frame)
            stats["sent"] += 1
            stats["sent_bytes"] += n
        except OSError as e:
            stats["err"] += 1
            if stats["err"] <= 5:
                print(f"send error: {e}", file=sys.stderr, flush=True)


if __name__ == "__main__":
    main()
