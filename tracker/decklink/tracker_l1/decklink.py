#!/usr/bin/env python3
"""decklink - talk to a DeckLink Tracker L1 over USB: the deck's node on the Pi, or the mobile one on a PC.

  python3 decklink.py monitor                    every event as it arrives (Ctrl+C stops)
  python3 decklink.py msg "on my way"            send a message, wait for the ACK
  python3 decklink.py ping | find | info | peers | where | inbox | beacon
  python3 decklink.py set name DECK              SET then SAVE (any key: name role net key freq bw sf cr power beacon screen buzzer oled canned1-6)
  python3 decklink.py raw "CMD BEACON"           any firmware command line, prints the replies
  python3 decklink.py flash release/decklink-deck.uf2
                                                 put the node into its UF2 drive and copy the firmware on

The port is --port, else the first Seeed 2886:1668 USB serial device (a node already on DeckLink first).
Needs pyserial (pip install pyserial; on the Pi: sudo apt install python3-serial).
"""
import argparse, glob, json, os, shutil, string, subprocess, sys, time

try:
    import serial
    from serial.tools import list_ports
except ImportError:
    sys.exit("decklink: needs pyserial (pip install pyserial / sudo apt install python3-serial)")

SEEED_VID, L1_PIDS = 0x2886, (0x1668, 0x1667)


def find_port(given=None):
    if given: return given
    ports = [p for p in list_ports.comports() if p.vid == SEEED_VID and p.pid in L1_PIDS]
    ports.sort(key=lambda p: "DeckLink" not in (p.product or "") and "DeckLink" not in (p.description or ""))
    if not ports: sys.exit("decklink: no Tracker L1 on USB (plug it in, or pass --port)")
    return ports[0].device


def open_node(port):
    s = serial.Serial(port, 115200, timeout=0.2)
    s.dtr = True
    time.sleep(0.2)
    s.reset_input_buffer()
    return s


def events(s, seconds):
    """yield each JSON event for `seconds` (None = forever)"""
    end = None if seconds is None else time.time() + seconds
    buf = b""
    while end is None or time.time() < end:
        try: buf += s.read(512)
        except serial.SerialException: return  # the node went away (REBOOT, DFU, unplugged)
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            line = line.strip()
            if not line: continue
            try: yield json.loads(line.decode("utf-8", "replace"))
            except ValueError: yield {"ev": "text", "text": line.decode("utf-8", "replace")}


def send(s, line):
    s.write((line.strip() + "\n").encode("utf-8"))


def pretty(e):
    t = time.strftime("%H:%M:%S")
    ev, who = e.get("ev"), e.get("name") or e.get("src", "")
    sig = f"{e['rssi']:.0f} dBm {e['snr']:.1f} dB" if "rssi" in e and "snr" in e else ""
    if ev in ("msg", "cmd"): return f"{t} {ev:4} {who} ({sig}): {e.get('text', '')}"
    if ev == "pos":
        where = f"{e['lat']:.6f},{e['lon']:.6f} {e.get('kmh', 0) * 0.621371:.0f} mph" if e.get("fix") else f"no fix ({e.get('sats', 0)} sats)"
        return f"{t} pos  {who} {where} ({sig})"
    if ev == "ack": return f"{t} ack  #{e['seq']} by {who} (they heard us {e.get('rssi_there', 0):.0f} dBm {e.get('snr_there', 0):.1f} dB)"
    if ev == "fail": return f"{t} fail #{e['seq']} - no ACK after {e.get('tries')} tries"
    if ev == "pong": return f"{t} pong {who} rtt {e.get('rtt_ms', '?')} ms - here {sig}, there {e.get('rssi_there', 0):.0f} dBm {e.get('snr_there', 0):.1f} dB"
    return f"{t} {json.dumps(e)}"


def until(s, want, seconds, show=lambda e: print(pretty(e))):
    for e in events(s, seconds):
        show(e)
        if want(e): return e
    return None


