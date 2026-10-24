"""nav.py - the drive, mapped: God's Eye View on the cyberdeck.

God's Eye View (github.com/bilawalsidhu/gods-eye-view, MIT) runs untouched on this Pi at 127.0.0.1:4173 (pi/godseye/). This
module is the deck's side of it:

  GevClient   /api/geocode (keyless place lookup), /api/route (OSRM driving route with turn-by-turn steps), and the MCP tool
              server at /mcp (loopback only - the mind on the PC cannot reach it, so the deck calls the tools for it).
  Nav         the deck's position (the deck hub's u-blox, or cyberbuff's GPS) against the route: distance to the next
              maneuver, spoken turn-by-turn through the deck's own voice path, ETA, off-route re-routing, arrival. State lives
              under nav.* so the NAV stats page (window + GIGA) and the MAP tab read the same numbers.
  view()      the God's Eye View "view" the MAP tab posts into the embedded globe (src/app/embed.js: ?embed=1 + postMessage
              gev:view): a chase camera behind the deck, a pin for the deck, a pin for the destination and the route, which
              the globe draws street-following itself (its route annotation goes through the same OSRM).

The AI is BIMO's mind on the PC (HOME-LLM): the deck's ASK AI offers it the globe's tools (tools/list) plus navigate_to /
stop_navigation / where_am_i, runs what it calls here, and hands a show_in_gods_eye_view answer to the globe.
"""
import json, math, os, threading, time, urllib.parse, urllib.request

# the globe's layers the deck offers on the MAP SET tab (ids = upstream's REGISTERED_LAYER_IDS, src/data/layerState.js); keyless unless noted
GEV_LAYERS = [
    ("traffic", "Traffic flow", "TOMTOM_API_KEY"), ("cctv", "Traffic cameras", None), ("alpr-cameras", "ALPR readers", None),
    ("flights", "Flights", None), ("military", "Military flights", None), ("ais-live-vessels", "Ships", "AISSTREAM_API_KEY"),
    ("satellites", "Satellites", None), ("weather-radar", "Weather radar", None), ("weather-lightning", "Lightning", None),
    ("weather-satellite", "Weather satellite", None), ("wind", "Wind", None), ("weather-cyclones", "Cyclones", None),
    ("fire-perimeters", "Fire perimeters", None), ("rocket-launches", "Launches", None), ("radio", "Radio stations", None),
    ("street-level", "Street level", None), ("military-installations", "Military bases", None), ("gnss-integrity", "GPS jamming", None),
    ("local-datacenters", "Data centers", None), ("telegeography-submarine-cables", "Sea cables", None), ("recent-imagery", "Recent imagery", None),
]
GEV_STYLES = ["normal", "crt", "nvg", "flir", "anime", "noir", "snow"]
GEV_MAPS = ["osm", "esri-imagery", "bing-aerial", "bing-labels", "photoreal"]
SETTINGS_FILE = os.path.expanduser("~/.config/cyberdeck/gev.json")

EARTH_M = 6371008.8


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2); dp = p2 - p1; dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_M * math.asin(math.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2); dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2); x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def fmt_dist(m, units="us"):
    if m is None: return "--"
    if units == "metric":
        return "%d m" % (round(m / 10) * 10) if m < 950 else "%.1f km" % (m / 1000)
    ft = m * 3.28084
    if ft < 950: return "%d ft" % (round(ft / 50) * 50 if ft >= 100 else round(ft / 10) * 10)
    mi = m / 1609.344
    return "%.1f mi" % mi if mi < 10 else "%d mi" % round(mi)


def spoken_dist(m, units="us"):
    if units == "metric":
        return "%d meters" % (round(m / 10) * 10) if m < 950 else "%.1f kilometers" % (m / 1000)
    ft = m * 3.28084
    if ft < 950: return "%d feet" % (round(ft / 50) * 50 if ft >= 100 else round(ft / 10) * 10)
    mi = m / 1609.344
    if mi < 1.05: return "one mile"
    return "%.1f miles" % mi if mi < 10 else "%d miles" % round(mi)


