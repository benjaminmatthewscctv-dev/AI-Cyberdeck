#!/usr/bin/env python3
"""routing.py - which road the deck's navigation takes. nav.py calls Planner.plan().

Until 2026-11-28 nav.py asked the map server's /api/route for one route and followed it: OSRM's, or Valhalla's when OSRM
did not answer - two engines with different speed models, so the same trip could come back as different roads, and
there was never a choice between routes. Here every plan asks ONE engine (Valhalla on the public FOSSGIS server, no key)
for its route and its alternates and picks by rule:

    pref "fastest"   the least driving time (default)
    pref "shortest"  the least distance
    covert           the fewest licence plate readers passed (ALPR / Flock Safety cameras, the ones roadwatch maps from
                     OpenStreetMap - DeFlock's data), then the rule above

Covert mode works by asking again with the readers on the best route so far fenced off (Valhalla's exclude_polygons, a
small octagon round each reader), until a route passes none, nothing more can be avoided, or the request budget is
spent. A reader at the start or the destination cannot be avoided and is reported instead. The answer says what it cost:
readers avoided, readers still on the route, minutes added against the fastest route.

What it cannot know: readers nobody has mapped, and traffic (no free keyless service gives live traffic) - "fastest" is
the fastest by road class and speed limit.

The payload returned is the map server's /api/route shape, so nav.py's turn-by-turn reads it unchanged:
    {ok, distanceM, durationS, geometry [[lon, lat], ...], steps [{index, type, modifier, exit, name, ref, distanceM,
     durationS, lon, lat, instruction}], plan {...}}

Standard library only. Command line, for a look without the deck:
    python3 routing.py 34.7304,-86.5861 35.0456,-85.3097 --covert [--shortest] [--cameras alpr_cache.json]
"""
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

VALHALLA_BASE = os.environ.get("VALHALLA_BASE", "https://valhalla1.openstreetmap.de")
USER_AGENT = "cyberdeck-nav/1.1 (personal cyberdeck)"
MIN_GAP_S = 1.1                  # the FOSSGIS servers ask for one request a second at most
OVERPASS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter")
# the public server's limits on exclude_polygons, measured 2026-11-28: 100 corners in all (a ring's closing corner counts)
# and 10 km of outline in all. That is 20 to 25 fenced reader sites a request. An engine of your own (nav.valhalla_url)
# can be given far higher limits (nav.fence_vertices / nav.fence_outline_m): then every reader near the trip is fenced at once.
MAX_FENCE_VERTICES = 100
MAX_FENCE_M = 9500.0


class RouteError(RuntimeError):
    """the engine answered, and the answer is that there is no such route"""


class RouteUnavailable(RuntimeError):
    """the engine could not be reached (no internet, timeout, rate limit)"""


# ---------------------------------------------------------------------------------------------------------------- geometry
def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 12742000.0 * math.asin(math.sqrt(a))


def decode_polyline6(s):
    """Valhalla's encoded shape -> [(lat, lon), ...]"""
    out, i, lat, lon, n = [], 0, 0, 0, len(s)
    while i < n:
        for which in (0, 1):
            shift = result = 0
            while True:
                b = ord(s[i]) - 63; i += 1
                result |= (b & 0x1F) << shift; shift += 5
                if b < 0x20 or i >= n: break
            d = ~(result >> 1) if result & 1 else result >> 1
            if which == 0: lat += d
            else: lon += d
        out.append((lat / 1e6, lon / 1e6))
    return out


def _seg_dist_m(lat, lon, a, b):
    """metres from a point to the segment a-b ((lat, lon) pairs); flat-earth, fine for segments of a few km"""
    kx = 111320.0 * math.cos(math.radians(lat)); ky = 110540.0
    ax, ay = (a[1] - lon) * kx, (a[0] - lat) * ky
    bx, by = (b[1] - lon) * kx, (b[0] - lat) * ky
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 <= 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / L2))
    return math.hypot(ax + t * dx, ay + t * dy)


