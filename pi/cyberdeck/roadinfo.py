"""Road info for the MAP tab (owner 2026-10-20: "posted speed limits ... license plate readers / Flock cameras, reported police /
emergency equipment and accidents").

  speed limit   the road under the deck from Valhalla's map data (valhalla1.openstreetmap.de /locate, the same FOSSGIS service the
                globe falls back to for routes; OSM maxspeed, km/h -> mph). Asked every few seconds while moving, matched to the
                deck's heading, cached per OSM way. 0 / missing = the road has no posted limit in OSM: shown as unknown, never guessed.
  events        Alabama DOT's live traffic events (ALGO Traffic, api.algotraffic.com/v4.0/TrafficEvents, public): crashes, disabled /
                abandoned vehicles, closures, major roadwork. Refreshed every 10 min, kept within EVENTS_KM of the deck.
  readers       ALPR / Flock cameras from roadwatch (this Pi, OpenStreetMap / DeFlock data) within READERS_KM.
  detections    where Rad alerted (radar bridge state radar.*): K / Ka / X / laser = police equipment Rad actually heard; kept 2 h.
  reports       what the owner marks with the map's REPORT button (police, crash, hazard); kept 2 h, saved across restarts.

There is no public feed of crowd police reports (Waze has them but offers no public data access, and scraping it is against its
terms), so police on the map = Rad's own detections + the owner's reports.

GET /gev/alerts (cyberdeck.py) returns all of it for the globe's follow script and the MAP HUD; POST /report {kind} adds a report.
"""
import json, math, os, threading, time, urllib.parse, urllib.request

VALHALLA = "https://valhalla1.openstreetmap.de"
ALGO_EVENTS = "https://api.algotraffic.com/v4.0/TrafficEvents"
UA = "cyberdeck/0.3 (personal dashboard; owner's car)"
EVENTS_KM = 80
READERS_KM = 5
KEEP_S = 2 * 3600
REPORTS_FILE = os.path.expanduser("~/.config/cyberdeck/reports.json")
REGION_FILE = os.path.expanduser("~/.config/cyberdeck/alpr_region.json")
REPORT_KINDS = {"police": "Police reported", "crash": "Crash reported", "hazard": "Hazard reported", "emergency": "Emergency vehicles"}


def dist_m(a_lat, a_lon, b_lat, b_lon):
    k = math.cos(math.radians((a_lat + b_lat) / 2))
    return math.hypot((b_lat - a_lat) * 111320, (b_lon - a_lon) * 111320 * k)


def bearing(a_lat, a_lon, b_lat, b_lon):
    y = math.sin(math.radians(b_lon - a_lon)) * math.cos(math.radians(b_lat))
    x = math.cos(math.radians(a_lat)) * math.sin(math.radians(b_lat)) - math.sin(math.radians(a_lat)) * math.cos(math.radians(b_lat)) * math.cos(math.radians(b_lon - a_lon))
    return (math.degrees(math.atan2(y, x)) + 360) % 360


