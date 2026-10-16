#!/usr/bin/env python3
"""deck-net - the deck's own WiFi when nothing else is in range (offline mode), on the Pi 5.

Runs as root (NetworkManager needs that to bring a hotspot up). Every 20 s:
  * ONLINE   wlan0 is on an uplink (home WiFi, the phone hotspot): nothing to do.
  * no uplink for `offline_after` seconds -> bring up the "DeckNet" access point (install.sh creates it: 10.42.0.1/24, DHCP, WPA2).
    The GIGA, the UNO Q and the radar Nano all know DeckNet and join it; the Pi relays the deck to the UNO Q over USB.
  * OFFLINE  every `recheck_every` seconds with nobody connected to DeckNet (or on `deck-net online`), drop the AP for a short
    scan; if a known uplink is in range, reconnect to it, else bring DeckNet back.
State for the other services: /run/deck-net/mode (online | offline | scanning) and /run/deck-net/status.json.
Requests from the deck (the phone's Bluetooth hand-off, pi/cyberdeck/btlink.py): a word in /run/deck-net/req/want -
  "decknet"  bring DeckNet up now and hold it, whatever the uplink state (the phone will join it)
  "auto"     back to the policy above (drop DeckNet and look for a known uplink right away)
The req directory is world-writable so the deck's user services can ask without root.

  deck-net status | online | offline | auto        (the CLI; `auto` is the default policy above)
"""
import json, os, subprocess, sys, time

AP = os.environ.get("DECKNET_AP", "DeckNet")
IFACE = os.environ.get("DECKNET_IFACE", "wlan0")
RUN = "/run/deck-net"; CFG = "/etc/deck-net/config.json"
cfg = {"offline_after": 90, "recheck_every": 600, "scan_seconds": 25, "uplinks": []}
try: cfg.update(json.load(open(CFG)))
except Exception: pass


def sh(*args, timeout=30):
    try: return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception: return ""


def active():
    """(connection name, type) on the WiFi interface, or ("", "")"""
    for line in sh("nmcli", "-t", "-f", "NAME,TYPE,DEVICE", "con", "show", "--active").splitlines():
        p = line.split(":")
        if len(p) >= 3 and p[2] == IFACE: return p[0], p[1]
    return "", ""


def ap_clients():
    out = sh("iw", "dev", IFACE, "station", "dump", timeout=10)
    return out.count("Station ")


def uplinks():
    """known client profiles on this Pi (everything that is not the AP), highest priority first"""
    names = []
    for line in sh("nmcli", "-t", "-f", "NAME,TYPE,AUTOCONNECT-PRIORITY", "con", "show").splitlines():
        p = line.split(":")
        if len(p) >= 2 and p[1] == "802-11-wireless" and p[0] != AP: names.append((int(p[2] or 0), p[0]))
    names.sort(reverse=True)
    return [n for _, n in names] if not cfg["uplinks"] else cfg["uplinks"]


REQ_DIR = os.path.join(RUN, "req"); REQ = os.path.join(REQ_DIR, "want")


def request():
    try: return open(REQ).read().strip()
    except OSError: return ""


def clear_request():
    try: os.unlink(REQ)
    except OSError: pass


def write_state(mode, **extra):
    os.makedirs(RUN, exist_ok=True)
    open(os.path.join(RUN, "mode"), "w").write(mode + "\n")
    json.dump({"mode": mode, "t": time.time(), "ap": AP, **extra}, open(os.path.join(RUN, "status.json"), "w"))


def ap_up():
    sh("nmcli", "con", "up", AP, timeout=40); write_state("offline", clients=ap_clients())


def try_uplink(seconds):
    """drop the AP, scan, join a known uplink if any -> True"""
    write_state("scanning")
    sh("nmcli", "con", "down", AP, timeout=20)
    sh("nmcli", "dev", "wifi", "rescan", timeout=20); time.sleep(min(seconds, 12))
    seen = set(l.strip() for l in sh("nmcli", "-t", "-f", "SSID", "dev", "wifi", "list").splitlines() if l.strip())
    for name in uplinks():
        ssid = sh("nmcli", "-t", "-f", "802-11-wireless.ssid", "con", "show", name).split(":")[-1]
        if ssid in seen and "successfully" in sh("nmcli", "con", "up", name, timeout=45):
            write_state("online", uplink=name); return True
    return False


def main_loop():
    os.makedirs(REQ_DIR, exist_ok=True); os.chmod(REQ_DIR, 0o1777)
    offline_since = None; last_recheck = time.time(); held = False; last_policy = 0
    while True:
        want = request()
        if want == "decknet" and not held:                                  # the phone asked: DeckNet up now, and hold it
            held = True; ap_up(); last_recheck = time.time()
        elif want == "auto" and held:                                       # the phone left: look for a known uplink right away
            held = False; clear_request()
            if not try_uplink(float(cfg["scan_seconds"])): ap_up()
            last_recheck = time.time()
        elif held and active()[0] != AP: ap_up()                             # something dropped the AP while held: bring it back
        if time.time() - last_policy >= 20 and not held:                     # the standing policy, every 20 s
            last_policy = time.time()
            name, typ = active()
            if name and name != AP:
                offline_since = None; write_state("online", uplink=name)
            elif name == AP:
                n = ap_clients(); write_state("offline", clients=n)
                if n == 0 and time.time() - last_recheck > float(cfg["recheck_every"]):
                    last_recheck = time.time()
                    if not try_uplink(float(cfg["scan_seconds"])): ap_up()
            else:
                offline_since = offline_since or time.time(); write_state("scanning")
                if time.time() - offline_since > float(cfg["offline_after"]): ap_up(); last_recheck = time.time()
        elif held and time.time() - last_policy >= 20:
            last_policy = time.time(); write_state("offline", clients=ap_clients(), held=True)
        time.sleep(2)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if cmd == "status":
        try: print(open(os.path.join(RUN, "status.json")).read())
        except OSError: print(json.dumps({"mode": "unknown"}))
        print("active:", active(), "| DeckNet clients:", ap_clients() if active()[0] == AP else "-")
    elif cmd == "offline": ap_up(); print("DeckNet up")
    elif cmd == "online": print("joined an uplink" if try_uplink(float(cfg["scan_seconds"])) else "no known uplink in range; DeckNet stays up"); (None if active()[0] else ap_up())
    else: main_loop()
