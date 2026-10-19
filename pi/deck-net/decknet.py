#!/usr/bin/env python3
"""deck-net - the deck's own WiFi when nothing else is in range (offline mode), on the Pi 5.

Runs as root (NetworkManager needs that to bring a hotspot up). On start it sets the WiFi priorities (`priorities`: TechUP Huntsville
100, the rest lower; DeckNet never autoconnects). Every 20 s:
  * ONLINE   wlan0 is on an uplink. On anything but `prefer` (TechUP Huntsville), every `prefer_check_every` s it scans (without
    dropping the link) and moves to TechUP Huntsville when it is in range - NetworkManager never roams up by itself.
  * no uplink for `offline_after` seconds -> bring up the "DeckNet" access point (install.sh creates it: 10.42.0.1/24, DHCP, WPA2).
    The GIGA, the UNO Q and the radar Nano all know DeckNet and join it; the Pi relays the deck to the UNO Q over USB.
  * OFFLINE  every `recheck_every` s with nobody on DeckNet (`recheck_with_clients` with someone on it - the scan drops the AP),
    or on `deck-net online`, drop the AP for a short scan; join the best known uplink in range (TechUP first), else DeckNet back.
State for the other services: /run/deck-net/mode (online | offline | scanning) and /run/deck-net/status.json.
Requests from the deck (the phone's Bluetooth hand-off, pi/cyberdeck/btlink.py): a word in /run/deck-net/req/want -
  "decknet"  bring DeckNet up and hold it - ONLY while there is no WiFi uplink (DeckNet is the last resort; with an uplink the
             request waits, status.json says decknet_refused, and it is honoured if the uplink is lost)
  "auto"     back to the policy above (drop DeckNet and look for a known uplink right away)
The req directory is world-writable so the deck's user services can ask without root.

  deck-net status | online | offline | auto        (the CLI; `auto` is the default policy above)
"""
import json, os, subprocess, sys, time

AP = os.environ.get("DECKNET_AP", "DeckNet")
IFACE = os.environ.get("DECKNET_IFACE", "wlan0")
RUN = "/run/deck-net"; CFG = "/etc/deck-net/config.json"
# 2026-10-19: TechUP Huntsville is THE network - first priority, and the Pi moves back to it whenever it is in range (NetworkManager
# never roams up by itself). DeckNet is the last resort: only when no WiFi is in range, never in place of a working uplink.
cfg = {"offline_after": 90, "recheck_every": 120, "recheck_with_clients": 300, "scan_seconds": 25, "uplinks": [],
       "prefer": "TechUP Huntsville", "prefer_check_every": 60, "priorities": {"TechUP Huntsville": 100, "myGMC1422": 50}}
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


def ssid_of(name):
    return sh("nmcli", "-t", "-f", "802-11-wireless.ssid", "con", "show", name).split(":", 1)[-1]


def enforce_priorities():
    """the preferred network first, the other known ones after it; DeckNet (the AP) never connects by itself - this service raises it"""
    have = set(sh("nmcli", "-t", "-f", "NAME", "con", "show").splitlines())
    for name, pri in (cfg.get("priorities") or {}).items():
        if name in have and name != AP:
            sh("nmcli", "con", "modify", name, "connection.autoconnect", "yes", "connection.autoconnect-priority", str(int(pri)))
    if AP in have: sh("nmcli", "con", "modify", AP, "connection.autoconnect", "no")


def prefer_switch():
    """on another uplink while the preferred network is in range -> move to it (scans without dropping the current link)"""
    pref = cfg.get("prefer") or ""
    if not pref: return False
    seen = set(l.strip() for l in sh("nmcli", "-t", "-f", "SSID", "dev", "wifi", "list", "--rescan", "yes", timeout=30).splitlines() if l.strip())
    if ssid_of(pref) in seen and "successfully" in sh("nmcli", "con", "up", pref, timeout=45):
        write_state("online", uplink=pref, switched=True); return True
    return False


def try_uplink(seconds):
    """drop the AP, scan, join a known uplink if any (highest priority first) -> True"""
    write_state("scanning")
    sh("nmcli", "con", "down", AP, timeout=20)
    sh("nmcli", "dev", "wifi", "rescan", timeout=20); time.sleep(min(seconds, 12))
    seen = set(l.strip() for l in sh("nmcli", "-t", "-f", "SSID", "dev", "wifi", "list").splitlines() if l.strip())
    for name in uplinks():
        if ssid_of(name) in seen and "successfully" in sh("nmcli", "con", "up", name, timeout=45):
            write_state("online", uplink=name); return True
    return False


def main_loop():
    os.makedirs(REQ_DIR, exist_ok=True); os.chmod(REQ_DIR, 0o1777)
    enforce_priorities()
    offline_since = None; last_recheck = time.time(); held = False; last_policy = 0; last_prefer = 0; refused = False
    while True:
        want = request()
        if want == "decknet" and not held:                                  # the phone asked for DeckNet:
            cur = active()[0]
            if cur and cur != AP:                                           # ...but there is WiFi: DeckNet only when there is none
                if not refused: refused = True; write_state("online", uplink=cur, decknet_refused=True)
            else: held = True; refused = False; ap_up(); last_recheck = time.time()   # no WiFi: DeckNet up now, and hold it
        elif want == "auto" and held:                                       # the phone left: look for a known uplink right away
            held = False; clear_request()
            if not try_uplink(float(cfg["scan_seconds"])): ap_up()
            last_recheck = time.time()
        elif held and active()[0] != AP: ap_up()                             # something dropped the AP while held: bring it back
        if want != "decknet": refused = False
        if time.time() - last_policy >= 20 and not held:                     # the standing policy, every 20 s
            last_policy = time.time()
            name, typ = active()
            if name and name != AP:
                offline_since = None; write_state("online", uplink=name, **({"decknet_refused": True} if refused else {}))
                if name != cfg.get("prefer") and time.time() - last_prefer >= float(cfg["prefer_check_every"]):
                    last_prefer = time.time(); prefer_switch()               # on a lesser network: back to TechUP Huntsville if in range
            elif name == AP:
                n = ap_clients(); write_state("offline", clients=n)
                every = float(cfg["recheck_every"] if n == 0 else cfg["recheck_with_clients"])   # clients on DeckNet: look less often (the scan drops the AP)
                if time.time() - last_recheck > every:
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