# ---------------------------------------------------------------- God's Eye View on this Pi
class GevClient:
    def __init__(self, base="http://127.0.0.1:4173"):
        self.base = base.rstrip("/"); self._tools = None; self._tools_t = 0; self._id = 0; self.ok = None; self.error = ""

    def _get(self, path, timeout=15):
        with urllib.request.urlopen(urllib.request.Request(self.base + path, headers={"Accept": "application/json"}), timeout=timeout) as r:
            return json.loads(r.read() or b"{}")

    def alive(self):
        try:
            req = urllib.request.Request(self.base + "/?embed=1", method="HEAD")
            with urllib.request.urlopen(req, timeout=4) as r: self.ok = r.status < 400
        except Exception as e: self.ok = False; self.error = str(e)[:60]
        return self.ok

    def geocode(self, text):
        """a place name or address -> {lat, lon, label}, or None when nothing matches. The globe server's keyless /api/geocode
        (public Nominatim, Google-shaped results) is tried twice; it answers 503 whenever Nominatim or the deck's internet
        hiccups (the hotspot drops for seconds at a time), so Photon (komoot, also keyless) is the fallback before giving up"""
        q = text[:200]; errs = []
        for attempt in range(2):
            try:
                d = self._get("/api/geocode?" + urllib.parse.urlencode({"q": q}))
                for r in d.get("results") or []:
                    loc = ((r.get("geometry") or {}).get("location")) or {}
                    if isinstance(loc.get("lat"), (int, float)) and isinstance(loc.get("lng"), (int, float)):
                        return {"lat": float(loc["lat"]), "lon": float(loc["lng"]), "label": str(r.get("formatted_address") or r.get("name") or text)[:120]}
                if d.get("status") in ("OK", "ZERO_RESULTS"): return None          # answered: the place is simply unknown
            except Exception as e: errs.append(str(e)[:40])
            time.sleep(1.0)
        try:                                                                     # fallback: Photon
            url = "https://photon.komoot.io/api/?" + urllib.parse.urlencode({"q": q, "limit": 1, "lang": "en"})
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "cyberdeck-nav/1.0", "Accept": "application/json"}), timeout=12) as r:
                d = json.loads(r.read() or b"{}")
            for f in d.get("features") or []:
                co = (f.get("geometry") or {}).get("coordinates") or []; pr = f.get("properties") or {}
                if len(co) >= 2 and all(isinstance(x, (int, float)) for x in co[:2]):
                    parts = [pr.get(k) for k in ("name", "housenumber", "street", "city", "state", "postcode") if pr.get(k)]
                    return {"lat": float(co[1]), "lon": float(co[0]), "label": (", ".join(str(x) for x in parts) or text)[:120]}
            return None
        except Exception as e:
            errs.append("photon: " + str(e)[:40])
            raise RuntimeError("place lookup unreachable - the deck has no internet right now? (%s)" % "; ".join(errs))

    def route(self, points, profile="car"):
        """[(lat, lon), ...] -> upstream's /api/route payload with steps: ok, distanceM, durationS, geometry [[lon, lat]...], steps"""
        coords = ";".join("%.6f,%.6f" % (lon, lat) for lat, lon in points)
        d = self._get("/api/route?" + urllib.parse.urlencode({"profile": profile, "coords": coords, "steps": "1"}), timeout=25)
        if not d.get("ok"): raise RuntimeError(d.get("error") or "no route")
        return d

    # ---- MCP: the globe's tools, called here on the mind's behalf (the server answers loopback only)
    def _rpc(self, method, params=None, timeout=60):
        self._id += 1
        body = json.dumps({"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}}).encode()
        req = urllib.request.Request(self.base + "/mcp", body, {"Content-Type": "application/json", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r: d = json.loads(r.read() or b"{}")
        if d.get("error"): raise RuntimeError(str((d["error"] or {}).get("message") or d["error"])[:200])
        return d.get("result") or {}

    def tools(self, max_age=600):
        if self._tools is None or time.time() - self._tools_t > max_age:
            self._tools = [t for t in (self._rpc("tools/list").get("tools") or []) if isinstance(t, dict) and t.get("name")]; self._tools_t = time.time()
        return self._tools

    def call(self, name, args):
        r = self._rpc("tools/call", {"name": name, "arguments": args if isinstance(args, dict) else {}})
        out = {"ok": not r.get("isError")}
        if isinstance(r.get("structuredContent"), dict): out["data"] = r["structuredContent"]
        texts = [c.get("text") for c in (r.get("content") or []) if isinstance(c, dict) and c.get("type") == "text" and c.get("text")]
        if texts: out["text"] = "\n".join(texts)[:6000]
        return out


# ---------------------------------------------------------------- the drive
class Nav(threading.Thread):
    """turn-by-turn against the deck's live position; say(text) is the deck's voice, state is the shared State"""
    ARRIVE_M = 35; OFF_ROUTE_M = 60; OFF_ROUTE_S = 12; REROUTE_GAP_S = 20

    def __init__(self, cfg, state, gev, say):
        super().__init__(daemon=True)
        self.cfg = cfg.get("nav", {}) or {}; self.state = state; self.gev = gev; self.say = say
        self.units = str(self.cfg.get("units") or "us"); self.profile = str(self.cfg.get("profile") or "car")
        self.lock = threading.Lock(); self.route = None; self.dest = None; self.cum = []; self.spoken = {}; self.off_since = None; self.last_route_t = 0
        self.trail = []; self._view_seq = 0; self.requested_view = None
        state.update("nav", {"active": False, "status": "idle", "dest": "", "step_text": "--", "step_dist": "--", "remaining": "--", "eta": "--"})
        # the MAP SET tab's choices: persisted on this Pi, defaults from cyberdeck.yaml (godseye.layers / style / map / camera)
        g = cfg.get("godseye") or {}
        self.settings = {"layers": list(g.get("layers") or []), "style": g.get("style") or "normal", "map": g.get("map") or "", "camera": g.get("camera") or "chase",
                         "deck_readers": bool(g.get("deck_readers", True)), "readers_km": float(g.get("readers_km", 3)), "units": self.units,
                         # corridor mode (deck/follow.js): with a route guiding, the globe renders only a corridor around the route ahead
                         "corridor": str(g.get("corridor") or "auto"), "corridor_m": int(g.get("corridor_m") or 350), "far_m": int(g.get("far_m") or 2500), "detail": str(g.get("detail") or "lean")}
        try: self.settings.update({k: v for k, v in (json.load(open(SETTINGS_FILE)) or {}).items() if k in self.settings})
        except (OSError, ValueError): pass
        self.units = str(self.settings.get("units") or self.units); self.roadwatch = str(g.get("roadwatch_url") or "http://127.0.0.1:8096").rstrip("/")
        self._cams = []; self._cams_at = 0; self._cams_pos = None

    def set_settings(self, new):
        """from the MAP SET tab; unknown keys and bad values are dropped; saved to ~/.config/cyberdeck/gev.json"""
        ids = {l[0] for l in GEV_LAYERS}; s = self.settings
        if isinstance(new.get("layers"), list): s["layers"] = [x for x in new["layers"] if x in ids][:24]
        if new.get("style") in GEV_STYLES: s["style"] = new["style"]
        if "map" in new: s["map"] = new["map"] if new["map"] in GEV_MAPS else ""
        if new.get("camera") in ("chase", "top", "free"): s["camera"] = new["camera"]
        if "deck_readers" in new: s["deck_readers"] = bool(new["deck_readers"])
        if new.get("units") in ("us", "metric"): s["units"] = new["units"]; self.units = new["units"]
        if new.get("corridor") in ("auto", "on", "off"): s["corridor"] = new["corridor"]
        if new.get("detail") in ("lean", "full"): s["detail"] = new["detail"]
        for k, lo, hi in (("corridor_m", 80, 2000), ("far_m", 500, 20000)):
            try:
                if k in new: s[k] = max(lo, min(hi, int(float(new[k]))))
            except (TypeError, ValueError): pass
        try: os.makedirs(os.path.dirname(SETTINGS_FILE), exist_ok=True); json.dump(s, open(SETTINGS_FILE, "w"))
        except OSError: pass
        self._view_seq += 1; return s

    def deck_readers(self, pos):
        """ALPR readers near the deck from roadwatch (this Pi, OpenStreetMap data): pins for the globe, refreshed every 30 s or 500 m"""
        if not pos or not self.settings.get("deck_readers"): return []
        moved = self._cams_pos is None or haversine_m(self._cams_pos[0], self._cams_pos[1], pos["lat"], pos["lon"]) > 500
        if moved or time.time() - self._cams_at > 30:
            try:
                d = json.loads(urllib.request.urlopen(self.roadwatch + "/api/cameras?lat=%.5f&lon=%.5f&r=%d" % (pos["lat"], pos["lon"], int(self.settings.get("readers_km", 3) * 1000)), timeout=4).read())
                cams = [c for c in (d.get("cameras") or []) if c.get("lat") is not None]
                cams.sort(key=lambda c: haversine_m(pos["lat"], pos["lon"], float(c["lat"]), float(c["lon"]))); self._cams = cams[:20]
            except Exception: self._cams = []
            self._cams_at = time.time(); self._cams_pos = (pos["lat"], pos["lon"])
        self.state.set("nav.readers_near", len(self._cams))
        return [{"type": "pin", "latitude": round(float(c["lat"]), 6), "longitude": round(float(c["lon"]), 6), "label": ("ALPR " + str(c.get("operator") or c.get("manufacturer") or "reader"))[:40], "color": "red"} for c in self._cams]

    # ---- position: the deck hub's u-blox first (cyberdeck.py keeps gps.* on it while it has a fix), cyberbuff's GPS otherwise
    HOLD_S = 5.0                 # seconds a lost fix is carried forward (see position)

    def position(self):
        """who places the deck: the deck hub's u-blox when it has a fix (5 Hz), else cyberbuff's receiver when it has a fresh fix with
        4+ satellites (the Road Scout board often has the better sky view), else the phone (DeckD, fresh within 10 s), else any fix left"""
        now = time.time()
        def fresh(d, s): return isinstance(d, dict) and d.get("fix") and d.get("lat") is not None and (not d.get("rx") or now - float(d["rx"]) < s)
        hub = self.state.get("gps") or {}; giga = self.state.get("gps_giga") or {}; ph = self.state.get("gps_phone") or {}
        def phone_ok(d): return fresh(d, 10) and d.get("t") is not None and now - float(d["t"]) < 10   # the phone's FIX time, not its arrival
        cands = []
        if isinstance(hub, dict) and hub.get("source") in (None, "uno-q") and hub.get("fix") and hub.get("lat") is not None and (not hub.get("t") or now - float(hub["t"]) < 10): cands.append(hub)
        if fresh(giga, 5) and int(giga.get("sats") or 0) >= 4: cands.append(giga)
        if phone_ok(ph): cands.append(ph)
        if fresh(giga, 30) and giga not in cands: cands.append(giga)
        # sanity: a source whose position is farther from the last good one than the deck could have travelled (150 mph + 150 m)
        # is skipped for the next one - one receiver's stale or wild fix no longer moves the map (seen: two points 25 km apart)
        g = {}
        last = getattr(self, "_last_pos", None)
        # ... but the check must not latch: if the FIRST candidate (the best receiver, 4+ satellites) has been rejected for 10 s
        # straight, the remembered point is the wrong one (seen 2026-10-24: the map sat on a stale phone point at 0 mph while
        # cyberbuff's receiver had 9 satellites), so the best receiver is believed again and becomes the new reference
        rej_since = getattr(self, "_rej_since", None)
        for i, c in enumerate(cands):
            if last and now - last[1] < 120:
                try:
                    dlat = (float(c["lat"]) - last[0]["lat"]) * 111320.0; dlon = (float(c["lon"]) - last[0]["lon"]) * 111320.0 * math.cos(math.radians(last[0]["lat"]))
                    if math.hypot(dlat, dlon) > 67.0 * (now - last[1]) + 150:
                        self._rejected = getattr(self, "_rejected", 0) + 1
                        if i == 0:
                            if rej_since is None: self._rej_since = rej_since = now
                            if now - rej_since > 10 and int(c.get("sats") or 4) >= 4:
                                self._rej_since = None; self._relatched = getattr(self, "_relatched", 0) + 1
                                g = c; break
                        continue
                except (TypeError, ValueError, KeyError): continue
            if i == 0: self._rej_since = None
            g = c; break
        # hold-over: the hub's u-blox drops its fix for 2-3 s a few times a minute when the sky view is marginal (every
        # satellite near 30 dB-Hz); carrying the last good position through gaps up to HOLD_S keeps the globe, the route and the
        # display from blinking "no fix" on each one (the receivers' own fix flags are still reported as they are)
        held = None
        if not isinstance(g, dict) or not g.get("fix") or g.get("lat") is None:
            last = getattr(self, "_last_pos", None)
            if last and now - last[1] < self.HOLD_S: held = dict(last[0]); held["held"] = round(now - last[1], 1)
            return held
        try:
            lat, lon = float(g["lat"]), float(g["lon"])
            if abs(lat) < 0.01 and abs(lon) < 0.01: return None
            sp = float(g.get("mph") or 0); hd = g.get("course") if g.get("course") is not None else g.get("heading")
            if sp < 2:                                                       # stopped: the phone's compass is the only heading there is
                ph = self.state.get("gps_phone") or {}
                if isinstance(ph, dict) and ph.get("heading") is not None and time.time() - float(ph.get("rx") or ph.get("t") or 0) < 10: hd = ph["heading"]
            out = {"lat": lat, "lon": lon, "mph": sp, "heading": float(hd) if hd is not None else None, "source": g.get("source") or self.state.get("gps.source") or "gps"}
            self._last_pos = (out, now)
            return out
        except (TypeError, ValueError): return None

    def pos(self):
        """the globe's follow script polls this a few times a second: the latest fix with its stamp, speed, heading, and the camera mode"""
        p = self.position(); n = self.state.get("nav") or {}
        g = ({"uno-q": self.state.get("gps"), "phone": self.state.get("gps_phone"), "giga": self.state.get("gps_giga")}.get(p["source"] if p else "") if p else None) or self.state.get("gps") or {}
        out = {"ok": True, "fix": bool(p), "t": g.get("t") or (time.time() if p else None), "camera": self.settings.get("camera", "chase"), "nav_active": bool(n.get("active")),
               "fixes_per_s": g.get("fixes_per_s"), "sats": g.get("sats"), "source": p["source"] if p else None}
        if p: out.update({"lat": p["lat"], "lon": p["lon"], "mph": p["mph"], "heading": p["heading"]})
        out["corridor"] = {k: self.settings.get(k) for k in ("corridor", "corridor_m", "far_m", "detail")}
        if p and g.get("alt") is not None:
            try: out["alt_msl"] = float(g["alt"])                          # GPS altitude above sea level: the follow script's ground fallback
            except (TypeError, ValueError): pass
        rt = (self.route or {}).get("t") if self.dest else None
        out["route_t"] = rt                                                 # changes whenever the route is (re)planned -> fetch /gev/route
        ft = self._fix_epoch(g) if p else None                              # when the GPS took the fix (its own UTC), not when it reached us
        if ft and out.get("t") and abs(float(out["t"]) - ft) < 5:
            out["fix_t"] = ft; out["fix_lag_s"] = round(float(out["t"]) - ft, 3)
        return out

    def route_geo(self):
        """the route being navigated, for the globe's progress-bar line: [[lat, lon], ...] along the road, and its plan time"""
        with self.lock: dest, r = self.dest, self.route
        if not dest or not r: return {"ok": True, "route_t": None, "points": []}
        return {"ok": True, "route_t": r.get("t"), "dest": dest.get("label"), "points": [[round(a, 6), round(b, 6)] for a, b in r["geo"]]}

    @staticmethod
    def _fix_epoch(g):
        """the fix's own UTC (NMEA hhmmss.ss + ddmmyy from the GIGA's G line) as a Unix time, or None"""
        try:
            hms, dmy = str(g.get("utc") or ""), str(g.get("date") or "")
            if len(hms) < 6 or len(dmy) != 6: return None
            import calendar
            sec = calendar.timegm((2000 + int(dmy[4:6]), int(dmy[2:4]), int(dmy[0:2]), int(hms[0:2]), int(hms[2:4]), 0, 0, 0, 0))
            return sec + float(hms[4:])
        except (TypeError, ValueError): return None

    # ---- commands
    def go(self, dest, label=None):
        """dest: 'text' or {lat, lon[, label]}; returns a spoken-style sentence"""
        pos = self.position()
        if isinstance(dest, str):
            if not self.gev.alive(): return "The map is not running on the deck, so I can't look that up."
            try: d = self.gev.geocode(dest)
            except Exception as e: return "The place lookup failed (%s)." % str(e)[:50]
            if not d: return "I couldn't find %s on the map." % dest
        else:
            d = {"lat": float(dest["lat"]), "lon": float(dest["lon"]), "label": str(label or dest.get("label") or "%.4f, %.4f" % (dest["lat"], dest["lon"]))}
        with self.lock:
            self.dest = d; self.route = None; self.spoken = {}; self.off_since = None
            self.state.update("nav", {"active": True, "status": "routing", "dest": d["label"], "dest_lat": d["lat"], "dest_lon": d["lon"]})
        if not pos: return "Heading for %s. I'll start the directions as soon as the deck has a GPS fix." % d["label"]
        err = self._plan(pos)
        if err: return "I found %s but the route failed: %s." % (d["label"], err)
        r = self.route; mins = max(1, round(r["durationS"] / 60))
        return "Routing to %s: %s, about %d minutes. %s" % (d["label"], fmt_dist(r["distanceM"], self.units), mins, self._step_sentence(0, lead=True) or "")

    def stop(self, quiet=False):
        with self.lock:
            was = self.dest is not None; self.dest = None; self.route = None; self.spoken = {}; self.off_since = None
            self.state.update("nav", {"active": False, "status": "idle", "dest": "", "step_text": "--", "step_dist": "--", "remaining": "--", "eta": "--", "off_route": False})
        return "Navigation stopped." if was else "There was no route running."

    def where(self):
        pos = self.position()
        if not pos: return {"fix": False, "text": "no GPS fix yet"}
        n = self.state.get("nav") or {}
        out = {"fix": True, "lat": round(pos["lat"], 5), "lon": round(pos["lon"], 5), "mph": round(pos["mph"]), "heading": pos["heading"], "source": pos["source"]}
        if n.get("active"): out.update({"destination": n.get("dest"), "next": n.get("step_text"), "in": n.get("step_dist"), "remaining": n.get("remaining"), "eta": n.get("eta")})
        return out

    # ---- routing
    def _plan(self, pos):
        dest = self.dest                                                    # STOP can clear self.dest while the route is being fetched
        if not dest: return "stopped"
        try:
            r = self.gev.route([(pos["lat"], pos["lon"]), (dest["lat"], dest["lon"])], self.profile)
        except Exception as e:
            self.state.update("nav", {"status": "route failed", "error": str(e)[:80]}); return str(e)[:80]
        geo = [(float(p[1]), float(p[0])) for p in r.get("geometry") or [] if len(p) >= 2]
        if len(geo) < 2: self.state.update("nav", {"status": "route failed", "error": "empty route"}); return "empty route"
        cum = [0.0]
        for i in range(1, len(geo)): cum.append(cum[-1] + haversine_m(geo[i - 1][0], geo[i - 1][1], geo[i][0], geo[i][1]))
        steps = r.get("steps") or []
        for s in steps:                                                     # each maneuver's place along the line
            s["along"] = self._along(geo, cum, float(s["lat"]), float(s["lon"]))[0]
        with self.lock:
            if self.dest is not dest: return "stopped"                    # stopped (or a new destination) while routing: drop this route
            self.route = {"geo": geo, "cum": cum, "steps": steps, "distanceM": float(r.get("distanceM") or cum[-1]), "durationS": float(r.get("durationS") or 0), "t": time.time(), "origin": (pos["lat"], pos["lon"])}
            self.spoken = {}; self.off_since = None; self.last_route_t = time.time(); self._view_seq += 1
        self.state.update("nav", {"status": "guiding", "error": "", "distance_m": self.route["distanceM"], "duration_s": self.route["durationS"], "steps": len(steps), "route_t": self.route["t"]})
        return None

    @staticmethod
    def _along(geo, cum, lat, lon):
        """nearest point on the polyline -> (distance along the route in m, cross-track distance in m, segment index)"""
        best = (0.0, float("inf"), 0)
        for i in range(1, len(geo)):
            a, b = geo[i - 1], geo[i]
            # local flat projection (good to a few m at street scale)
            kx = math.cos(math.radians(lat)) * 111320.0; ky = 110540.0
            ax, ay = (a[1] - lon) * kx, (a[0] - lat) * ky; bx, by = (b[1] - lon) * kx, (b[0] - lat) * ky
            dx, dy = bx - ax, by - ay; L2 = dx * dx + dy * dy
            t = 0.0 if L2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
            px, py = ax + t * dx, ay + t * dy; d = math.hypot(px, py)
            if d < best[1]: best = (cum[i - 1] + t * (cum[i] - cum[i - 1]), d, i - 1)
        return best

    def _step_sentence(self, idx, lead=False, dist_m=None):
        r = self.route
        if not r or idx >= len(r["steps"]): return ""
        s = r["steps"][idx]; ins = str(s.get("instruction") or "").strip().rstrip(".")
        if s.get("type") == "arrive":                                        # OSRM's "You have arrived" reads wrong ahead of time
            side = s.get("modifier"); ins = "your destination is on the %s" % side if side in ("left", "right") else "you reach your destination"
        if not ins: return ""
        if s.get("type") == "depart" and lead: return ins + "."
        if dist_m is not None and dist_m > 60: return "In %s, %s." % (spoken_dist(dist_m, self.units), ins[0].lower() + ins[1:])
        return ins + "."

    # ---- the 1 Hz tick
    def run(self):
        while True:
            try: self.tick()
            except Exception as e: self.state.set("nav.error", str(e)[:80])
            time.sleep(1.0)

    def tick(self):
        pos = self.position(); self.state.set("nav.fix", bool(pos))
        if pos:
            if not self.trail or haversine_m(self.trail[-1][0], self.trail[-1][1], pos["lat"], pos["lon"]) > 8:
                self.trail.append((pos["lat"], pos["lon"])); self.trail = self.trail[-400:]
        with self.lock: dest, r = self.dest, self.route
        if not dest: return
        if not pos: self.state.set("nav.status", "waiting for GPS"); return
        if not r:
            if time.time() - self.last_route_t > 5: self._plan(pos)
            return
        along, xtrack, seg = self._along(r["geo"], r["cum"], pos["lat"], pos["lon"])
        remaining = max(0.0, r["cum"][-1] - along)
        # the next maneuver ahead of us (steps are sorted along the route; 'arrive' is the last)
        steps = r["steps"]; nxt = None
        for s in steps:
            if s.get("type") == "depart": continue
            if s["along"] - along > -15: nxt = s; break
        speed_ms = max(pos["mph"] * 0.44704, 0.0)
        eta_s = remaining / max(speed_ms, 8.0) if r["durationS"] <= 0 else remaining / max(1e-6, r["distanceM"]) * r["durationS"]
        eta = time.strftime("%H:%M", time.localtime(time.time() + eta_s))
        n = {"status": "guiding", "remaining": fmt_dist(remaining, self.units), "remaining_m": round(remaining), "eta": eta, "eta_min": round(eta_s / 60),
             "mph": round(pos["mph"]), "xtrack_m": round(xtrack), "along_m": round(along)}
        if nxt:
            d = max(0.0, nxt["along"] - along); n.update({"step_text": nxt.get("instruction") or "--", "step_dist": fmt_dist(d, self.units), "step_dist_m": round(d), "step_type": nxt.get("type"), "step_modifier": nxt.get("modifier"), "step_index": nxt["index"]})
            self._announce(nxt, d, speed_ms)
        else: n.update({"step_text": "--", "step_dist": "--"})
        # arrival
        if haversine_m(pos["lat"], pos["lon"], dest["lat"], dest["lon"]) < self.ARRIVE_M or (remaining < self.ARRIVE_M and xtrack < self.OFF_ROUTE_M):
            self.state.update("nav", dict(n, status="arrived", step_text="Arrived", step_dist=""))
            self.say("You have arrived at %s." % dest["label"]); self.stop(); return
        # off route: a sustained cross-track distance (not a GPS blip) -> plan again from here
        if xtrack > self.OFF_ROUTE_M:
            self.off_since = self.off_since or time.time(); n["off_route"] = True
            if time.time() - self.off_since > self.OFF_ROUTE_S and time.time() - self.last_route_t > self.REROUTE_GAP_S:
                self.state.update("nav", dict(n, status="re-routing")); self.say("Re-routing.")
                if not self._plan(pos):
                    i = 1 if len(self.route["steps"]) > 1 else 0; s = self.route["steps"][i]
                    self.spoken.setdefault(s["index"], set()).add("far"); self.say(self._step_sentence(i, dist_m=s["along"]))
                return
        else: self.off_since = None; n["off_route"] = False
        self.state.update("nav", n)

    def _announce(self, step, dist_m, speed_ms):
        """each maneuver is spoken at most three times: far out (~1 mi / 2 km on fast roads), near (10 s of travel, min 150 m), and at it"""
        key = step["index"]; said = self.spoken.setdefault(key, set())
        far = 1600.0 if self.units != "metric" else 2000.0
        near = max(150.0, min(500.0, speed_ms * 12))
        if dist_m <= 30 and "now" not in said: said.update({"now", "near", "far"}); return self.say(self._step_sentence(key))
        if dist_m <= near and "near" not in said: said.update({"near", "far"}); return self.say(self._step_sentence(key, dist_m=dist_m))
        if near < dist_m <= far and speed_ms > 12 and "far" not in said and step.get("type") not in ("arrive",): said.add("far"); return self.say(self._step_sentence(key, dist_m=dist_m))

    # ---- the globe's view for the MAP tab (embed.js applies: layers, annotations, a 2 s camera flight)
    def view(self, follow=None, layers=None):
        pos = self.position(); n = self.state.get("nav") or {}; st = self.settings
        if follow is None: follow = st.get("camera", "chase") == "chase"
        with self.lock: dest, r = self.dest, self.route
        ann = []
        # (no pin for the deck itself any more: the globe's follow script draws the live marker; a posted pin only moved when a view
        # was posted and sat behind the car - owner's photos 2026-10-20)
        if dest:
            ann.append({"type": "pin", "latitude": round(dest["lat"], 6), "longitude": round(dest["lon"], 6), "label": dest["label"][:60], "color": "red"})
            # (no "route" annotation any more: the globe's follow script draws the route the deck is navigating, from /gev/route,
            #  as an orange-ahead / amber-behind progress bar - the annotation path needed the globe to re-route on its own and
            #  drew nothing on the deck, owner's photo 2026-10-20)
        # (ALPR / Flock readers, DOT events, Rad detections and reports are drawn by the globe's follow script from /gev/alerts now)
        if pos:
            mph = pos["mph"]; hd = pos["heading"] if pos["heading"] is not None and mph > 2 else 0.0
            alt = 400 + min(1600, mph * 25) if dest else 1200
            if st.get("camera") == "top": cam = {"lat": round(pos["lat"], 6), "lon": round(pos["lon"], 6), "altitude_m": round(alt), "heading_deg": round(hd, 1) if dest else 0, "pitch_deg": -90}
            elif follow and dest:                                            # chase camera: behind the deck, looking along the heading
                back = alt * 0.9; lat2 = pos["lat"] - (back / 110540.0) * math.cos(math.radians(hd)); lon2 = pos["lon"] - (back / (111320.0 * math.cos(math.radians(pos["lat"])) or 1)) * math.sin(math.radians(hd))
                cam = {"lat": round(lat2, 6), "lon": round(lon2, 6), "altitude_m": round(alt), "heading_deg": round(hd, 1), "pitch_deg": -48}
            else: cam = {"lat": round(pos["lat"], 6), "lon": round(pos["lon"], 6), "altitude_m": round(alt), "heading_deg": round(hd, 1) if dest else 0, "pitch_deg": -90 if not dest else -60}
        elif dest: cam = {"lat": round(dest["lat"], 6), "lon": round(dest["lon"], 6), "altitude_m": 3000, "heading_deg": 0, "pitch_deg": -90}
        else: cam = None
        return {"ok": True, "fix": bool(pos), "camera": cam, "annotations": ann[:24], "layers": list(layers or st.get("layers") or []), "style": st.get("style") or None, "map": st.get("map") or None,
                "camera_mode": st.get("camera"), "nav": n, "seq": self._view_seq, "requested": self.requested_view, "settings": st}

    def request_view(self, view):
        """a show_in_gods_eye_view answer from the mind: the MAP tab applies it once (and leaves the chase camera until the next drive update)"""
        self._view_seq += 1; self.requested_view = {"seq": self._view_seq, "view": view, "t": time.time()}


# ---------------------------------------------------------------- the mind's tools on the deck (function-calling specs, OpenAI shape)
DECK_TOOLS = [
    {"type": "function", "function": {"name": "navigate_to", "description": "Start turn-by-turn driving directions on the cyberdeck to a place name, address or lat/lon. The deck speaks the turns and shows the route on the map.",
                                      "parameters": {"type": "object", "properties": {"destination": {"type": "string", "description": "place name or address"}, "lat": {"type": "number"}, "lon": {"type": "number"}}, "required": []}}},
    {"type": "function", "function": {"name": "stop_navigation", "description": "Stop the current driving directions on the cyberdeck.", "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {"name": "where_am_i", "description": "The cyberdeck's current GPS position, speed, heading, and the state of the drive (destination, next turn, remaining distance, ETA).", "parameters": {"type": "object", "properties": {}}}},
]


SKIP_GEV_TOOLS = {"panel_request"}                                        # the panel's own file fetches (needs its key); nothing for the mind


def gev_tool_specs(gev, limit=32):
    """the globe's MCP tools as OpenAI function specs for the mind; the deck runs the calls (see Deck.run_tool)"""
    out = []
    try: tools = gev.tools()
    except Exception: return out
    for t in [t for t in tools if t["name"] not in SKIP_GEV_TOOLS][:limit]:
        schema = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}}
        out.append({"type": "function", "function": {"name": t["name"], "description": str(t.get("description") or t.get("title") or "")[:600], "parameters": schema}})
    return out
