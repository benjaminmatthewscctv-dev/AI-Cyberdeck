#!/usr/bin/env python3
"""decklink_pair.py - pair the cyberdeck's Wio Tracker L1 with the DeckLink mobile node, using the mobile's own firmware.

DeckLink's source (and its include/secrets.h key) is not on this PC, so the deck node gets an exact copy of the firmware the
mobile node runs: the Adafruit UF2 bootloader exposes it as CURRENT.UF2 on the TRACKER L1 drive. The key compiled into that
image is the same on both nodes; the deck copy is then switched to the deck role with DeckLink's own SET/SAVE commands.

  python decklink_pair.py info  [PORT]          the node's INFO (net, key_id, role, name, radio, oled)
  python decklink_pair.py cmd   PORT "TEXT"...  send DeckLink commands, print 4 s of replies
  python decklink_pair.py dump  PORT OUT.uf2    restart the node into its UF2 drive (DFU), copy CURRENT.UF2 to OUT.uf2
  python decklink_pair.py flash IMAGE.uf2 [PORT] restart into the UF2 drive (DFU, or use the drive already there), copy IMAGE
  python decklink_pair.py deckrole PORT         SET role deck + name DECK, SAVE, REBOOT, then INFO
  python decklink_pair.py monitor PORT          print every event
Ports are COMx on Windows, /dev/ttyACMx on the Pi. Without PORT the first Seeed (VID 2886) port is used."""
import json, os, shutil, string, sys, time
import serial
from serial.tools import list_ports


def find_port(want=None):
    if want: return want
    for p in list_ports.comports():
        if p.vid == 0x2886: return p.device
    sys.exit("no Wio Tracker L1 (USB VID 2886) found")


def uf2_drive():
    if os.name == "nt":
        for d in string.ascii_uppercase:
            if os.path.exists(d + ":\\INFO_UF2.TXT"): return d + ":\\"
    else:
        for root in ("/media", "/run/media", "/mnt"):
            for dp, dn, fn in os.walk(root):
                if "INFO_UF2.TXT" in fn: return dp
                if dp.count(os.sep) > 4: dn[:] = []
    return None


def open_port(port):
    s = serial.Serial(port, 115200, timeout=0.3); s.dtr = True; return s


def talk(port, cmds, secs=4.0, quiet=False):
    out = []
    with open_port(port) as s:
        time.sleep(0.3); s.reset_input_buffer()
        for c in cmds: s.write((c + "\n").encode()); time.sleep(0.25)
        end = time.time() + secs
        while time.time() < end:
            l = s.readline().decode(errors="replace").strip()
            if not l: continue
            if not quiet: print(l, flush=True)
            try: out.append(json.loads(l))
            except ValueError: pass
    return out


def wait_drive(secs=25):
    t = time.time()
    while time.time() - t < secs:
        d = uf2_drive()
        if d: return d
        time.sleep(0.5)
    return None


def to_drive(port):
    d = uf2_drive()
    if d: return d
    try:
        with open_port(port) as s: s.write(b"DFU\n"); time.sleep(0.5)
    except serial.SerialException: pass
    d = wait_drive()
    if not d: sys.exit("no TRACKER L1 drive appeared: double-tap the node's reset button, then run this again")
    return d


def main():
    a = sys.argv[1:]
    if not a: print(__doc__); return
    op = a[0]
    if op == "info": talk(find_port(a[1] if len(a) > 1 else None), ["INFO"])
    elif op == "cmd": talk(find_port(a[1]), a[2:])
    elif op == "monitor":
        with open_port(find_port(a[1] if len(a) > 1 else None)) as s:
            while True:
                l = s.readline().decode(errors="replace").strip()
                if l: print(l, flush=True)
    elif op == "dump":
        d = to_drive(find_port(a[1])); src = os.path.join(d, "CURRENT.UF2")
        print("drive", d, open(os.path.join(d, "INFO_UF2.TXT")).read().strip().replace("\n", " | "))
        shutil.copyfile(src, a[2]); print("copied", src, "->", a[2], os.path.getsize(a[2]), "bytes")
    elif op == "flash":
        d = uf2_drive() or to_drive(find_port(a[2] if len(a) > 2 else None))
        print("drive", d); shutil.copyfile(a[1], os.path.join(d, os.path.basename(a[1])))
        print("copied; the node restarts into the new firmware")
    elif op == "deckrole":
        p = find_port(a[1])
        talk(p, ["SET role deck", "SET name DECK", "SAVE"], 3)
        try: talk(p, ["REBOOT"], 1, quiet=True)
        except serial.SerialException: pass
        time.sleep(6); talk(find_port(None), ["INFO"])
    else: print(__doc__)


if __name__ == "__main__":
    main()