def fences(cams, radius_m, max_vertices=MAX_FENCE_VERTICES, max_outline_m=MAX_FENCE_M, join_m=90.0):
    """Fence off readers, in the order given, with as few polygon corners as the engine's limits allow.
    -> (rings [[[lon, lat], ...], ...], how many of `cams` they cover). A reader on its own gets a triangle round its
    circle (4 corners with the closing one); readers within join_m of each other (the two or three at one junction)
    share one rectangle (5 corners). Stops at the first reader that would go over a limit, so the cover is a prefix."""
    groups = []                                                       # [[cam, ...], ...] in first-seen order
    for c in cams:
        for g in groups:
            if haversine_m(g[0]["lat"], g[0]["lon"], c["lat"], c["lon"]) <= join_m: g.append(c); break
        else: groups.append([c])
    order = {id(c): i for i, c in enumerate(cams)}
    rings, verts, outline, covered = [], 0, 0.0, 0
    for g in groups:
        lat0 = sum(c["lat"] for c in g) / len(g); kx = 111320.0 * math.cos(math.radians(lat0)); ky = 110540.0
        if len(g) == 1:
            c = g[0]; r = 2.06 * radius_m                              # corners of the triangle whose inner circle is radius_m (+3 %: coordinates are rounded)
            ring = [[round(c["lon"] + r * math.cos(a) / kx, 6), round(c["lat"] + r * math.sin(a) / ky, 6)] for a in (math.pi / 2, math.pi * 7 / 6, math.pi * 11 / 6)]
            per = 3.0 * math.sqrt(3.0) * r
        else:
            s, n = min(c["lat"] for c in g) - radius_m / ky, max(c["lat"] for c in g) + radius_m / ky
            w, e = min(c["lon"] for c in g) - radius_m / kx, max(c["lon"] for c in g) + radius_m / kx
            ring = [[round(w, 6), round(s, 6)], [round(e, 6), round(s, 6)], [round(e, 6), round(n, 6)], [round(w, 6), round(n, 6)]]
            per = 2.0 * ((n - s) * ky + (e - w) * kx)
        if verts + len(ring) + 1 > max_vertices or outline + per > max_outline_m: break
        rings.append(ring + [ring[0]]); verts += len(ring) + 1; outline += per
        covered = max(covered, max(order[id(c)] for c in g) + 1)
    # a prefix only: a later reader that joined an early group is covered too, but everything past the first gap is not
    done = set(id(c) for g in groups[:len(rings)] for c in g)
    n = 0
    while n < len(cams) and id(cams[n]) in done: n += 1
    return rings, n


# ----------------------------------------------------------------------------------------------------------------- readers
CELL = 0.005                     # degrees: ~550 m north-south, ~450 m east-west at 35 N


