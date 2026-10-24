#!/usr/bin/env python3
"""phone_pair.py NAME PASSWORD [SECONDS] - QR-code pairing of a phone's Wireless debugging with this Pi's adb.

The QR the phone scans (Developer options > Wireless debugging > Pair device with QR code) is WIFI:T:ADB;S:<NAME>;P:<PASSWORD>;;
After the scan the phone advertises _adb-tls-pairing._tcp with that NAME; this script finds it on mDNS, runs
`adb pair ip:port PASSWORD`, then finds the phone's _adb-tls-connect._tcp service and `adb connect`s to it (phone_screen.py
then switches it to the hotspot-proof listener). Runs from ~/phone-screen/venv (zeroconf)."""
import socket, subprocess, sys, time
from zeroconf import Zeroconf, ServiceBrowser

name, password = sys.argv[1], sys.argv[2]; limit = float(sys.argv[3]) if len(sys.argv) > 3 else 600
found = {}
class L:
    def __init__(self, kind): self.kind = kind
    def add_service(self, zc, t, n):
        info = zc.get_service_info(t, n, 3000)
        if info and info.addresses: found.setdefault(self.kind, {})[n] = (socket.inet_ntoa(info.addresses[0]), info.port)
    def update_service(self, zc, t, n): self.add_service(zc, t, n)
    def remove_service(self, zc, t, n): pass

zc = Zeroconf()
ServiceBrowser(zc, "_adb-tls-pairing._tcp.local.", L("pair"))
ServiceBrowser(zc, "_adb-tls-connect._tcp.local.", L("connect"))
t0 = time.time(); paired = None
print("waiting for the phone to scan the QR (service name %s)" % name, flush=True)
while time.time() - t0 < limit and not paired:
    for n, (ip, port) in list((found.get("pair") or {}).items()):
        if n.startswith(name):
            r = subprocess.run(["adb", "pair", "%s:%d" % (ip, port), password], capture_output=True, text=True, timeout=30)
            print("adb pair %s:%d -> %s" % (ip, port, (r.stdout + r.stderr).strip()), flush=True)
            if "Successfully paired" in r.stdout + r.stderr: paired = ip
            break
    time.sleep(0.5)
if not paired: print("no pairing within %d s" % limit); zc.close(); sys.exit(1)
t1 = time.time()
while time.time() - t1 < 30:                                  # the phone's debug service on the same address
    for n, (ip, port) in list((found.get("connect") or {}).items()):
        if ip == paired:
            r = subprocess.run(["adb", "connect", "%s:%d" % (ip, port)], capture_output=True, text=True, timeout=15)
            print("adb connect %s:%d -> %s" % (ip, port, (r.stdout + r.stderr).strip()), flush=True); zc.close(); sys.exit(0)
    time.sleep(0.5)
print("paired, but the phone's debug service did not show up: phone_screen will pick it up"); zc.close()
