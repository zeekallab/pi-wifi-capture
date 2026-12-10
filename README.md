# Pi Wi-Fi Capture

Turn a Raspberry Pi (or another Linux box) with Wi-Fi adapters into a **passive Wi-Fi
sensor feed** for Zeek / Corelight. The Pi listens to the air, wraps every captured
802.11 frame in **GRE** or **VXLAN**, and sends it to your sensor. The sensor's Zeek
packages then log Wi-Fi networks, devices, drones and Remote ID broadcasts.

```
 Wi-Fi in the air ──► Pi (monitor-mode adapters) ──GRE or VXLAN──► Zeek / Corelight sensor ──► logs
```

A small web page on the Pi lets you pick channels, bands, hopping, and where to send
the traffic.

> **Listen only.** The Pi never transmits on Wi-Fi, joins networks or interferes with
> anything. Use it only where you are authorized to monitor; see
> [Responsible use](#responsible-use).

---

## Requirements

### Hardware
| Item | Notes |
|---|---|
| **Raspberry Pi 4** (4 GB or 8 GB) | What this was built and tested on |
| **Official Pi USB-C power supply** (5.1 V / 3 A) | Weaker supplies cause undervoltage once USB adapters are plugged in |
| **microSD card**, 32 GB or larger | A good-quality card; a failing card makes the system read-only |
| **Wired Ethernet** for the Pi | The forwarded traffic goes out the Ethernet port |
| **Alfa AWUS036ACM** USB Wi-Fi adapter (MediaTek MT7612U) — recommended | 2.4 + 5 GHz, two antennas, works out of the box on Linux |
| Pi's built-in Wi-Fi (optional second radio) | Works in monitor mode thanks to the Nexmon firmware included in Kali's Pi image |

More adapters can be added; each appears as its own card in the web page. With three
or more USB adapters, use a powered USB hub.

### Software (download yourself, not hosted here)
| Item | Where |
|---|---|
| **Kali Linux for Raspberry Pi 4 (arm64)** | [kali.org/get-kali → ARM](https://www.kali.org/get-kali/#kali-arm) |
| An SD-card flasher, e.g. **Raspberry Pi Imager** or **balenaEtcher** | [raspberrypi.com/software](https://www.raspberrypi.com/software/) · [etcher.balena.io](https://etcher.balena.io/) |

Everything else (Python, Flask, `iw`, `airmon-ng`, OpenSSL, git) is in the Kali image; the installer adds anything missing on Debian/Ubuntu-based systems.

### Sensor side
| Item | Notes |
|---|---|
| A Zeek or Corelight sensor that receives the traffic | On a mirror/SPAN port, or a monitor interface you can send to directly |
| **[drone-detector](https://github.com/zeekallab/drone-detector)** v0.19.0 or later | Drone, Remote ID and drone Wi-Fi findings → `drone.log` |
| **[wifi-telemetry](https://github.com/zeekallab/wifi-telemetry)** v0.4.0 or later | Wi-Fi networks, devices and disconnect bursts → `wifi.log`, `wifi_devices.log`, `wifi_findings.log` |

Older package versions only accept plain GRE sent to `10.254.200.1` and don't understand VXLAN.

### Other Linux machines
The Alfa uses a standard Linux driver (`mt76x2u`), so a regular Kali, Debian or Ubuntu
machine with the Alfa should also work. This has **not been tested** yet, and the
health panel shows Pi-specific readings (temperature via `vcgencmd`, a Pi 4 power
estimate) that won't mean much elsewhere. In a virtual machine, pass the USB adapter
through to the VM.

---

## Quick start

1. **Flash Kali** onto the SD card, boot the Pi with Ethernet connected, and log in
   (Kali's default user is `kali` / `kali`; change it with `passwd`).
2. **Plug in the Alfa adapter** (preferably before booting).
3. **Install:**
   ```bash
   git clone https://github.com/zeekallab/pi-wifi-capture.git
   cd pi-wifi-capture
   sudo sh install.sh
   ```
   The installer prints the web address when it finishes.
4. **Open the web page:** `https://<pi-ip-address>/` (plain `http://` redirects).
   Your browser warns about the certificate because it is self-signed; continue anyway.
5. **Sign in** with `admin` / `corelight`, then **change the password right away**
   (Change password button).
6. **Set up the output** (top of the page): choose **GRE** or **VXLAN**, enter the
   **destination IP**, press **Apply global settings**. See [Choosing GRE or VXLAN](#choosing-gre-or-vxlan).
7. **Set up each adapter** (one card per adapter), press **Apply**, and watch the
   frames-per-second counter on the card start moving.

To upgrade later: `cd pi-wifi-capture && git pull && sudo sh install.sh`. Your settings are kept.

---

## Using the web page

**Top-right panel:** Pi temperature, CPU, memory, SD-card space, power and USB budget.
"Supply" turns red if the Pi reports undervoltage. A Pi 4 has no power sensor, so power
is an estimate.

**Global settings**
| Setting | What it does |
|---|---|
| Country | Sets which channels are legal. Set it to where the Pi is. |
| GRE / VXLAN | How frames are sent to the sensor (all adapters use the same choice) |
| Destination IP | Where the frames are sent |
| Export / Import config | Save the whole setup to a file, or load it on another Pi |

**Each adapter card**
| Setting | Choices | Tip |
|---|---|---|
| Mode | Fixed channel, or hop across channels | Hopping covers more channels but watches each one only part of the time |
| Band / channel | 2.4 GHz or 5 GHz, then a channel | Only channels the adapter supports and your country allows are listed |
| Channel set (hopping) | 2.4 GHz 1/6/11 · 2.4 GHz all · 5.8 GHz drone band 149–165 · 5 GHz without radar · all 5 GHz · everything · custom | The card shows how many channels it will cycle and how long a full cycle takes |
| Time on each channel | 100 ms – 2 s | 300 ms is a good default |
| Channel width | 20 / 40 / 80 MHz | Wider catches wide data traffic; 20 MHz is fine for drone and Remote ID detection |
| Radar (DFS) channels | Off / On | Leave off for drone work; drones rarely use radar channels |
| Frames to forward | Management only · Management + data · All incl. control | **Management + data** is recommended. Management only uses the least bandwidth; control frames add a lot of traffic for little gain |

**Suggested starting point with two radios:** Alfa hopping **2.4 GHz 1/6/11**, built-in
Wi-Fi hopping the **5.8 GHz drone band**, both at 20 MHz, Management + data.

Start/Stop buttons and **Show log** on each card help when something looks wrong.

---

## Choosing GRE or VXLAN

| | **GRE** | **VXLAN** |
|---|---|---|
| Sent as | IP protocol 47 | UDP port 4789 |
| Use when | The sensor is on the same local network, e.g. it watches a mirror/SPAN port | Traffic must cross NAT, the internet or a cloud. **Azure drops GRE**, so use VXLAN for Azure sensors |
| Firewall rule needed | Allow GRE (protocol 47) | Allow UDP 4789 |

**Destination IP options**
- **Sensor on a mirror port:** send to any address whose traffic passes the mirrored
  switch port. A spare, unused address that your router discards works well (for example
  a blackhole route); the sensor still sees the packets on the mirror.
- **Sensor you can reach directly:** send to the sensor's monitor-interface IP. For a
  cloud sensor that's its public IP or its private IP over a VPN/peering.

The Pi only sends; it never needs a reply.

---

## Check that it works

**On the Pi**
```bash
systemctl status 'wifi-radio@*' wifi-gre-ui      # all should be "active (running)"
sudo tcpdump -ni eth0 -c 20 'ip proto 47 or udp port 4789'   # frames leaving the Pi
```

**On the sensor** (after a few minutes), look for new entries in `wifi.log` and
`wifi_devices.log`; drones and Remote ID appear in `drone.log`. In Splunk with the
Corelight app, for example:
```
index=<your-corelight-index> sourcetype=corelight_wifi | stats count by ssid band
```

---

## Checklist

**Build**
- [ ] Pi 4 with the official power supply, wired Ethernet, 32 GB+ SD card
- [ ] Kali for Raspberry Pi flashed, booted, default password changed
- [ ] Alfa AWUS036ACM plugged in (shows as `0e8d:7612` in `lsusb`)
- [ ] `sudo sh install.sh` completed and printed the web address
- [ ] Web page opens; `admin` password changed

**Configure**
- [ ] Country set
- [ ] GRE or VXLAN chosen, destination IP entered, global settings applied
- [ ] Each adapter configured and showing frames per second
- [ ] Config exported as a backup

**Sensor**
- [ ] drone-detector ≥ 0.19.0 and wifi-telemetry ≥ 0.4.0 loaded
- [ ] Network path allows GRE (protocol 47) or UDP 4789 to the sensor
- [ ] `wifi.log` / `wifi_devices.log` filling in

**Health**
- [ ] Health panel shows no undervoltage
- [ ] Temperature below about 70 °C

---

## Troubleshooting

| Problem | Try this |
|---|---|
| **Browser can't open the page, but ping works** (Mac + Chrome shows `ERR_ADDRESS_UNREACHABLE`) | macOS is blocking the browser from your local network: System Settings → Privacy & Security → **Local Network** → enable your browser, then quit and reopen it. Or try Safari. |
| Certificate warning | Expected; the certificate is self-signed. Continue to the site. |
| Adapter card missing | Check `lsusb` and `iw dev`. Plug USB adapters in before boot; hot-plugging can upset the Pi's USB. |
| Card shows 0 frames per second | Try a busy channel (2.4 GHz channel 6), check the card's log, press Restart all. |
| Built-in Wi-Fi hears nothing | Press Start on its card; the service power-cycles the chip and retries automatically. |
| "Supply" shows undervoltage | Use the official power supply; with several USB adapters add a powered hub. |
| Nothing in the sensor logs | Check the package versions above, the firewall rule (GRE or UDP 4789), and that the destination IP is reachable or crosses the mirror. Azure needs VXLAN. |
| Forgot the web password | `sudo rm /etc/wifi-gre/ui-auth.json && sudo sh install.sh` resets it to `admin` / `corelight` (settings are kept). |

---

## What the installer changes

| Item | Location |
|---|---|
| Forwarder, adapter setup script, root helper | `/usr/local/sbin/` (`wifi-gre-forwarder.py`, `wifi-radio-setup.sh`, `wifi-gre-ctl`) |
| One service per adapter, named after its MAC | `wifi-radio@<mac>.service` |
| Web page service (HTTPS 443, HTTP 80 redirect) | `wifi-gre-ui.service`, code in `/opt/wifi-gre-ui/` |
| Settings, certificate, login | `/etc/wifi-gre/` |
| System user that runs the web page | `wifigre` (may only run `wifi-gre-ctl` through sudo) |
| NetworkManager rule: leave Wi-Fi adapters alone | `/etc/NetworkManager/conf.d/99-unmanaged-wifi.conf` |

Nothing is changed on the adapters themselves: no firmware flashing or driver changes.
Monitor mode, channel and power-save settings are applied each time a radio starts
and are undone by unplugging or rebooting.

**Uninstall**
```bash
for f in /etc/wifi-gre/radio-*.env; do id=$(basename "$f" .env); sudo systemctl disable --now "wifi-radio@${id#radio-}"; done
sudo systemctl disable --now wifi-gre-ui
sudo rm -rf /opt/wifi-gre-ui /etc/wifi-gre /etc/systemd/system/wifi-gre-ui.service \
  /etc/systemd/system/wifi-radio@.service /etc/sudoers.d/020-wifi-gre \
  /etc/tmpfiles.d/wifi-gre.conf /etc/NetworkManager/conf.d/99-unmanaged-wifi.conf \
  /usr/local/sbin/wifi-gre-forwarder.py /usr/local/sbin/wifi-radio-setup.sh /usr/local/sbin/wifi-gre-ctl
sudo userdel wifigre
sudo systemctl daemon-reload
```

---

## Good to know
- **Encrypted Wi-Fi stays encrypted.** The sensor sees network names, devices, signal
  and traffic volume, never the contents of encrypted traffic.
- **Wi-Fi 6 data** isn't decoded by the Alfa (a Wi-Fi 5 adapter); management frames
  (beacons, probes, Remote ID) still are, so drone detection is unaffected.
- **Not Wi-Fi, not seen:** DJI's own video link, analog FPV video and Bluetooth Remote ID.
- **The feed isn't encrypted.** Over the internet, use a VPN or keep it on networks you trust.
- **Broadcast fields are claims.** Network names and Remote ID positions can be spoofed.

## Responsible use
Monitor only airspace and networks you own or are authorized to monitor, and follow
local law. Wi-Fi metadata and Remote ID broadcasts can reveal where people and their
devices are; collect only what you need (for example "Management only" frames).

---

## Files in this repository
| File | Purpose |
|---|---|
| `install.sh` | Installs or upgrades everything |
| `wifi-gre-forwarder.py` | Captures frames and sends them as GRE or VXLAN |
| `wifi-radio-setup.sh` | Prepares one adapter: monitor mode, country, first channel |
| `wifi-radio@.service` | Service template, one instance per adapter |
| `wifi-gre-ctl` | Small root helper the web page uses to start/stop radios |
| `webui/` | The web page (Python Flask) |
| `wifi-gre-ui.service`, `wifi-gre.sudoers`, `wifi-gre.tmpfiles`, `99-unmanaged-wifi.conf` | System configuration files |
| `tests/` | Offline tests: `python3 tests/test_radios.py` |

## Technical notes
- GRE uses protocol type `0x8200` with raw 802.11 (radiotap header removed). The GRE key
  carries channel frequency in MHz (high 16 bits) and signal in dBm (low 16 bits).
- VXLAN (UDP 4789, VNI `0x8200`) wraps that same Ethernet/IPv4/GRE packet, so the sensor
  sees an identical stream either way.
- The built-in Pi Wi-Fi (Broadcom, Nexmon firmware) needs a special start sequence, which
  `wifi-radio-setup.sh` handles automatically.
