"""Speed limit for the road under a GPS position, from OpenStreetMap.

Roads around the position are fetched from the Overpass API in one go (a radius that grows with speed) and
matched locally on every GPS update, so the limit follows the car in real time without a request per fix.
The match is the nearest road segment, preferring segments that run the way the car is heading, with a
little hysteresis so a side street passing close by does not flicker in.

Where OpenStreetMap has no maxspeed on the road, a default for the road type is used and marked as an
estimate; the display shows estimates in amber. Defaults are configurable per road type (US values below).

Corrections come first of all: a limit you set for a road segment (an OpenStreetMap way) in the command center,
kept in ~/ledmatrix/limits.json, e.g. AL 71 posted at 55 where the estimate said 45.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time
import urllib.parse
import urllib.request

ROADS = ("motorway|trunk|primary|secondary|tertiary|unclassified|residential|living_street|service|"
         "motorway_link|trunk_link|primary_link|secondary_link|tertiary_link")
# public Overpass mirrors, tried in turn: one busy or slow server must not leave the car without limits
ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter")
UA = "deck-matrix/0.2 (personal cyberdeck speed display)"
# estimates when a road has no mapped limit (mph); every value can be overridden in the attachment's settings
US_DEFAULTS = {"motorway": 70, "motorway_link": 45, "trunk": 55, "trunk_link": 45, "primary": 45, "primary_link": 35,
               "secondary": 45, "secondary_link": 35, "tertiary": 35, "tertiary_link": 30, "unclassified": 35,
               "residential": 25, "living_street": 15, "service": 15}
MATCH_MAX_M = 40.0
_NUM = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(mph|km/h|kmh|kph|knots)?\s*$", re.I)


def parse_limit(value: str | None) -> tuple[float, str] | None:
    """'35 mph' -> (35, 'mph'); '50' -> (50, 'km/h'); 'none', 'signals', 'US:urban' -> None."""
    if not value:
        return None
    m = _NUM.match(value.split(";")[0])
    if not m:
        return None
    unit = (m.group(2) or "km/h").lower()
    return float(m.group(1)), ("mph" if unit == "mph" else "knots" if unit == "knots" else "km/h")


def convert(value: float, unit: str, to: str) -> float:
    kmh = value * (1.609344 if unit == "mph" else 1.852 if unit == "knots" else 1.0)
    return kmh / 1.609344 if to == "mph" else kmh


def _xy(lat0: float, lat: float, lon: float, lon0: float) -> tuple[float, float]:
    """Metres east/north of (lat0, lon0); plenty accurate over a few kilometres."""
    return (lon - lon0) * 111320.0 * math.cos(math.radians(lat0)), (lat - lat0) * 110540.0


def _seg(px, py, ax, ay, bx, by) -> tuple[float, float]:
    """Distance from P to segment AB, and the segment's compass bearing."""
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    cx, cy = ax + t * dx, ay + t * dy
    return math.hypot(px - cx, py - cy), (math.degrees(math.atan2(dx, dy)) + 360) % 360


