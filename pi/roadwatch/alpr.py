"""License plate readers (ALPR, e.g. Flock Safety) mapped in OpenStreetMap, the same data DeFlock shows.

Cameras around the car are fetched from the Overpass API (nodes tagged surveillance:type=ALPR) for a 6 km circle
and kept in ~/roadwatch/alpr_cache.json, so the warnings keep working where the hotspot has no signal. On every GPS
update the cache is checked locally for a camera ahead of the car: within ALERT_M and within AHEAD_DEG of the
heading, or within NEAR_M in any direction (parked, turning).
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from pathlib import Path

ENDPOINTS = ("https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter", "https://maps.mail.ru/osm/tools/overpass/api/interpreter")
UA = "deck-roadwatch/0.1 (personal cyberdeck ALPR awareness)"
RADIUS_M = 6000.0
ALERT_M = 400.0
NEAR_M = 60.0
AHEAD_DEG = 40.0
CARDINAL = {"N": 0, "NNE": 22.5, "NE": 45, "ENE": 67.5, "E": 90, "ESE": 112.5, "SE": 135, "SSE": 157.5, "S": 180,
            "SSW": 202.5, "SW": 225, "WSW": 247.5, "W": 270, "WNW": 292.5, "NW": 315, "NNW": 337.5}


def distance_bearing(lat1: float, lon1: float, lat2: float, lon2: float) -> tuple[float, float]:
    """Metres and compass bearing from point 1 to point 2 (flat-earth, fine over a few km)."""
    x = (lon2 - lon1) * 111320.0 * math.cos(math.radians(lat1))
    y = (lat2 - lat1) * 110540.0
    return math.hypot(x, y), (math.degrees(math.atan2(x, y)) + 360) % 360


def angle(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def facing(tags: dict) -> float | None:
    """The direction a camera looks, from direction= / camera:direction= (degrees or N/NE/...), if mapped."""
    v = str(tags.get("camera:direction") or tags.get("direction") or "").split(";")[0].strip().upper()
    if not v:
        return None
    if v in CARDINAL:
        return float(CARDINAL[v])
    try:
        return float(v) % 360
    except ValueError:
        return None


class AlprMap:
    def __init__(self, cache_path: Path | None = None, fetcher=None):
        self.cameras: dict[str, dict] = {}            # "node/123" -> {"lat", "lon", "tags"}
        self.center: tuple[float, float] | None = None
        self.fetched_at = 0.0
        self.fetching = False
        self.retry_at = 0.0
        self.failures = 0
        self.error = ""
        self.cache_path = cache_path
        self.fetcher = fetcher or self._overpass
        if cache_path:
            try:
                d = json.loads(Path(cache_path).read_text())
                self.cameras = d.get("cameras", {})
            except (OSError, ValueError):
                pass

    def _overpass(self, lat: float, lon: float, radius: float) -> list[dict]:
        q = (f'[out:json][timeout:20];(node(around:{int(radius)},{lat:.6f},{lon:.6f})["surveillance:type"="ALPR"];'
             f'node(around:{int(radius)},{lat:.6f},{lon:.6f})["surveillance:type"="alpr"];);out body;')
        last = None
        for url in ENDPOINTS:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(), headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as r:
                    return json.loads(r.read()).get("elements", [])
            except Exception as exc:
                last = exc
        raise last or RuntimeError("no Overpass endpoint answered")

    def needs_fetch(self, lat: float, lon: float) -> bool:
        if self.fetching or time.time() < self.retry_at:
            return False
        if self.center is None:
            return True
        return distance_bearing(self.center[0], self.center[1], lat, lon)[0] > RADIUS_M * 0.5 or time.time() - self.fetched_at > 6 * 3600

    def fetch(self, lat: float, lon: float) -> int:
        """Blocking: run it in a thread. New cameras are merged into the cache (nothing is forgotten offline)."""
        self.fetching = True
        try:
            for e in self.fetcher(lat, lon, RADIUS_M):
                if e.get("type") == "node" and "lat" in e:
                    self.cameras[f"node/{e['id']}"] = {"lat": e["lat"], "lon": e["lon"], "tags": e.get("tags", {})}
            self.center, self.fetched_at, self.error, self.failures = (lat, lon), time.time(), "", 0
            self._save()
        except Exception as exc:
            self.error = str(exc)[:160]
            self.failures += 1
            self.retry_at = time.time() + min(600, 30 * 2 ** (self.failures - 1))
        finally:
            self.fetching = False
        return len(self.cameras)

    def _save(self) -> None:
        if self.cache_path:
            # merge with what is on disk first: a bulk preload written while this process ran (2026-10-20: 5346 cameras for the
            # region, written from the PC while the Overpass servers refused this Pi) must not be overwritten by the smaller
            # in-memory set
            try:
                on_disk = json.loads(Path(self.cache_path).read_text()).get("cameras", {})
                for k, v in on_disk.items(): self.cameras.setdefault(k, v)
            except (OSError, ValueError):
                pass
            tmp = Path(self.cache_path).with_suffix(".tmp")
            tmp.write_text(json.dumps({"cameras": self.cameras}))
            tmp.replace(self.cache_path)

    def ahead(self, lat: float, lon: float, course: float | None, moving: bool) -> list[dict]:
        """Cameras to warn about now, nearest first: ahead of the car within ALERT_M, or any within NEAR_M."""
        out = []
        for cid, c in self.cameras.items():
            if abs(c["lat"] - lat) > 0.01 or abs(c["lon"] - lon) > 0.012:     # cheap box test (~1 km) first
                continue
            d, brg = distance_bearing(lat, lon, c["lat"], c["lon"])
            if d <= NEAR_M or (moving and course is not None and d <= ALERT_M and angle(brg, course) <= AHEAD_DEG):
                tags = c.get("tags", {})
                out.append({"id": cid, "lat": c["lat"], "lon": c["lon"], "distance_m": round(d), "bearing": round(brg),
                            "facing": facing(tags), "operator": tags.get("operator") or tags.get("operator:wikidata"),
                            "manufacturer": tags.get("manufacturer") or tags.get("brand")})
        return sorted(out, key=lambda c: c["distance_m"])
