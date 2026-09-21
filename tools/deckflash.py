#!/usr/bin/env python3
"""Remote (over-the-air) flasher for every board of the AI Cyberdeck. Runs on the PC and talks to deckd on the UNO Q.

  python deckflash.py giga   [file.bin]     GIGA R1 console sketch (compiled with arduino-cli when no file is given)
  python deckflash.py gauge  [firmware.bin] DiaGauge display firmware (default: ../../DiaGauge-FX/fw/.pio/build/diagauge/firmware.bin)
  python deckflash.py av     [file.bin]     ESP32-S3 audio/video satellite, over WiFi (build first: bash tools/build_av.sh)
  python deckflash.py mcu                   UNO Q microcontroller sketch (sent as source, built and uploaded on the UNO Q)
  python deckflash.py deckd                 the deckd service itself
  python deckflash.py all                   deckd, mcu, gauge, giga - in that order
  python deckflash.py status                progress / log of the running or last update

Options:  --host 192.168.1.184[:8080]   (or env DECK_HOST)      --token <api.token from config.yaml>   (or env DECK_TOKEN)
"""
import os, sys, io, json, time, tarfile, subprocess, urllib.request, urllib.error

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
args = [a for a in sys.argv[1:] if not a.startswith("--")]; opts = {}
argv = sys.argv[1:]
for i, a in enumerate(argv):
    if a.startswith("--"):
        k, _, v = a[2:].partition("=")
        if not v and i + 1 < len(argv) and not argv[i + 1].startswith("--"): v = argv[i + 1]; args = [x for x in args if x != v]
        opts[k] = v
HOST = opts.get("host") or os.environ.get("DECK_HOST") or "192.168.1.184"
if ":" not in HOST: HOST += ":8080"
TOKEN = opts.get("token") or os.environ.get("DECK_TOKEN") or ""


def http(method, path, data=None):
    req = urllib.request.Request("http://%s%s" % (HOST, path), data=data, method=method, headers={"X-Deck-Token": TOKEN, "Content-Type": "application/octet-stream"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r: return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e: return json.loads(e.read() or b"{}") | {"http": e.code}


def targz(folder, skip=("__pycache__", ".bak", "build", "arduino_secrets.h")):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for r, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if d not in skip]
            for f in files:
                if f in skip or f.endswith(".pyc"): continue
                full = os.path.join(r, f); tar.add(full, arcname=os.path.relpath(full, folder).replace("\\", "/"))
    return buf.getvalue()


def build_giga():
    sketch = os.path.join(ROOT, "giga", "deck_input"); out = os.path.join(ROOT, "giga", "build")
    print("compiling the GIGA sketch..."); subprocess.run(["arduino-cli", "compile", "--fqbn", "arduino:mbed_giga:giga", "--output-dir", out, sketch], check=True, stdout=subprocess.DEVNULL)
    return os.path.join(out, "deck_input.ino.bin")


def wait():
    seen = 0
    while True:
        try: st = http("GET", "/ota")
        except (urllib.error.URLError, OSError): print("  (deckd not answering - restarting?)"); time.sleep(2); continue
        for line in st.get("log", [])[seen:]: print("  " + line)
        seen = len(st.get("log", []))
        if not st.get("busy"): return st.get("result") == "ok"
        time.sleep(1)


def flash(target, file=None):
    if target == "giga": data = open(file or build_giga(), "rb").read()
    elif target == "gauge": data = open(file or os.path.join(ROOT, "..", "DiaGauge-FX", "fw", ".pio", "build", "diagauge", "firmware.bin"), "rb").read()
    elif target == "av": data = open(file or os.path.join(ROOT, "esp32_av", "build", "deck_av.ino.bin"), "rb").read()
    elif target == "mcu": data = targz(os.path.join(ROOT, "unoq", "mcu_sensors"))
    elif target == "deckd": data = targz(os.path.join(ROOT, "unoq", "deckd"), skip=("__pycache__", ".bak"))
    else: sys.exit(__doc__)
    print("%s: sending %d bytes to %s" % (target, len(data), HOST))
    r = http("POST", "/ota/" + target, data)
    if not r.get("ok"): print("refused:", r); return False
    ok = wait(); print("%s: %s" % (target, "done" if ok else "FAILED")); return ok


if __name__ == "__main__":
    if not args: sys.exit(__doc__)
    if args[0] == "status": print(json.dumps(http("GET", "/ota"), indent=1))
    elif args[0] == "all":
        for t in ("deckd", "mcu", "gauge", "giga"):
            if not flash(t): sys.exit(1)
            time.sleep(8 if t == "deckd" else 2)
    else: sys.exit(0 if flash(args[0], args[1] if len(args) > 1 else None) else 1)