def _angle(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


class SpeedLimits:
    def __init__(self, fetcher=None, defaults: dict | None = None):
        self.ways: list[dict] = []
        self.center: tuple[float, float] | None = None
        self.radius = 0.0
        self.fetched_at = 0.0
        self.fetching = False
        self.retry_at = 0.0                  # after a failed download: not before this
        self.error = ""
        self.current: dict | None = None
        self.defaults = dict(US_DEFAULTS, **(defaults or {}))
        self.fetcher = fetcher or self._overpass
        self.overrides: dict[str, dict] = {}
        self.overrides_path: Path | None = None

    # ------------------------------------------------------------ corrections
    def use_overrides(self, path) -> None:
        self.overrides_path = Path(path)
        try:
            self.overrides = json.loads(self.overrides_path.read_text()).get("ways", {})
        except (OSError, ValueError):
            self.overrides = {}

    def _save_overrides(self) -> None:
        if self.overrides_path:
            tmp = self.overrides_path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"ways": self.overrides}, indent=1))
            tmp.replace(self.overrides_path)

    def correct(self, way_ids, limit: float, units: str = "mph", road: str | None = None) -> int:
        n = 0
        for wid in way_ids:
            self.overrides[str(wid)] = {"limit": float(limit), "units": units, "road": road, "at": round(time.time())}
            n += 1
        self._save_overrides()
        return n

    def uncorrect(self, way_id) -> bool:
        gone = self.overrides.pop(str(way_id), None) is not None
        self._save_overrides()
        return gone

    def same_road(self, way: dict) -> list:
        """The cached segments of the same named/numbered road (a road is many OpenStreetMap ways)."""
        key = way["tags"].get("ref") or way["tags"].get("name")
        if not key:
            return [way["id"]]
        return [w["id"] for w in self.ways if (w["tags"].get("ref") or w["tags"].get("name")) == key]

    # ------------------------------------------------------------ data
    @staticmethod
    def _overpass(lat: float, lon: float, radius: float) -> list[dict]:
        q = f'[out:json][timeout:20];way(around:{int(radius)},{lat:.6f},{lon:.6f})[highway~"^({ROADS})$"];out tags geom;'
        last = None
        for url in ENDPOINTS:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read()).get("elements", [])
            except Exception as exc:          # try the next mirror
                last = exc
        raise RuntimeError(f"map data unavailable: {last}")

    def needs_fetch(self, lat: float, lon: float) -> bool:
        if self.fetching or time.time() < self.retry_at:
            return False
        if self.center is None:
            return True
        x, y = _xy(self.center[0], lat, lon, self.center[1])
        # the area is centred ahead of the car: fetch the next one before this one's far edge comes up
        return math.hypot(x, y) > self.radius * 0.55 or time.time() - self.fetched_at > 1800

    def fetch(self, lat: float, lon: float, speed_mps: float = 0.0, course: float | None = None) -> int:
        """Blocking: run it in a thread. Returns how many roads are cached. While moving, the area is centred up to
        1.5 km ahead along the heading, so it lasts longer and the road you are about to drive is already loaded;
        a modest radius keeps the download quick on a phone hotspot."""
        self.fetching = True
        radius = 1500.0 if speed_mps < 8 else 2500.0
        clat, clon = lat, lon
        if course is not None and speed_mps >= 8:
            ahead = min(1500.0, speed_mps * 50)
            br, d = math.radians(course), ahead / 6371000.0
            la = math.radians(lat)
            la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(br))
            lo2 = math.radians(lon) + math.atan2(math.sin(br) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
            clat, clon = math.degrees(la2), math.degrees(lo2)
            radius = max(radius, ahead + 1500.0)                     # covers the car now; the next area comes 1.6 km past the centre
        try:
            elements = self.fetcher(clat, clon, radius)
            ways = []
            for e in elements:
                geom = e.get("geometry") or []
                if e.get("type") != "way" or len(geom) < 2:
                    continue
                ways.append({"id": e.get("id"), "tags": e.get("tags") or {}, "pts": [(p["lat"], p["lon"]) for p in geom]})
            self.ways, self.center, self.radius, self.fetched_at, self.error = ways, (clat, clon), radius, time.time(), ""
            self.failures = 0
            return len(ways)
        except Exception as exc:
            self.error = str(exc)[:160]
            # try again soon while driving (30 s, then 1, 2, 4 minutes), never on every fix
            self.failures = getattr(self, "failures", 0) + 1
            self.retry_at = time.time() + min(300, 30 * 2 ** (self.failures - 1))
            return len(self.ways)
        finally:
            self.fetching = False

    # ------------------------------------------------------------ matching
    def match(self, lat: float, lon: float, course: float | None = None, moving: bool = False) -> dict | None:
        best = None
        for w in self.ways:
            oneway = w["tags"].get("oneway") in ("yes", "1", "true", "-1") or w["tags"].get("highway") in ("motorway", "motorway_link")
            pts = w["pts"]
            for (a_lat, a_lon), (b_lat, b_lon) in zip(pts, pts[1:]):
                ax, ay = _xy(lat, a_lat, a_lon, lon)
                bx, by = _xy(lat, b_lat, b_lon, lon)
                dist, bearing = _seg(0.0, 0.0, ax, ay, bx, by)
                if dist > MATCH_MAX_M * 2:
                    continue
                forward = True
                penalty = 0.0
                if moving and course is not None:
                    fwd = _angle(course, bearing)
                    back = _angle(course, (bearing + 180) % 360)
                    forward = fwd <= back
                    diff = fwd if (oneway or forward) else back
                    if w["tags"].get("oneway") == "-1":
                        diff, forward = back, False
                    penalty = diff * 0.4                     # 45 degrees off counts as 18 m further away
                score = dist + penalty
                if best is None or score < best["score"]:
                    best = {"way": w, "dist": dist, "score": score, "forward": forward}
        if best is None or best["dist"] > MATCH_MAX_M:
            self.current = None
            return None
        prev = self.current
        if prev and prev["way"]["id"] != best["way"]["id"]:
            # stay on the previous road unless the new one is clearly better (side streets brush past)
            pw = next((w for w in self.ways if w["id"] == prev["way"]["id"]), None)
            if pw is not None:
                again = self._dist_to(pw, lat, lon)
                if again <= MATCH_MAX_M and again < best["score"] + 8:
                    best = {"way": pw, "dist": again, "score": again, "forward": prev["forward"]}
        self.current = best
        return best

    @staticmethod
    def _dist_to(way: dict, lat: float, lon: float) -> float:
        d = float("inf")
        for (a_lat, a_lon), (b_lat, b_lon) in zip(way["pts"], way["pts"][1:]):
            ax, ay = _xy(lat, a_lat, a_lon, lon)
            bx, by = _xy(lat, b_lat, b_lon, lon)
            d = min(d, _seg(0.0, 0.0, ax, ay, bx, by)[0])
        return d

    def limit_for(self, m: dict | None, units: str = "mph") -> dict:
        """{'limit', 'units', 'estimated', 'road', 'highway', 'source'} for a match (or nothing nearby)."""
        if not m:
            return {"limit": None, "units": units, "estimated": False, "road": None, "highway": None, "source": "no road nearby"}
        tags = m["way"]["tags"]
        fix = self.overrides.get(str(m["way"]["id"]))
        if fix:
            return {"limit": round(convert(fix["limit"], fix.get("units", "mph"), units)), "units": units, "estimated": False,
                    "road": tags.get("name") or tags.get("ref") or fix.get("road"), "highway": tags.get("highway"),
                    "source": "your correction", "corrected": True, "way_id": m["way"]["id"]}
        side = "maxspeed:forward" if m["forward"] else "maxspeed:backward"
        parsed = parse_limit(tags.get(side)) or parse_limit(tags.get("maxspeed"))
        road = tags.get("name") or tags.get("ref") or tags.get("highway", "road").replace("_", " ")
        if parsed:
            value, unit = parsed
            return {"limit": round(convert(value, unit, units)), "units": units, "estimated": False, "road": road,
                    "highway": tags.get("highway"), "source": "OpenStreetMap", "way_id": m["way"]["id"]}
        guess = self.defaults.get(tags.get("highway", ""))
        if guess is None:
            return {"limit": None, "units": units, "estimated": False, "road": road, "highway": tags.get("highway"), "source": "no limit mapped",
                    "way_id": m["way"]["id"]}
        return {"limit": round(convert(guess, "mph", units)), "units": units, "estimated": True, "road": road,
                "highway": tags.get("highway"), "way_id": m["way"]["id"], "source": f"estimated from the road type ({tags.get('highway', 'road').replace('_', ' ')})"}
