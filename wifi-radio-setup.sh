#!/bin/sh
# Prepare one capture adapter for wifi-radio@<id>: find it by permanent MAC, set the
# regulatory country, put it in monitor mode and tune the first channel.
#
# Onboard Pi Wi-Fi (brcmfmac + Nexmon) needs a special sequence: its monitor vif only
# receives if wlan0 was brought up after firmware load and BEFORE the vif is created,
# and a deleted vif leaves a stale flag that only a power-cycle of the Wi-Fi SDIO host
# (fe300000.mmcnr) clears. The SD card is on fe340000.mmc and is never touched.
set -eu
case "${RADIO_ID:-}" in ([0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;; (*) echo "bad RADIO_ID"; exit 2;; esac
case "${COUNTRY:-US}" in ([A-Z][A-Z]) ;; (*) echo "bad COUNTRY"; exit 2;; esac
echo "${CHANNEL:-}" | grep -Eq '^[0-9]{1,3}(:(HT40\+|HT40-|80MHz))?$' || { echo "bad CHANNEL"; exit 2; }
MAC=$(echo "$RADIO_ID" | sed 's/../&:/g; s/:$//')

find_phy() {
  for p in /sys/class/ieee80211/phy*; do
    [ "$(cat "$p/macaddress" 2>/dev/null)" = "$MAC" ] && { basename "$p"; return 0; }
  done
  return 1
}

iw reg set "${COUNTRY:-US}" || true

i=0
until PHY=$(find_phy); do
  i=$((i + 1)); [ "$i" -gt 30 ] && { echo "adapter $MAC not found"; exit 1; }
  sleep 1
done
DRIVER=$(basename "$(readlink -f "/sys/class/ieee80211/$PHY/device/driver")")

if [ "$DRIVER" = brcmfmac ]; then
  IFACE=wlan0mon
  HOST="${WIFI_SDIO_HOST:-fe300000.mmcnr}"
  DRV=/sys/bus/platform/drivers/mmc-bcm2835
  if [ -e "$DRV/$HOST" ]; then echo "$HOST" > "$DRV/unbind"; sleep 2; fi
  echo "$HOST" > "$DRV/bind"
  i=0
  until ip link show wlan0 >/dev/null 2>&1; do
    i=$((i + 1)); [ "$i" -gt 30 ] && { echo "wlan0 did not appear"; exit 1; }
    sleep 1
  done
  iw reg set "${COUNTRY:-US}" || true
  ip link set wlan0 up
  sleep 2
  airmon-ng start wlan0 >/dev/null 2>&1 || true
  ip link show "$IFACE" >/dev/null
else
  IFACE="mon$RADIO_ID"
  if ! ip link show "$IFACE" >/dev/null 2>&1; then
    DEV=$(ls "/sys/class/ieee80211/$PHY/device/net" | head -1)
    [ -n "$DEV" ] || { echo "no network interface on $PHY"; exit 1; }
    ip link set "$DEV" down
    iw dev "$DEV" set type monitor
    ip link set "$DEV" name "$IFACE"
  else
    ip link set "$IFACE" down
    iw dev "$IFACE" set type monitor
  fi
fi

iw dev "$IFACE" set power_save off 2>/dev/null || true
ip link set "$IFACE" up
CH=${CHANNEL%%:*}; W=${CHANNEL#*:}; [ "$W" = "$CHANNEL" ] && W=""
iw dev "$IFACE" set channel "$CH" $W 2>/dev/null || iw dev "$IFACE" set channel "$CH"
iw dev "$IFACE" info | grep -E "Interface|type|channel"
