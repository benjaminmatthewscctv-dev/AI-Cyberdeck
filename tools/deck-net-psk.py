#!/usr/bin/env python3
"""Make (or reuse) the DeckNet passphrase and put it everywhere the deck needs it on this PC.

  python tools/deck-net-psk.py            writes pi/deck-net/psk.local (gitignored) if missing, fills the GIGA's second WIFI_NETWORKS
                                          slot in giga/deck_input/arduino_secrets.h with { "DeckNet", <psk> }, and prints the commands
                                          for the UNO Q (nmcli) and the radar Nano (its serial console). The value itself is not printed.
"""
import os, re, secrets, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PSK_FILE = os.path.join(ROOT, "pi", "deck-net", "psk.local"); SECRETS = os.path.join(ROOT, "giga", "deck_input", "arduino_secrets.h")
AP = "DeckNet"

if os.path.exists(PSK_FILE): psk = open(PSK_FILE).read().strip()
else:
    psk = "deck-" + secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")[:14]        # 19 chars, no spaces or quotes
    open(PSK_FILE, "w").write(psk + "\n"); print("psk.local written (%d chars)" % len(psk))
s = open(SECRETS, encoding="utf-8", newline="").read()
m = re.search(r'#define WIFI_NETWORKS\s*\\\r?\n(.*?)\r?\n\r?\n', s, re.S)
if not m: sys.exit("WIFI_NETWORKS block not found in arduino_secrets.h")
block = m.group(1); nl = "\r\n" if "\r\n" in s else "\n"
entries = re.findall(r'\{\s*"([^"]*)"\s*,\s*"([^"]*)"\s*\}', block)
entries = [(a, b) for a, b in entries if a and a != AP] + [(AP, psk)]
new_block = (", \\" + nl).join('  { "%s", "%s" }' % e for e in entries)
s = s[:m.start(1)] + new_block + s[m.end(1):]
open(SECRETS, "w", encoding="utf-8", newline="").write(s)
print("arduino_secrets.h: WIFI_NETWORKS now", [a for a, _ in entries])
print("\nUNO Q (over adb from the Pi, or on the board):\n  nmcli con add type wifi ifname wlan0 con-name %s ssid %s wifi-sec.key-mgmt wpa-psk wifi-sec.psk \"$(cat psk.local)\" connection.autoconnect-priority 5" % (AP, AP))
print("radar Nano (its serial console, 115200):\n  wifi %s <psk>   then   udp 255.255.255.255 5005   then   wifi on   then   save" % AP)