def uf2_drives():
    if os.name == "nt":
        return [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\INFO_UF2.TXT")]
    hits = []
    for pat in ("/media/*/*/INFO_UF2.TXT", "/media/*/INFO_UF2.TXT", "/run/media/*/*/INFO_UF2.TXT", "/mnt/*/INFO_UF2.TXT", "/Volumes/*/INFO_UF2.TXT"):
        hits += [os.path.dirname(p) for p in glob.glob(pat)]
    return hits


def mount_uf2_linux():
    """a Pi without a desktop does not automount: find the bootloader's FAT disk and mount it with udisksctl"""
    try:
        out = subprocess.run(["lsblk", "-rpno", "NAME,LABEL,MOUNTPOINT"], capture_output=True, text=True).stdout
    except OSError:
        return
    for row in out.splitlines():
        f = row.split(" ")
        if len(f) >= 2 and f[1] and not (len(f) > 2 and f[2]) and ("L1" in f[1] or "UF2" in f[1] or "BOOT" in f[1]):
            subprocess.run(["udisksctl", "mount", "-b", f[0]], capture_output=True)


def flash(args):
    uf2 = args.file
    if not os.path.isfile(uf2): sys.exit(f"decklink: no such file {uf2} (build first: pio run)")
    drives = uf2_drives()
    if not drives:
        port = find_port(args.port)
        print(f"asking the node on {port} for its UF2 drive...")
        try:
            s = open_node(port); send(s, "DFU"); time.sleep(0.5); s.close()
        except serial.SerialException:
            pass
        for _ in range(40):
            time.sleep(0.5)
            if os.name != "nt" and sys.platform != "darwin": mount_uf2_linux()
            drives = uf2_drives()
            if drives: break
    if not drives:
        sys.exit("decklink: no UF2 drive appeared. Double-tap the L1's reset button (the drive shows up), then run this again.\n"
                 "  (a node still on Meshtastic does not answer DFU - double-tap reset, or flash it with PlatformIO)")
    print(f"copying {os.path.basename(uf2)} to {drives[0]} ...")
    try:
        shutil.copyfile(uf2, os.path.join(drives[0], "firmware.uf2"))
    except OSError:
        pass  # the bootloader resets as soon as the last block lands, sometimes before the copy returns
    print("done - the node restarts on the new firmware")


def main():
    ap = argparse.ArgumentParser(description="DeckLink Tracker L1 over USB")
    ap.add_argument("--port")
    ap.add_argument("--json", action="store_true", help="print raw JSON events")
    ap.add_argument("what", nargs="?", default="monitor")
    ap.add_argument("rest", nargs="*")
    args = ap.parse_args()
    show = (lambda e: print(json.dumps(e))) if args.json else (lambda e: print(pretty(e)))
    w = args.what.lower()

    if w == "flash":
        if not args.rest: sys.exit("decklink flash <file.uf2>")
        args.file = args.rest[0]
        return flash(args)

    s = open_node(find_port(args.port))
    text = " ".join(args.rest)
    if w == "monitor":
        try:
            for e in events(s, None): show(e)
        except KeyboardInterrupt:
            pass
    elif w in ("msg", "cmd"):
        if not text: sys.exit(f"decklink {w} <text>")
        send(s, f"{w.upper()} {text}")
        seq = None
        for e in events(s, 20):
            show(e)
            if e.get("ev") == "ok" and e.get("cmd") == w.upper(): seq = e.get("seq")
            elif e.get("ev") == "err": sys.exit(1)
            elif e.get("ev") in ("ack", "fail") and e.get("seq") == seq: sys.exit(0 if e["ev"] == "ack" else 2)
    elif w in ("ping", "find"):
        send(s, w.upper() + (" " + text if text else ""))
        until(s, lambda e: e.get("ev") in ("pong", "ack", "fail", "err"), 12, show)
    elif w in ("info", "peers", "where", "inbox", "beacon"):
        send(s, w.upper())
        until(s, lambda e: e.get("ev") in ("info", "where", "err") or (e.get("ev") == "ok" and e.get("cmd") == w.upper()), 3, show)
    elif w == "set":
        if len(args.rest) < 2: sys.exit("decklink set <key> <value>")
        send(s, f"SET {args.rest[0]} {' '.join(args.rest[1:])}")
        e = until(s, lambda e: e.get("ev") in ("ok", "err"), 3, show)
        if e and e.get("ev") == "ok":
            send(s, "SAVE")
            until(s, lambda e: e.get("ev") in ("ok", "err"), 3, show)
    elif w == "raw":
        send(s, text)
        for e in events(s, 3): show(e)
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
