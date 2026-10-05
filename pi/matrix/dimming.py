"""Brightness: manual, or automatic day/night levels by sunrise and sunset (or by set times).

Sunrise and sunset are computed on the Pi for where the deck is: the GPS position while it has a lock, otherwise
the home location in the settings. No network needed. (The "Almanac for Computers" method, good to a minute or two.)

cfg["dimming"] = {"mode": "sun" | "schedule" | "manual", "day": 0.35, "night": 0.10,
                  "night_start": "20:00", "night_end": "07:00", "lat": 34.7304, "lon": -86.5861}
Manual mode uses cfg["brightness"].
"""
from __future__ import annotations

import math
from datetime import date, datetime, time as dtime, timedelta, timezone

DEFAULTS = {"mode": "sun", "day": 0.35, "night": 0.10, "night_start": "20:00", "night_end": "07:00",
            "lat": 34.7304, "lon": -86.5861}
MODES = ("sun", "schedule", "manual")
MIN, MAX = 0.03, 1.0


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **(cfg.get("dimming") or {})}


def _sun_utc(day: date, lat: float, lon: float, rising: bool, zenith: float = 90.833) -> datetime | None:
    n = day.timetuple().tm_yday
    lng_hour = lon / 15
    t = n + ((6 if rising else 18) - lng_hour) / 24
    m = 0.9856 * t - 3.289
    L = (m + 1.916 * math.sin(math.radians(m)) + 0.020 * math.sin(math.radians(2 * m)) + 282.634) % 360
    ra = math.degrees(math.atan(0.91764 * math.tan(math.radians(L)))) % 360
    ra = (ra + (math.floor(L / 90) * 90 - math.floor(ra / 90) * 90)) / 15
    sin_dec = 0.39782 * math.sin(math.radians(L))
    cos_dec = math.cos(math.asin(sin_dec))
    cos_h = (math.cos(math.radians(zenith)) - sin_dec * math.sin(math.radians(lat))) / (cos_dec * math.cos(math.radians(lat)))
    if cos_h > 1 or cos_h < -1:
        return None                                    # polar day or night
    h = (360 - math.degrees(math.acos(cos_h)) if rising else math.degrees(math.acos(cos_h))) / 15
    T = h + ra - 0.06571 * t - 6.622
    ut = (T - lng_hour) % 24
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(hours=ut)


def sun_times(day: date, lat: float, lon: float) -> tuple[datetime | None, datetime | None]:
    """Local sunrise and sunset for `day` (naive local datetimes)."""
    out = []
    for rising in (True, False):
        u = _sun_utc(day, lat, lon, rising)
        if u is not None:
            local = u.astimezone().replace(tzinfo=None)
            # the formula works in UTC days: keep the event on the asked-for local day
            if local.date() != day:
                local += timedelta(days=(day - local.date()).days)
            u = local
        out.append(u)
    return out[0], out[1]


def _hm(s: str) -> dtime:
    h, m = (int(x) for x in str(s).split(":")[:2])
    return dtime(h % 24, m % 60)


def effective(cfg: dict, gps: dict | None = None, now: datetime | None = None) -> tuple[float, dict]:
    """(brightness 0..1, info for the command center)."""
    s = settings(cfg)
    now = now or datetime.now()
    if s["mode"] == "manual":
        level = float(cfg.get("brightness", 0.35))
        return _clamp(level), {"mode": "manual", "period": "manual", "effective": _clamp(level)}
    if s["mode"] == "schedule":
        start, end = _hm(s["night_start"]), _hm(s["night_end"])
        t = now.time()
        night = (t >= start or t < end) if start > end else (start <= t < end)
        nxt = end if night else start
        info = {"night_start": s["night_start"], "night_end": s["night_end"]}
    else:
        lat, lon, where = float(s["lat"]), float(s["lon"]), "home"
        if gps and gps.get("fix") and gps.get("lat") is not None:
            lat, lon, where = float(gps["lat"]), float(gps["lon"]), "gps"
        rise, sset = sun_times(now.date(), lat, lon)
        if rise is None or sset is None:
            night, nxt = False, None
        else:
            night = now < rise or now >= sset
            nxt = (rise if now < rise else sset if now < sset else sun_times(now.date() + timedelta(days=1), lat, lon)[0])
            nxt = nxt.time() if nxt else None
        info = {"sunrise": rise.strftime("%H:%M") if rise else None, "sunset": sset.strftime("%H:%M") if sset else None,
                "location": where}
    level = _clamp(float(s["night"] if night else s["day"]))
    info.update(mode=s["mode"], period="night" if night else "day", effective=level,
                next_change=nxt.strftime("%H:%M") if nxt else None)
    return level, info


def _clamp(v: float) -> float:
    return max(MIN, min(MAX, v))


def update(cfg: dict, body: dict) -> dict:
    """Validate and store new dimming settings; returns them."""
    s = settings(cfg)
    if "mode" in body:
        if body["mode"] not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        s["mode"] = body["mode"]
    for k in ("day", "night"):
        if k in body:
            s[k] = _clamp(float(body[k]))
    for k in ("night_start", "night_end"):
        if k in body:
            _hm(body[k])                                   # raises on a bad time
            s[k] = str(body[k])[:5]
    for k, lo, hi in (("lat", -90, 90), ("lon", -180, 180)):
        if k in body:
            v = float(body[k])
            if not lo <= v <= hi:
                raise ValueError(f"{k} out of range")
            s[k] = v
    cfg["dimming"] = s
    return s