class Readers:
    """the mapped plate readers, in a grid so a route of thousands of points is checked against thousands of readers fast"""

    def __init__(self, cameras=()):
        self.cams = {}               # id -> {id, lat, lon, label}
        self.grid = {}
        self.add(cameras)

    def add(self, cameras):
        n = 0
        for c in cameras or ():
            try: lat, lon = float(c["lat"]), float(c["lon"])
            except (KeyError, TypeError, ValueError): continue
            cid = str(c.get("id") or "%.6f,%.6f" % (lat, lon))
            if cid in self.cams: continue
            tags = c.get("tags") or {}
            label = str(c.get("label") or c.get("operator") or tags.get("operator") or c.get("manufacturer") or tags.get("manufacturer") or tags.get("brand") or "reader")[:40]
            self.cams[cid] = {"id": cid, "lat": lat, "lon": lon, "label": label}
            self.grid.setdefault((int(math.floor(lat / CELL)), int(math.floor(lon / CELL))), []).append(cid)
            n += 1
        return n

    def __len__(self):
        return len(self.cams)

    def on_route(self, geo, radius_m):
        """readers within radius_m of the line geo [(lat, lon), ...], in the order the route meets them:
        [{id, lat, lon, label, off_m, along_m}]"""
        if not self.cams or len(geo) < 2: return []
        best = {}                                                    # id -> (off_m, along_m)
        reach = max(1, int(math.ceil(radius_m / 400.0)))             # cells to look across
        along = 0.0
        for i in range(1, len(geo)):
            a, b = geo[i - 1], geo[i]
            seg = haversine_m(a[0], a[1], b[0], b[1])
            steps = max(1, int(seg // 300) + 1)                      # a long straight segment is sampled every <= 300 m
            seen = set()
            for k in range(steps + 1):
                t = k / steps
                cy = int(math.floor((a[0] + (b[0] - a[0]) * t) / CELL)); cx = int(math.floor((a[1] + (b[1] - a[1]) * t) / CELL))
                for gy in range(cy - reach, cy + reach + 1):
                    for gx in range(cx - reach, cx + reach + 1):
                        if (gy, gx) in seen: continue
                        seen.add((gy, gx))
                        for cid in self.grid.get((gy, gx), ()):
                            c = self.cams[cid]
                            d = _seg_dist_m(c["lat"], c["lon"], a, b)
                            if d <= radius_m and (cid not in best or d < best[cid][0]):
                                best[cid] = (d, along + min(seg, haversine_m(a[0], a[1], c["lat"], c["lon"])))
            along += seg
        out = [dict(self.cams[cid], off_m=round(d), along_m=round(al)) for cid, (d, al) in best.items()]
        out.sort(key=lambda c: c["along_m"])
        return out


class ReaderStore:
    """where the deck's reader map comes from: roadwatch's cache on this Pi (~/roadwatch/alpr_cache.json, kept current
    round the car by roadwatch) plus this module's own top-ups for a route's whole area (Overpass, when there is
    internet), kept in ~/.config/cyberdeck/alpr_route.json. Nothing is ever dropped, so a trip planned once stays covered offline."""
    TOPUP_AGE_S = 7 * 86400
    MAX_BOX_DEG2 = 6.0

    def __init__(self, roadwatch_cache="~/roadwatch/alpr_cache.json", own_cache="~/.config/cyberdeck/alpr_route.json", fetch=True):
        self.roadwatch_cache = os.path.expanduser(roadwatch_cache); self.own_cache = os.path.expanduser(own_cache)
        self.fetch = fetch; self.lock = threading.Lock()
        self._rw_mtime = None; self._readers = Readers(); self._own = {"cameras": {}, "boxes": []}
        self.note = ""
        try:
            d = json.load(open(self.own_cache))
            if isinstance(d.get("cameras"), dict): self._own = {"cameras": d["cameras"], "boxes": list(d.get("boxes") or [])}
        except (OSError, ValueError): pass
        self._load()

    def _load(self):
        try: m = os.path.getmtime(self.roadwatch_cache)
        except OSError: m = None
        if m != self._rw_mtime or not len(self._readers):
            r = Readers()
            try:
                cams = (json.load(open(self.roadwatch_cache)) or {}).get("cameras") or {}
                r.add(dict(c, id=cid) for cid, c in cams.items())
            except (OSError, ValueError): pass
            r.add(dict(c, id=cid) for cid, c in self._own["cameras"].items())
            self._readers = r; self._rw_mtime = m

    def readers(self, box=None):
        """box (south, west, north, east): the area a route runs through - topped up from Overpass when it is not covered yet"""
        with self.lock:
            self._load()
            if box and self.fetch: self._top_up(box)
            return self._readers

    def _covered(self, box):
        now = time.time()
        return any(b[0] <= box[0] and b[1] <= box[1] and b[2] >= box[2] and b[3] >= box[3] and now - b[4] < self.TOPUP_AGE_S for b in self._own["boxes"] if len(b) >= 5)

    def _top_up(self, box):
        s, w, n, e = box
        if self._covered(box): self.note = ""; return
        if (n - s) * (e - w) > self.MAX_BOX_DEG2:
            self.note = "the trip is too long to refresh the reader map in one go"; return
        q = '[out:json][timeout:15];(node["surveillance:type"="ALPR"](%.5f,%.5f,%.5f,%.5f);node["surveillance:type"="alpr"](%.5f,%.5f,%.5f,%.5f););out body;' % (s, w, n, e, s, w, n, e)
        err = None
        for url in OVERPASS[:2]:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=12) as r: els = json.loads(r.read()).get("elements", [])
                new = 0
                for el in els:
                    if el.get("type") == "node" and "lat" in el:
                        cid = "node/%s" % el["id"]
                        if cid not in self._own["cameras"]: new += 1
                        self._own["cameras"][cid] = {"lat": el["lat"], "lon": el["lon"], "tags": el.get("tags", {})}
                self._own["boxes"] = [b for b in self._own["boxes"] if len(b) >= 5 and time.time() - b[4] < self.TOPUP_AGE_S][-40:] + [[s, w, n, e, time.time()]]
                self._readers.add(dict(c, id=cid) for cid, c in self._own["cameras"].items())
                try:
                    os.makedirs(os.path.dirname(self.own_cache), exist_ok=True)
                    tmp = self.own_cache + ".tmp"
                    with open(tmp, "w") as f: json.dump(self._own, f)
                    os.replace(tmp, self.own_cache)
                except OSError: pass
                self.note = ""; return
            except Exception as ex:                                  # noqa: BLE001 - best effort: the cached map still answers
                err = ex
        self.note = "the reader map for this trip could not be refreshed (%s)" % str(err)[:60]


# ------------------------------------------------------------------------------------------------------- Valhalla -> payload
def _maneuver(m):
    """Valhalla maneuver type -> the OSRM-style (type, modifier, exit) nav.py and the display's arrows know"""
    t = int(m.get("type") or 0)
    if t in (1, 2, 3): return "depart", {2: "right", 3: "left"}.get(t), None
    if t in (4, 5, 6): return "arrive", {5: "right", 6: "left"}.get(t), None
    turn = {9: "slight right", 10: "right", 11: "sharp right", 12: "uturn", 13: "uturn", 14: "sharp left", 15: "left", 16: "slight left"}
    if t in turn: return "turn", turn[t], None
    other = {17: ("on ramp", "straight"), 18: ("on ramp", "right"), 19: ("on ramp", "left"), 20: ("off ramp", "right"), 21: ("off ramp", "left"),
             23: ("fork", "slight right"), 24: ("fork", "slight left"), 25: ("merge", "straight"), 37: ("merge", "slight right"), 38: ("merge", "slight left")}
    if t in other: return other[t][0], other[t][1], None
    if t == 26: return "roundabout", None, m.get("roundabout_exit_count") if isinstance(m.get("roundabout_exit_count"), int) else None
    if t == 27: return "exit roundabout", None, None
    return "continue", "straight", None


def trip_to_payload(trip):
    """one Valhalla trip -> the /api/route payload (see the module text), or None when it has no line"""
    geo, steps = [], []
    for leg in trip.get("legs") or []:
        shape = decode_polyline6(leg.get("shape") or "")
        if not shape: continue
        for m in leg.get("maneuvers") or []:
            typ, mod, ex = _maneuver(m)
            dist = max(0, round(float(m.get("length") or 0) * 1000)); dur = max(0, round(float(m.get("time") or 0)))
            if typ == "exit roundabout" and steps and steps[-1]["type"] == "roundabout":      # one instruction per decision
                steps[-1]["distanceM"] += dist; steps[-1]["durationS"] += dur
                continue
            lat, lon = shape[min(int(m.get("begin_shape_index") or 0), len(shape) - 1)]
            names = m.get("street_names") or m.get("begin_street_names") or []
            steps.append({"index": len(steps), "type": typ, "modifier": mod, "exit": ex, "name": str(names[0]) if names else "", "ref": None,
                          "distanceM": dist, "durationS": dur, "lon": round(lon, 6), "lat": round(lat, 6),
                          "instruction": str(m.get("instruction") or "").strip().rstrip(".")})
        geo.extend(shape[1:] if geo else shape)
    if len(geo) < 2: return None
    s = trip.get("summary") or {}
    return {"ok": True, "profile": "car", "engine": "valhalla", "distanceM": round(float(s.get("length") or 0) * 1000), "durationS": round(float(s.get("time") or 0)),
            "geometry": [[round(lon, 6), round(lat, 6)] for lat, lon in geo], "steps": steps, "_geo": geo}


# ------------------------------------------------------------------------------------------------------------------ planner
class Planner:
    def __init__(self, store=None, base=None, http=None, min_gap_s=MIN_GAP_S, log=None, max_vertices=MAX_FENCE_VERTICES, max_outline_m=MAX_FENCE_M):
        self.store = store; self.base = (base or VALHALLA_BASE).rstrip("/")
        self.http = http or self._http; self.min_gap_s = min_gap_s; self.log = log or (lambda *_: None)
        self.max_vertices = int(max_vertices); self.max_outline_m = float(max_outline_m)
        self._last_req = 0.0; self.requests = 0

    def _http(self, body, timeout):
        req = urllib.request.Request(self.base + "/route", data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def routes(self, origin, dest, pref="fastest", fences=(), heading=None, alternates=2, timeout=15):
        """one request -> every route in the answer as a payload (the engine's own first)"""
        wait = self.min_gap_s - (time.time() - self._last_req)
        if wait > 0: time.sleep(wait)
        o = {"lat": round(origin[0], 6), "lon": round(origin[1], 6)}
        if heading is not None: o.update({"heading": int(round(heading)) % 360, "heading_tolerance": 60})   # moving: leave along the road, in the direction of travel
        body = {"locations": [o, {"lat": round(dest[0], 6), "lon": round(dest[1], 6)}], "costing": "auto", "units": "kilometers", "alternates": int(alternates),
                "directions_options": {"language": "en-US"}}
        if pref == "shortest": body["costing_options"] = {"auto": {"shortest": True}}
        if fences: body["exclude_polygons"] = list(fences)
        self._last_req = time.time(); self.requests += 1
        try: status, raw = self.http(body, timeout)
        except Exception as e:                                       # noqa: BLE001
            raise RouteUnavailable("routing server unreachable (%s)" % str(e)[:60])
        finally: self._last_req = time.time()
        try: d = json.loads(raw or b"{}")
        except ValueError: d = {}
        if status != 200 or "trip" not in d:
            msg = str(d.get("error") or "HTTP %s" % status)[:120]
            if status in (429, 500, 502, 503, 504) or (status != 400 and "trip" not in d and not d.get("error_code")): raise RouteUnavailable(msg)
            raise RouteError(msg)
        out = []
        for t in [d["trip"]] + [a.get("trip") for a in d.get("alternates") or [] if isinstance(a, dict)]:
            p = trip_to_payload(t) if t else None
            if p: out.append(p)
        if not out: raise RouteError("empty route")
        return out

    @staticmethod
    def _rank(pref):
        return (lambda p: (p["distanceM"], p["durationS"])) if pref == "shortest" else (lambda p: (p["durationS"], p["distanceM"]))

    def plan(self, origin, dest, pref="fastest", covert=False, heading=None, radius_m=35.0, max_factor=3.0, max_requests=10, deadline_s=40.0, fill_m=600.0):
        """origin, dest: (lat, lon). Returns the chosen payload with payload["plan"] saying how it was chosen."""
        pref = "shortest" if pref == "shortest" else "fastest"
        rank = self._rank(pref); t0 = time.time(); self.requests = 0
        first = self.routes(origin, dest, pref, heading=heading)
        base = min(first, key=rank)                                   # what a plain (not covert) plan follows
        plan = {"pref": pref, "covert": bool(covert), "engine": "valhalla", "candidates": len(first), "requests": 1,
                "base_duration_s": base["durationS"], "base_distance_m": base["distanceM"]}
        readers = None
        if self.store is not None:
            lats = [p[0] for c in first for p in c["_geo"]]; lons = [p[1] for c in first for p in c["_geo"]]
            pad = 0.05
            try: readers = self.store.readers((min(lats) - pad, min(lons) - pad, max(lats) + pad, max(lons) + pad) if covert else None)
            except Exception as e:                                   # noqa: BLE001
                self.log("reader map: %s" % e)
        if readers is None or not len(readers):
            plan.update({"readers_known": 0, "readers_on_route": None, "note": "no reader map on the deck" if covert else ""})
            return self._finish(base, plan)
        for c in first: c["_hits"] = readers.on_route(c["_geo"], radius_m)
        plan["readers_known"] = len(readers); plan["base_readers"] = len(base["_hits"])
        if not covert:
            plan["readers_on_route"] = len(base["_hits"])
            return self._finish(base, plan)

        # ---- covert: fence off the readers on the best route so far and ask again
        limit_s = base["durationS"] * max_factor + 600                # a route this much slower than the fastest is not offered
        cands = list(first)
        def score(p): return (len(p["_hits"]),) + rank(p)
        def allowed(): return [p for p in cands if p["durationS"] <= limit_s] or cands
        ends_m = max(radius_m + 25.0, 150.0 if heading is not None else 0.0)   # a reader right at the start (or just ahead while moving) or at the door cannot be routed round
        def at_end(c): return haversine_m(c["lat"], c["lon"], origin[0], origin[1]) <= ends_m or haversine_m(c["lat"], c["lon"], dest[0], dest[1]) <= radius_m + 25.0
        fenced, stuck = {}, {}
        note = ""

        def fit(cams): return fences(cams, radius_m, self.max_vertices, self.max_outline_m)

        def ask(cams):
            got = self.routes(origin, dest, pref, fences=fit(cams)[0], heading=heading)
            for p in got: p["_hits"] = readers.on_route(p["_geo"], radius_m)
            cands.extend(got)
            return got

        # `front` is the newest answer: its routes respect every fence so far, so the readers they still pass are new ones.
        # (Working from the best route overall would stop at once: the first route's readers are all fenced by then.)
        front = first
        while True:
            cur = min(front, key=score)
            new = [c for c in cur["_hits"] if c["id"] not in fenced and c["id"] not in stuck]
            for c in list(new):
                if at_end(c): stuck[c["id"]] = c; new.remove(c)
            if not new: break
            if self.requests >= max_requests or time.time() - t0 > deadline_s: note = "stopped looking after %d tries" % self.requests; break
            must = list(fenced.values())
            room = fit(must + new)[1] - len(must)                      # how many of the new ones the engine's limits still take
            if room < len(new): note = "more readers on the way than one request can fence off"; new = new[:max(0, room)]
            if not new: break
            # spare room goes to the readers nearest this route that it does not pass: the roads a detour would take next
            spare = [c for c in readers.on_route(cur["_geo"], fill_m) if c["off_m"] > radius_m and c["id"] not in fenced and c["id"] not in stuck and not at_end(c)]
            spare.sort(key=lambda c: c["off_m"])
            spare = spare[:max(0, fit(must + new + spare)[1] - len(must) - len(new))]
            try:
                try: front = ask(must + new + spare)
                except RouteError:
                    if not spare: raise
                    front = ask(must + new)                           # the extra fences shut every road: only the ones that matter
                fenced.update((c["id"], c) for c in new)
            except RouteUnavailable as e:
                note = "routing server stopped answering (%s)" % str(e)[:50]; break
            except RouteError:
                # all of them together leave no road: take them one at a time, keeping each that still leaves one
                moved = False
                for c in new:
                    if self.requests >= max_requests or time.time() - t0 > deadline_s: stuck[c["id"]] = c; continue
                    try:
                        front = ask(list(fenced.values()) + [c]); fenced[c["id"]] = c; moved = True
                    except RouteError: stuck[c["id"]] = c
                    except RouteUnavailable as e: note = "routing server stopped answering (%s)" % str(e)[:50]; stuck[c["id"]] = c
                if not moved: break
        best = min(allowed(), key=score)
        left = best["_hits"]
        plan.update({"requests": self.requests, "candidates": len(cands), "readers_on_route": len(left),
                     "readers_avoided": max(0, len(base["_hits"]) - len(left)), "extra_s": best["durationS"] - base["durationS"], "extra_m": best["distanceM"] - base["distanceM"],
                     "unavoidable": [{"lat": c["lat"], "lon": c["lon"], "label": c["label"], "along_m": c["along_m"]} for c in left][:20],
                     "note": note or getattr(self.store, "note", "") or ""})
        return self._finish(best, plan)

    @staticmethod
    def _finish(p, plan):
        out = {k: v for k, v in p.items() if not k.startswith("_")}
        hits = p.get("_hits")
        if hits is not None: plan["readers"] = [{"lat": c["lat"], "lon": c["lon"], "label": c["label"], "along_m": c["along_m"]} for c in hits][:40]
        out["plan"] = plan
        return out


def summary(plan, units="us"):
    """one spoken-style sentence about how the route was chosen ('' when there is nothing worth saying)"""
    if not plan: return ""
    def mins(s): return "%d minute%s" % (max(1, round(abs(s) / 60)), "" if round(abs(s) / 60) <= 1 else "s")
    if plan.get("covert"):
        n, av = plan.get("readers_on_route"), plan.get("readers_avoided") or 0
        if n is None: return "Covert mode has no reader map to work from, so this is the %s route." % plan.get("pref", "fastest")
        parts = []
        if av: parts.append("avoids %d plate reader%s" % (av, "" if av == 1 else "s"))
        if n: parts.append("%d reader%s on the route could not be avoided" % (n, "" if n == 1 else "s") if av or plan.get("base_readers") else "passes %d plate reader%s" % (n, "" if n == 1 else "s"))
        if not parts: parts.append("passes no mapped plate readers")
        extra = plan.get("extra_s") or 0
        tail = ", %s longer than the fastest way" % mins(extra) if extra >= 60 else ""
        return "Covert route: " + ", ".join(parts) + tail + "."
    n = plan.get("readers_on_route")
    return "This route passes %d plate reader%s." % (n, "" if n == 1 else "s") if n else ""


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="plan a route the way the deck does")
    ap.add_argument("origin"); ap.add_argument("dest")
    ap.add_argument("--covert", action="store_true"); ap.add_argument("--shortest", action="store_true")
    ap.add_argument("--cameras", default="~/roadwatch/alpr_cache.json"); ap.add_argument("--own-cache", default="~/.config/cyberdeck/alpr_route.json")
    ap.add_argument("--no-fetch", action="store_true"); ap.add_argument("--radius", type=float, default=35.0); ap.add_argument("--heading", type=float)
    a = ap.parse_args()
    o = tuple(float(x) for x in a.origin.split(",")); d = tuple(float(x) for x in a.dest.split(","))
    st = ReaderStore(a.cameras, a.own_cache, fetch=not a.no_fetch)
    t = time.time()
    r = Planner(st, log=print).plan(o, d, "shortest" if a.shortest else "fastest", covert=a.covert, heading=a.heading, radius_m=a.radius)
    p = r["plan"]
    print("%.1f km, %d min, %d steps, %d points  (%.1f s, %d requests)" % (r["distanceM"] / 1000, round(r["durationS"] / 60), len(r["steps"]), len(r["geometry"]), time.time() - t, p["requests"]))
    print(json.dumps({k: v for k, v in p.items() if k not in ("readers", "unavoidable")}))
    print(summary(p) or "(nothing to say)")
    for s in r["steps"][:6]: print("  %-16s %-13s %6d m  %s" % (s["type"], s["modifier"] or "", s["distanceM"], s["instruction"]))
