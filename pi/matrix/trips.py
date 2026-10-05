"""Drive logs: reading, splitting into drives, summaries, and exports (GPX, KML, GeoJSON, CSV) for the map view.

A log is one JSON line a second (attachments.TripLog): t, fix, sats, heard, lat, lon, alt (m), gps_mph, derived_mph,
course, limit, estimated, road, road_dist_m. Files live in ~/ledmatrix/trips/ and never leave the Pi unless exported.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape

GAP_S = 600                       # a new drive after 10 minutes without a GPS fix
COLS = ["t", "time", "fix", "sats", "heard", "lat", "lon", "alt_m", "alt_ft", "gps_mph", "derived_mph", "course", "limit",
        "estimated", "road", "road_dist_m"]


def read_rows(path: Path) -> list[dict]:
    """Every readable line; a power cut can leave a broken last line, which is skipped."""
    rows = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict) and isinstance(r.get("t"), (int, float)):
                rows.append(r)
    return rows


def split_drives(rows: list[dict], gap: float = GAP_S) -> list[list[dict]]:
    """Drives = runs of rows with a fix, broken where there was no fix for `gap` seconds. Rows without a fix inside a
    drive (a tunnel) stay, so lost-lock moments are still visible; long stretches of "no lock" between drives are dropped."""
    drives, cur, last_fix = [], [], None
    for r in rows:
        if r.get("fix"):
            if last_fix is not None and r["t"] - last_fix > gap and cur:
                drives.append(_trim(cur))
                cur = []
            last_fix = r["t"]
            cur.append(r)
        elif cur and last_fix is not None and r["t"] - last_fix <= gap:
            cur.append(r)
    if cur:
        drives.append(_trim(cur))
    return [d for d in drives if sum(1 for r in d if r.get("fix")) >= 10]


def _trim(rows: list[dict]) -> list[dict]:
    while rows and not rows[-1].get("fix"):
        rows = rows[:-1]
    return rows


def split_file(path: Path) -> list[Path]:
    """Rewrite one log as one file per drive (named by its start time). The original is removed only when every
    drive was written."""
    rows = read_rows(path)
    drives = split_drives(rows)
    if len(drives) == 1 and len(drives[0]) == len(rows):
        return [path]                                    # already one clean drive
    out = []
    for d in drives:
        name = path.parent / datetime.fromtimestamp(d[0]["t"]).strftime("trip-%Y%m%d-%H%M%S.jsonl")
        if name == path:
            name = name.with_name(name.stem + "-1.jsonl")
        with open(name, "w", encoding="utf-8") as f:
            for r in d:
                f.write(json.dumps(r) + "\n")
        out.append(name)
    if out and path not in out:
        path.unlink()
    return out


def metres(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


def fixes(rows):
    return [r for r in rows if r.get("fix") and r.get("lat") is not None and r.get("lon") is not None]


def summary(path: Path) -> dict:
    rows = read_rows(path)
    if not rows:
        return {"name": path.name, "rows": 0, "size": path.stat().st_size}
    fx = fixes(rows)
    dist = sum(metres(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(fx, fx[1:]) if b["t"] - a["t"] < 5)
    first_fix = fx[0]["t"] if fx else None
    lost = sum(1 for a, b in zip(rows, rows[1:]) if a.get("fix") and not b.get("fix"))
    diffs = [abs(r["gps_mph"] - r["derived_mph"]) for r in fx if r.get("derived_mph") is not None and r.get("gps_mph") is not None
             and r["gps_mph"] > 5]
    alts = [r["alt"] for r in fx if isinstance(r.get("alt"), (int, float))]
    over = [r for r in fx if r.get("limit") and (r.get("gps_mph") or 0) > r["limit"] + 5]
    return {"name": path.name, "rows": len(rows), "start": rows[0]["t"], "end": rows[-1]["t"],
            "minutes": round((rows[-1]["t"] - rows[0]["t"]) / 60, 1), "fix_pct": round(100 * len(fx) / len(rows)),
            "time_to_fix_s": round(first_fix - rows[0]["t"]) if first_fix else None, "lost_lock": lost,
            "miles": round(dist / 1609.344, 2), "max_mph": round(max((r.get("gps_mph") or 0 for r in fx), default=0), 1),
            "avg_mph": round(sum(r.get("gps_mph") or 0 for r in fx) / len(fx), 1) if fx else 0,
            "max_sats": max((r.get("sats") or 0 for r in rows), default=0),
            "speed_check_mph": round(sum(diffs) / len(diffs), 1) if diffs else None,
            "mapped_limit_pct": round(100 * sum(1 for r in fx if r.get("limit") and not r.get("estimated")) / len(fx)) if fx else 0,
            "over_limit_s": len(over),
            "alt_min_ft": round(min(alts) * 3.28084) if alts else None, "alt_max_ft": round(max(alts) * 3.28084) if alts else None,
            "roads": _top_roads(fx), "size": path.stat().st_size}


def _top_roads(fx, n=4):
    count = {}
    for r in fx:
        if r.get("road"):
            count[r["road"]] = count.get(r["road"], 0) + 1
    return [k for k, _ in sorted(count.items(), key=lambda kv: -kv[1])[:n]]


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- exports
def to_gpx(rows: list[dict], name: str) -> str:
    pts = []
    for r in fixes(rows):
        ele = f"<ele>{r['alt']:.1f}</ele>" if isinstance(r.get("alt"), (int, float)) else ""
        spd = (r.get("gps_mph") or 0) * 0.44704
        ext = (f"<extensions><speed>{spd:.2f}</speed><course>{r.get('course') or 0:.1f}</course>"
               f"<sat>{r.get('sats') or 0}</sat>" + (f"<limit_mph>{r['limit']}</limit_mph>" if r.get("limit") else "") + "</extensions>")
        pts.append(f'<trkpt lat="{r["lat"]:.7f}" lon="{r["lon"]:.7f}">{ele}<time>{_iso(r["t"])}</time><sat>{r.get("sats") or 0}</sat>{ext}</trkpt>')
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="Deck Matrix" xmlns="http://www.topografix.com/GPX/1/1">'
            f"<metadata><name>{escape(name)}</name></metadata><trk><name>{escape(name)}</name><trkseg>\n" + "\n".join(pts) +
            "\n</trkseg></trk></gpx>\n")


def to_kml(rows: list[dict], name: str) -> str:
    fx = fixes(rows)
    coords = " ".join(f"{r['lon']:.7f},{r['lat']:.7f},{(r.get('alt') or 0):.1f}" for r in fx)
    marks = ""
    if fx:
        for label, r in (("Start", fx[0]), ("End", fx[-1])):
            marks += (f"<Placemark><name>{label}</name><description>{escape(datetime.fromtimestamp(r['t']).strftime('%Y-%m-%d %H:%M:%S'))}"
                      f"</description><Point><coordinates>{r['lon']:.7f},{r['lat']:.7f},0</coordinates></Point></Placemark>")
        top = max(fx, key=lambda r: r.get("gps_mph") or 0)
        marks += (f"<Placemark><name>Top speed {round(top.get('gps_mph') or 0)} mph</name><Point><coordinates>{top['lon']:.7f},"
                  f"{top['lat']:.7f},0</coordinates></Point></Placemark>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(name)}</name><Style id=\"route\"><LineStyle><color>ff0080ff</color><width>4</width></LineStyle></Style>"
            f"<Placemark><name>{escape(name)}</name><styleUrl>#route</styleUrl><LineString><tessellate>1</tessellate>"
            f"<altitudeMode>clampToGround</altitudeMode><coordinates>{coords}</coordinates></LineString></Placemark>{marks}"
            "</Document></kml>\n")


def to_geojson(rows: list[dict], name: str) -> dict:
    fx = fixes(rows)
    return {"type": "FeatureCollection", "name": name, "features": [{
        "type": "Feature",
        "geometry": {"type": "LineString", "coordinates": [[r["lon"], r["lat"]] + ([r["alt"]] if isinstance(r.get("alt"), (int, float)) else [])
                                                          for r in fx]},
        "properties": {"name": name, "times": [r["t"] for r in fx], "mph": [r.get("gps_mph") for r in fx],
                       "limit": [r.get("limit") for r in fx], "estimated": [bool(r.get("estimated")) for r in fx],
                       "alt_m": [r.get("alt") for r in fx], "sats": [r.get("sats") for r in fx], "road": [r.get("road") for r in fx]}}]}


def to_csv(rows: list[dict]) -> str:
    lines = [",".join(COLS)]
    for r in rows:
        alt = r.get("alt")
        vals = {**r, "time": datetime.fromtimestamp(r["t"]).strftime("%Y-%m-%d %H:%M:%S"), "alt_m": alt,
                "alt_ft": round(alt * 3.28084, 1) if isinstance(alt, (int, float)) else None}
        lines.append(",".join("" if vals.get(c) is None else str(vals.get(c)).replace(",", " ") for c in COLS))
    return "\n".join(lines) + "\n"


def map_points(rows: list[dict], every: int = 1) -> dict:
    """Compact data for the map page: one point per second (or every n-th on long drives)."""
    pts = []
    for i, r in enumerate(rows):
        if i % every:
            continue
        pts.append([r["t"], r.get("lat"), r.get("lon"), r.get("alt"), r.get("gps_mph"), r.get("limit"), bool(r.get("estimated")),
                    r.get("sats"), r.get("road"), 1 if r.get("fix") else 0])
    return {"cols": ["t", "lat", "lon", "alt_m", "mph", "limit", "estimated", "sats", "road", "fix"], "points": pts}
