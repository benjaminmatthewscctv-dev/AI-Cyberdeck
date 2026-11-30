#!/usr/bin/env python3
"""Checks the HM01 changes in a patched cyberdeck.py without the running service.

  HOME=/tmp/hm01test/home python3 test_hm01.py <dir with the patched cyberdeck.py> <dir with the rest of ~/cyberdeck>

HOME must point somewhere disposable: log_gps_sample and the fix cache write under ~/gps_log and ~/.cache.
"""
import json, os, socket, sys, time, types
sys.path[:0] = [sys.argv[1], sys.argv[2]]
assert "/tmp" in os.path.expanduser("~"), "run with HOME set to a throwaway folder"
import cyberdeck as cd

TOKEN = "test-token-123"
ok = True
def check(name, cond):
    global ok; ok &= bool(cond); print(("PASS " if cond else "FAIL ") + name)

def pkt(fix=1, lat=34.7304, lon=-86.5861, sats=8, hdop=1.1, knots=10.0, tok=TOKEN):
    d = {"id": "hm01", "fw": "0.2", "fix": fix, "lat": lat, "lon": lon, "alt": 190.0, "sats": sats, "inview": 12, "hdop": hdop,
         "knots": knots, "course": 90.0, "utc": "120000.00", "date": "301126", "hz": 5.0, "rssi": -50, "up": 10}
    return ("DECKGPS,%s,%s" % (tok, json.dumps(d))).encode()

def reset(state):
    for k in ("gps", "gps_giga", "gps_pi", "gps_tracker", "gps_phone", "gps_hm01"): state.set(k, {})
    cd._LAST_ACTIVE_FIX.clear(); cd._LAST_ACTIVE_FIX.update({"g": None, "t": 0.0, "saved_t": 0.0})
    cd.GPS_PREFER = "auto"

st = cd.State(); h = cd.Hm01Gps(st, TOKEN); now = time.time()

# discovery + token
check("probe answered", h.handle(b"DECKGPS?", "192.168.1.216", now) == b"DECKGPS!,cyberdeck")
reset(st); h.handle(pkt(tok="wrong"), "192.168.1.216", now)
check("wrong token rejected", not st.get("gps_hm01") and st.get("hm01.rejected") == 1)
h.handle(b"DECKGPS," + TOKEN.encode() + b",{not json", "192.168.1.216", now)
check("bad json rejected", not st.get("gps_hm01") and st.get("hm01.rejected") == 2)
check("no token configured -> everything rejected", cd.Hm01Gps(cd.State(), "").handle(pkt(), "x", now) is None)

# alone: hm01 is the supporting receiver placing the deck
reset(st); h.handle(pkt(), "192.168.1.216", time.time())
g = st.get("gps") or {}
check("hm01 stored with mph", abs((st.get("gps_hm01") or {}).get("mph", 0) - 11.51) < 0.01)
check("alone: hm01 places the deck (supporting)", g.get("source") == "hm01" and g.get("role") == "supporting")
check("links.hm01 true", st.get("links.hm01") is True)

# with a good GIGA fix, auto keeps the GIGA
reset(st)
st.update("gps_giga", {"fix": 1, "lat": 34.7305, "lon": -86.5860, "sats": 9, "hdop": 0.9, "mph": 11.0, "rx": time.time(), "t": time.time()})
cd.sync_active_gps(st); h.handle(pkt(), "192.168.1.216", time.time())
check("auto + GIGA fix: GIGA stays", (st.get("gps") or {}).get("source") == "giga")

# the dashboard picks hm01
fake = types.SimpleNamespace(state=st, toast=lambda t: None)
r = cd.Deck.gps_prefer(fake, "hm01")
check("gps_prefer hm01 ok", r["ok"] and r["active_source"] == "hm01" and cd.GPS_PREFER == "hm01")
check("choice saved", json.load(open(cd.GPS_PREFER_PATH))["source"] == "hm01")
h.handle(pkt(), "192.168.1.216", time.time())
check("hm01 selected stays primary while fixed", (st.get("gps") or {}).get("role") == "primary (selected)")
h.handle(pkt(fix=0, sats=0), "192.168.1.216", time.time())
check("selected hm01 loses fix -> GIGA takes over", (st.get("gps") or {}).get("source") == "giga")
h.handle(pkt(sats=2), "192.168.1.216", time.time())
check("selected hm01 with 2 sats is not used", (st.get("gps") or {}).get("source") == "giga")
check("bad source refused", not cd.Deck.gps_prefer(fake, "nonsense")["ok"])
r = cd.Deck.gps_prefer(fake, "auto")
check("back to auto -> GIGA", r["active_source"] == "giga")
check("load of saved choice", cd._load_gps_prefer() == "auto")

# report: receivers.hm01, prefer, offsets
h.handle(pkt(), "192.168.1.216", time.time())
fake2 = types.SimpleNamespace(state=st, nav=types.SimpleNamespace(position=lambda: st.get("gps")), display=types.SimpleNamespace(status=lambda: {}))
rep = cd.Deck.gps_report(fake2)
check("report has hm01 receiver", (rep["receivers"].get("hm01") or {}).get("recv") == "hm01")
check("report has prefer", rep.get("prefer") == "auto")
off = rep.get("hm01_offset_m", {}).get("giga")
check("offset to GIGA ~ 14 m (got %s)" % off, off is not None and 10 < off < 20)
json.dumps(rep)   # must serialise

# CSV log written under the throwaway HOME
check("hm01 CSV written", any(f.startswith("hm01_") for f in os.listdir(os.path.expanduser("~/gps_log"))))

# the thread over real UDP (spare port so a live service is never disturbed)
h2 = cd.Hm01Gps(cd.State(), TOKEN); h2.PORT = 47904; h2.start(); time.sleep(0.5)
u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.settimeout(2)
u.sendto(b"DECKGPS?", ("127.0.0.1", 47904))
try: rep_probe = u.recvfrom(64)[0]
except socket.timeout: rep_probe = b""
check("UDP probe reply", rep_probe == b"DECKGPS!,cyberdeck")
u.sendto(pkt(), ("127.0.0.1", 47904)); time.sleep(0.5)
check("UDP packet stored", (h2.state.get("gps_hm01") or {}).get("fix") == 1 and h2.packets == 1)

print("ALL PASS" if ok else "SOME FAILED"); sys.exit(0 if ok else 1)