class RoadInfo(threading.Thread):
    def __init__(self, cfg, state, nav):
        super().__init__(daemon=True)
        c = cfg.get("roadinfo") or {}
        self.state, self.nav = state, nav
        self.roadwatch = str(c.get("roadwatch") or "http://127.0.0.1:8096").rstrip("/")
        self.lock = threading.Lock()
        self.road = {}; self._road_at = 0.0; self._road_pos = None; self._ways = {}
        self.events = []; self._events_at = 0.0; self.events_error = ""
        self.readers = []; self._readers_at = 0.0; self._readers_pos = None
        self.detections = []; self._radar_was = False
        self.reports = self._load_reports()

    # ---- speed limit
    def _speed_limit(self, pos):
        loc = {"lat": round(pos["lat"], 6), "lon": round(pos["lon"], 6)}
        if pos.get("heading") is not None and (pos.get("mph") or 0) >= 4: loc.update({"heading": round(float(pos["heading"])), "heading_tolerance": 50})
        q = urllib.parse.quote(json.dumps({"locations": [loc], "verbose": True}))
        req = urllib.request.Request(VALHALLA + "/locate?json=" + q, headers={"User-Agent": UA})
        d = json.loads(urllib.request.urlopen(req, timeout=8).read())
        edges = (d[0].get("edges") if d else None) or []
        # prefer a named road with a posted limit; Valhalla lists both directions of the nearest way first
        best = None
        for e in edges:
            ei = e.get("edge_info") or {}; ed = e.get("edge") or {}
            cand = {"way_id": ei.get("way_id"), "name": ", ".join((ei.get("names") or [])[:2]), "limit_kmh": int(ei.get("speed_limit") or 0),
                    "class": (ed.get("classification") or {}).get("classification") if isinstance(ed.get("classification"), dict) else None}
            if best is None or (cand["limit_kmh"] and not best["limit_kmh"]): best = cand
            if cand["limit_kmh"]: break
        return best

    def _update_road(self, pos):
        now = time.time()
        moved = self._road_pos is None or dist_m(self._road_pos[0], self._road_pos[1], pos["lat"], pos["lon"]) > 60
        if not moved and now - self._road_at < 30: return
        if now - self._road_at < 3: return
        self._road_at = now; self._road_pos = (pos["lat"], pos["lon"])
        try:
            r = self._speed_limit(pos)
        except Exception as e:
            with self.lock: self.road = {**self.road, "error": str(e)[:80], "stale": True}
            return
        if not r: return
        kmh = r["limit_kmh"]
        mph = int(5 * round(kmh / 1.609344 / 5)) if kmh else None        # US limits are posted in 5 mph steps
        with self.lock:
            self.road = {"name": r["name"], "class": r["class"], "way_id": r["way_id"], "limit_mph": mph, "limit_kmh": kmh or None, "t": now, "source": "OpenStreetMap via Valhalla"}
        self.state.set("road", dict(self.road))

    # ---- Alabama DOT events
    def _update_events(self, pos):
        now = time.time()
        if now - self._events_at < (600 if self.events or not self.events_error else 120): return
        self._events_at = now
        try:
            req = urllib.request.Request(ALGO_EVENTS, headers={"User-Agent": UA, "Accept": "application/json"})
            d = json.loads(urllib.request.urlopen(req, timeout=30).read())
            self.events_error = ""
        except Exception as e:
            self.events_error = str(e)[:100]; return
        out = []
        for ev in d if isinstance(d, list) else []:
            if not ev.get("active", True): continue
            typ, sev = ev.get("type") or "", ev.get("severity") or ""
            if typ == "Facility": continue
            if typ == "Roadwork" and sev not in ("MajorDelay", "Closed"): continue          # only roadwork that matters
            loc = ev.get("startLocation") or {}
            lat, lon = loc.get("latitude"), loc.get("longitude")
            if lat is None or lon is None: continue
            d_km = dist_m(pos["lat"], pos["lon"], lat, lon) / 1000
            if d_km > EVENTS_KM: continue
            kind = "crash" if typ == "Crash" else "closure" if sev == "Closed" else "roadwork" if typ == "Roadwork" else "incident"
            out.append({"id": "algo/%s" % ev.get("id"), "kind": kind, "lat": float(lat), "lon": float(lon), "title": (ev.get("title") or typ)[:40],
                        "where": (ev.get("shortSubTitle") or loc.get("displayRouteDesignator") or "")[:60], "severity": sev, "km": round(d_km, 1)})
        out.sort(key=lambda e: e["km"])
        with self.lock: self.events = out[:60]

    # ---- ALPR / Flock (roadwatch)
    def _update_readers(self, pos):
        now = time.time()
        moved = self._readers_pos is None or dist_m(self._readers_pos[0], self._readers_pos[1], pos["lat"], pos["lon"]) > 400
        if not moved and now - self._readers_at < 60: return
        self._readers_at = now; self._readers_pos = (pos["lat"], pos["lon"])
        cams = {}
        try:                                                           # roadwatch's live set (it adds what it fetches as the car moves)
            d = json.loads(urllib.request.urlopen(self.roadwatch + "/api/cameras?lat=%.5f&lon=%.5f&r=%d" % (pos["lat"], pos["lon"], READERS_KM * 1000), timeout=5).read())
            for c in d.get("cameras") or []: cams[str(c.get("id"))] = c
        except Exception:
            pass
        for cid, c in self._region().items():                          # + the regional preload (all ALPR in OSM around Alabama)
            if cid not in cams and abs(c["lat"] - pos["lat"]) < 0.06 and abs(c["lon"] - pos["lon"]) < 0.07 and dist_m(pos["lat"], pos["lon"], c["lat"], c["lon"]) <= READERS_KM * 1000:
                cams[cid] = {"id": cid, **c}
        out = []
        for c in cams.values():
            if c.get("lat") is None: continue
            t = c.get("tags") or {}
            brand = t.get("manufacturer") or t.get("brand") or t.get("operator") or c.get("manufacturer") or c.get("operator") or "ALPR"
            out.append({"id": "alpr/%s" % (c.get("id") or "%.5f,%.5f" % (c["lat"], c["lon"])), "kind": "flock" if "flock" in str(brand).lower() else "alpr",
                        "lat": float(c["lat"]), "lon": float(c["lon"]), "title": str(brand)[:24], "direction": t.get("direction") or t.get("camera:direction")})
        with self.lock: self.readers = out[:80]
        self.state.set("nav.readers_near", sum(1 for r in out if dist_m(pos["lat"], pos["lon"], r["lat"], r["lon"]) < 3000))

    def _region(self):
        """~/.config/cyberdeck/alpr_region.json: every ALPR mapped in OSM around Alabama (bulk Overpass download), reloaded when it changes"""
        try: m = os.path.getmtime(REGION_FILE)
        except OSError: return {}
        if m != getattr(self, "_region_m", None):
            try: self._region_cams = json.load(open(REGION_FILE)).get("cameras", {})
            except (OSError, ValueError): self._region_cams = {}
            self._region_m = m
        return self._region_cams

    # ---- Rad's detections
    def _update_detections(self, pos):
        r = self.state.get("radar") or {}
        on = bool(r.get("alert"))
        if on and not self._radar_was:
            band = str(r.get("band") or r.get("band_raw") or "radar")
            with self.lock:
                self.detections.append({"id": "rad/%d" % int(time.time()), "kind": "detection", "lat": pos["lat"], "lon": pos["lon"],
                                        "title": ("Rad: %s" % band)[:24], "t": time.time()})
        self._radar_was = on
        cut = time.time() - KEEP_S
        with self.lock: self.detections = [x for x in self.detections if x["t"] >= cut][-40:]

    # ---- owner's reports
    def _load_reports(self):
        try: return [r for r in json.load(open(REPORTS_FILE)) if time.time() - r.get("t", 0) < KEEP_S]
        except (OSError, ValueError): return []

    def report(self, kind):
        kind = str(kind or "police").lower()
        if kind not in REPORT_KINDS: return {"ok": False, "error": "kind: " + " | ".join(REPORT_KINDS)}
        pos = self.nav.position()
        if not pos: return {"ok": False, "error": "no GPS fix to place the report"}
        r = {"id": "rep/%d" % int(time.time() * 1000), "kind": kind, "lat": pos["lat"], "lon": pos["lon"], "title": REPORT_KINDS[kind], "t": time.time()}
        with self.lock:
            self.reports = [x for x in self.reports if time.time() - x["t"] < KEEP_S] + [r]
            try:
                os.makedirs(os.path.dirname(REPORTS_FILE), exist_ok=True)
                with open(REPORTS_FILE + ".tmp", "w") as f: json.dump(self.reports, f)
                os.replace(REPORTS_FILE + ".tmp", REPORTS_FILE)
            except OSError: pass
        return {"ok": True, "report": r, "message": "%s marked here" % REPORT_KINDS[kind]}

    # ---- for the globe and the HUD
    def alerts(self):
        pos = self.nav.position()
        with self.lock:
            items = list(self.readers) + list(self.events) + list(self.detections) + [r for r in self.reports if time.time() - r["t"] < KEEP_S]
            road = dict(self.road)
        ahead = None
        if pos:
            hd = pos.get("heading")
            for it in items:                                           # the nearest thing ahead of the deck (within 2 km, +-35 deg)
                d = dist_m(pos["lat"], pos["lon"], it["lat"], it["lon"])
                it["m"] = round(d)
                if d < 2000 and hd is not None and (pos.get("mph") or 0) >= 4:
                    off = abs((bearing(pos["lat"], pos["lon"], it["lat"], it["lon"]) - float(hd) + 540) % 360 - 180)
                    if off <= 35 and (ahead is None or d < ahead["m"]): ahead = it
        mph = round(pos["mph"]) if pos else None
        over = bool(road.get("limit_mph") and mph is not None and mph > road["limit_mph"] + 5)
        return {"ok": True, "road": road, "mph": mph, "over": over, "ahead": ahead, "items": items, "events_error": self.events_error,
                "counts": {"readers": len(self.readers), "events": len(self.events), "detections": len(self.detections), "reports": len(self.reports)}}

    def _events_loop(self):                                            # its own thread: the statewide feed can take tens of seconds
        while True:
            try:
                pos = self.nav.position()
                if pos: self._update_events(pos)
            except Exception as e:
                self.events_error = str(e)[:100]
            time.sleep(5)

    def run(self):
        threading.Thread(target=self._events_loop, daemon=True).start()
        while True:
            try:
                pos = self.nav.position()
                if pos:
                    self._update_detections(pos)
                    self._update_road(pos)
                    self._update_readers(pos)
            except Exception as e:
                self.state.set("roadinfo.error", str(e)[:120])
            time.sleep(1.0)
