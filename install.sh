#!/bin/sh
# Install / upgrade the Wi-Fi capture radios + web UI on the Pi. Run as root from the
# unpacked bundle directory. Migrates the old wifi-gre-forwarder(-5g) services once.
set -eu
cd "$(dirname "$0")"

# Dependencies (already present on Kali; installed if missing on Debian/Ubuntu-based systems).
need=""
python3 -c 'import flask' 2>/dev/null || need="$need python3-flask"
command -v iw >/dev/null 2>&1 || need="$need iw"
command -v openssl >/dev/null 2>&1 || need="$need openssl"
command -v sudo >/dev/null 2>&1 || need="$need sudo"
if [ -n "$need" ]; then
  if command -v apt-get >/dev/null 2>&1; then
    echo "Installing:$need"
    apt-get update -q && apt-get install -y -q $need
  else
    echo "Missing:$need -- install these packages and re-run." >&2; exit 1
  fi
fi

id wifigre >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin wifigre
for g in video systemd-journal; do getent group "$g" >/dev/null && usermod -aG "$g" wifigre; done

install -m 755 wifi-gre-forwarder.py wifi-radio-setup.sh wifi-gre-ctl /usr/local/sbin/
install -m 644 wifi-radio@.service wifi-gre-ui.service /etc/systemd/system/
install -m 644 wifi-gre.tmpfiles /etc/tmpfiles.d/wifi-gre.conf
install -m 440 wifi-gre.sudoers /etc/sudoers.d/020-wifi-gre
visudo -cf /etc/sudoers.d/020-wifi-gre >/dev/null
install -m 644 99-unmanaged-wifi.conf /etc/NetworkManager/conf.d/99-unmanaged-wifi.conf
systemd-tmpfiles --create /etc/tmpfiles.d/wifi-gre.conf

mkdir -p /opt/wifi-gre-ui/templates /opt/wifi-gre-ui/static
install -m 644 webui/app.py webui/radios.py webui/health.py /opt/wifi-gre-ui/
install -m 644 webui/templates/*.html /opt/wifi-gre-ui/templates/
install -m 644 webui/static/* /opt/wifi-gre-ui/static/

install -d -m 750 -o wifigre -g wifigre /etc/wifi-gre
if [ ! -f /etc/wifi-gre/ui-secret ]; then
  python3 -c 'import secrets;print(secrets.token_hex(32))' > /etc/wifi-gre/ui-secret
fi
if [ ! -f /etc/wifi-gre/ui-cert.pem ]; then
  IP=$(hostname -I | awk '{print $1}')
  openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes -subj "/CN=$(hostname)" \
    -addext "subjectAltName=DNS:$(hostname),IP:${IP:-127.0.0.1}" \
    -keyout /etc/wifi-gre/ui-key.pem -out /etc/wifi-gre/ui-cert.pem 2>/dev/null
fi
NEWPW=""
if [ ! -f /etc/wifi-gre/ui-auth.json ]; then
  NEWPW=${WIFI_GRE_ADMIN_PASSWORD:-corelight}
  WIFI_GRE_PW="$NEWPW" python3 -c 'import json,os;from werkzeug.security import generate_password_hash as g;print(json.dumps({"username":"admin","hash":g(os.environ["WIFI_GRE_PW"])}))' > /etc/wifi-gre/ui-auth.json
fi

# One-time migration from the single-purpose services.
if [ ! -f /etc/wifi-gre/config.json ]; then
  (cd /opt/wifi-gre-ui && WIFI_GRE_CONF=/etc/wifi-gre python3 radios.py migrate)
  for u in wifi-gre-forwarder wifi-gre-forwarder-5g; do
    systemctl disable --now "$u" 2>/dev/null || true
    rm -f "/etc/systemd/system/$u.service"
  done
  rm -f /usr/local/sbin/wifi-mon-setup.sh /usr/local/sbin/wifi-mon-setup-usb.sh
fi
chown -R wifigre:wifigre /etc/wifi-gre
chmod 600 /etc/wifi-gre/ui-secret /etc/wifi-gre/ui-key.pem /etc/wifi-gre/ui-auth.json

nmcli general reload conf 2>/dev/null || systemctl reload NetworkManager 2>/dev/null || true
systemctl daemon-reload
for f in /etc/wifi-gre/radio-*.env; do
  [ -f "$f" ] || continue
  id=$(basename "$f" .env); id=${id#radio-}
  python3 - "$id" <<'PY' && { systemctl enable "wifi-radio@$id"; systemctl restart "wifi-radio@$id"; }
import json, sys
c = json.load(open("/etc/wifi-gre/config.json"))
sys.exit(0 if c["radios"].get(sys.argv[1], {}).get("enabled") else 1)
PY
done
systemctl enable wifi-gre-ui
systemctl restart wifi-gre-ui
echo "Web UI: https://$(hostname -I | awk '{print $1}')/"
[ -n "$NEWPW" ] && echo "Initial login: admin / $NEWPW  (change it in the UI)"
true
