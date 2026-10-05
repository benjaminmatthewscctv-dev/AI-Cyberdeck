"""Attachments: everything the display can show is a plug-in with settings, managed from the command center.

An attachment returns what to show when its turn comes in the rotation:

    class MyThing(Attachment):
        kind = "my_thing"                          # unique id
        title = "My thing"
        description = "One line for the command center"
        settings_schema = {"color": {"type": "color", "default": "#00ff88", "label": "Colour"}}

        async def poll(self, ctx):                 # optional, every poll_interval seconds: fetch data
            ...
        def render(self, ctx):                     # -> Show(frames, fps, seconds) or None to skip its turn
            img = glyphs.blank(); glyphs.tiny(img, "HI", 5, 5, glyphs.hex_color(self.s("color")))
            return Show([img], seconds=4)

Setting types: text, number, bool, color, select (with "options"). A custom attachment is a .py file in
~/ledmatrix/custom/ containing Attachment subclasses; the command center reloads them on request. Only the
deck's owner can put files there (over SSH), which is why uploading code through the web page is not offered.
An attachment can also take over the display (takeover() -> True), as the speed limit does while driving.
"""
from __future__ import annotations

import asyncio
from collections import deque
import importlib.util
import json
import logging
import math
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PIL import Image

import glyphs
from speedlimit import SpeedLimits

log = logging.getLogger("matrixd.attachments")


@dataclass
class Show:
    frames: list
    fps: float = 1.0
    seconds: float = 5.0


@dataclass
class Ctx:
    """What attachments can read. The core fills it in."""
    sensors: dict = field(default_factory=dict)      # UNO Q: temperature (C), humidity
    gps: dict = field(default_factory=dict)          # fix, lat, lon, mph, kmh, course, sats, simulated
    guardian: dict = field(default_factory=dict)     # pending_holds, totals
    images_dir: Path = Path(".")
    cfg: dict = field(default_factory=dict)


class Attachment:
    kind = "base"
    title = "Attachment"
    description = ""
    settings_schema: dict = {}
    poll_interval = 0.0
    default_seconds = 5.0
    multiple = False                                   # may the command center add more than one?

    def __init__(self, iid: str, settings: dict | None = None):
        self.id = iid
        self.settings = {k: v.get("default") for k, v in self.settings_schema.items()}
        self.settings.update({k: v for k, v in (settings or {}).items() if k in self.settings_schema})
        self.last_error = ""

    def s(self, key):
        return self.settings.get(key, self.settings_schema.get(key, {}).get("default"))

    async def poll(self, ctx: Ctx) -> None:
        return None

    def render(self, ctx: Ctx) -> Show | None:
        return None

    def takeover(self, ctx: Ctx) -> bool:
        return False

    def status(self, ctx: Ctx) -> dict:
        return {}


# ---------------------------------------------------------------- built-ins
class Clock(Attachment):
    kind, title = "clock", "Clock"
    description = "Hours over minutes."
    settings_schema = {"h24": {"type": "bool", "default": False, "label": "24-hour"},
                       "color": {"type": "color", "default": "#008cff", "label": "Colour"}}
    default_seconds = 6

    def render(self, ctx):
        now = datetime.now()
        hh = now.strftime("%H") if self.s("h24") else (now.strftime("%I").lstrip("0") or "12")
        c = glyphs.hex_color(self.s("color"))
        return Show([glyphs.small_text([(hh, c), (now.strftime("%M"), c)])], seconds=self.default_seconds)


class Climate(Attachment):
    kind, title = "climate", "Temperature and humidity"
    description = "From the Modulino Thermo on the UNO Q."
    settings_schema = {"fahrenheit": {"type": "bool", "default": True, "label": "Fahrenheit"}}
    default_seconds = 4

    def render(self, ctx):
        t = ctx.sensors.get("temperature")
        if t is None:
            return None
        f = self.s("fahrenheit")
        v = t * 9 / 5 + 32 if f else t
        return Show([glyphs.small_text([(f"{round(v)}{'F' if f else 'C'}", (255, 120, 0)),
                                        (f"{round(ctx.sensors.get('humidity') or 0)}%", (0, 200, 255))])], seconds=self.default_seconds)


class GuardianStatus(Attachment):
    kind, title = "guardian", "Guardian status"
    description = ("Security status: green shield = all clear, yellow = something waiting (a held site, an unanswered question, "
                   "Guardian unreachable), red = an active scam alert. Then a scrolling readout of the week.")
    default_seconds = 10
    COLORS = {"green": (0, 200, 80), "yellow": (255, 190, 0), "red": (255, 30, 30)}

    @staticmethod
    def state(g: dict) -> tuple[str, str]:
        """(colour, headline) from the Guardian numbers the core polls."""
        if not g or not g.get("reachable", True):
            return "yellow", "GUARDIAN OFFLINE"
        if g.get("alerts"):
            return "red", "ALERT: SCAM CALL - CHECK YOUR CIRCLE" if g["alerts"] == 1 else f"ALERT: {g['alerts']} SCAM ALERTS - CHECK YOUR CIRCLE"
        holds, asks = g.get("pending_holds") or 0, g.get("open_requests") or 0
        if holds or asks:
            parts = ([f"{holds} SITE{'S' if holds != 1 else ''} HELD FOR REVIEW"] if holds else []) + \
                    ([f"{asks} QUESTION{'S' if asks != 1 else ''} WAITING"] if asks else [])
            return "yellow", " - ".join(parts)
        return "green", "ALL CLEAR"

    @staticmethod
    def _n(v) -> str:
        v = int(v or 0)
        return f"{v / 1000:.1f}K" if v >= 1000 else str(v)

    def readout(self, g: dict) -> tuple[str, tuple]:
        colour, head = self.state(g)
        t = (g or {}).get("totals") or {}
        # this week, kept short so the readout fits its turn in the rotation
        week = [f"{self._n(t.get('stopped'))} THREATS"]
        if t.get("scam_calls"):
            week.append(f"{self._n(t['scam_calls'])} SCAM CALLS")
        if t.get("ads_blocked"):
            week.append(f"{self._n(t['ads_blocked'])} ADS")
        if t.get("adult_blocked"):
            week.append(f"{self._n(t['adult_blocked'])} ADULT")
        text = head if colour == "yellow" and head == "GUARDIAN OFFLINE" else f"{head} - " + " - ".join(week)
        return text, self.COLORS[colour]

    def render(self, ctx):
        text, rgb = self.readout(ctx.guardian)
        shield = glyphs.icon("shield", rgb)
        frames = [shield] * 10 + glyphs.scroll(text, rgb)           # about 1.5 s of the coloured shield, then the readout
        return Show(frames, fps=glyphs.TEXT_FPS, seconds=len(frames) / glyphs.TEXT_FPS)

    def status(self, ctx):
        colour, head = self.state(ctx.guardian)
        return {"status": colour, "headline": head}


class GpsStatus(Attachment):
    kind, title = "gps", "GPS status"
    description = "Satellites heard / locked while parked (heard amber, locked green, red 0 with no lock)."
    default_seconds = 4

    def render(self, ctx):
        g = ctx.gps or {}
        if not g:
            return None
        heard = g.get("visible") if g.get("visible") is not None else g.get("sats")
        return Show([glyphs.gps_status(heard, g.get("sats"), bool(g.get("fix")))], seconds=self.default_seconds)

    def status(self, ctx):
        g = ctx.gps or {}
        return {"heard": g.get("visible"), "locked": g.get("sats") if g.get("fix") else 0, "fix": bool(g.get("fix"))}


class SpeedLimit(Attachment):
    kind, title = "speed", "Speed limit"
    description = ("The limit of the road you are on, from the GPS and OpenStreetMap, with your speed underneath. "
                   "White = mapped limit, amber = estimated from the road type, red frame = over the limit.")
    settings_schema = {
        "drive_mode": {"type": "select", "default": "auto", "options": ["auto", "on", "off"], "label": "Take over the display",
                       "help": "auto: only while moving faster than the threshold (and through GPS dropouts while driving); "
                               "parked, the display cycles the other readouts"},
        "threshold_mph": {"type": "number", "default": 5, "label": "Moving above (mph)"},
        "units": {"type": "select", "default": "mph", "options": ["mph", "km/h"], "label": "Units"},
        "over_margin": {"type": "number", "default": 5, "label": "Warn when over by"},
        "estimates": {"type": "bool", "default": True, "label": "Estimate unmapped limits from the road type"},
        "log_trips": {"type": "bool", "default": True, "label": "Log drives for GPS testing",
                      "help": "one line a second while the sign is up or the GPS has a lock; kept on the Pi for 30 days"},
    }
    poll_interval = 1.0
    default_seconds = 4

    def __init__(self, iid, settings=None):
        super().__init__(iid, settings)
        self.limits = SpeedLimits()
        self.info: dict = {}
        self.moving_until = 0.0
        self.trip: TripLog | None = None
        self.last_fix_at = 0.0
        self.search_since = time.time()
        self.track: deque = deque()            # (time, lat, lon) each time the position changed, last ~6 s
        self.seen_fix_t = None                 # the last fix stamp seen, and when (Pi clock) it was seen
        self.fix_seen_at = 0.0

    def _speed(self, ctx):
        g = ctx.gps
        if not g.get("fix") or g.get("lat") is None:
            return None
        return float(g.get("kmh") or 0) if self.s("units") == "km/h" else float(g.get("mph") or 0)

    async def poll(self, ctx):
        if self.limits.overrides_path is None:
            self.limits.use_overrides(ctx.images_dir.parent / "limits.json")
        g = ctx.gps
        # the worker can keep answering with an old position if the GPS module itself goes quiet
        # The UNO Q stamps fixes with its own clock, which can be seconds off from the Pi's after a reboot, so a new
        # stamp is noted on arrival here and staleness is judged on the Pi's clock: no new fix for 5 seconds.
        if g.get("fix_t") is not None and g.get("fix_t") != self.seen_fix_t:
            self.seen_fix_t, self.fix_seen_at = g.get("fix_t"), time.time()
        stale = g.get("fix_t") is not None and not g.get("simulated") and time.time() - self.fix_seen_at > 5
        if not g.get("fix") or g.get("lat") is None or stale:
            self.info = {"fix": False, "sats": g.get("visible") or g.get("sats") or 0}
            self.track.clear()
            self._log(ctx, {})
            return
        lat, lon = float(g["lat"]), float(g["lon"])
        mph = float(g.get("mph") or 0)
        if self.limits.needs_fetch(lat, lon):
            asyncio.get_running_loop().run_in_executor(None, self.limits.fetch, lat, lon, mph * 0.44704, float(g.get("course") or 0))
        moving = mph > max(1.0, float(self.s("threshold_mph") or 5))
        if moving:
            self.moving_until = time.time() + 30                     # stay up through a red light
        m = self.limits.match(lat, lon, float(g.get("course") or 0), moving)
        info = self.limits.limit_for(m, "km/h" if self.s("units") == "km/h" else "mph")
        if info.get("estimated") and not self.s("estimates"):
            info.update(limit=None, estimated=False, source="no limit mapped")
        # A cross-check of the GPS speed: distance along the positions over the last ~5 seconds. Positions arrive
        # irregularly (two in a second, then none for most of one) and the worker's fix time is its read time, so
        # any one-second comparison swings between 0 and twice the speed; a 5-second window evens that out.
        now = float(g.get("fix_t") or time.time())
        if not self.track or (lat, lon) != self.track[-1][1:]:
            self.track.append((now, lat, lon))
        while self.track and now - self.track[0][0] > 6:
            self.track.popleft()
        derived = None
        if len(self.track) >= 3 and self.track[-1][0] - self.track[0][0] >= 3:
            d = sum(_metres(a[1], a[2], b[1], b[2]) for a, b in zip(self.track, list(self.track)[1:]))
            derived = round(d / (self.track[-1][0] - self.track[0][0]) / 0.44704, 1)
        info.update(fix=True, speed=self._speed(ctx), roads_cached=len(self.limits.ways), map_error=self.limits.error,
                    distance_m=round(m["dist"], 1) if m else None, sats=g.get("sats"), derived_mph=derived)
        self.info = info
        self._log(ctx, info)

    def _log(self, ctx, info):
        if not self.s("log_trips") or ctx.gps.get("simulated"):
            return
        now = time.time()
        if ctx.gps.get("fix"):
            self.last_fix_at = now
        elif now - self.last_fix_at > 120 and self.last_fix_at:
            self.search_since, self.last_fix_at = now, 0.0
        # log while locked, through dropouts (2 minutes), and the first 10 minutes of a search (time to first lock);
        # not hours of "no lock" while the deck sits indoors with the sign on
        keep = ctx.gps.get("fix") or now - self.last_fix_at < 120 or (self.takeover(ctx) and now - self.search_since < 600)
        if not keep:
            if self.trip:
                self.trip.close()
                self.trip = None
            return
        if self.trip is None:
            self.trip = TripLog(ctx.images_dir.parent / "trips")
        g = ctx.gps
        self.trip.write({"t": round(time.time(), 1), "fix": int(g.get("fix") or 0), "sats": g.get("sats"), "heard": g.get("visible"),
                         "lat": g.get("lat"), "lon": g.get("lon"), "alt": g.get("alt"), "gps_mph": g.get("mph"), "course": g.get("course"),
                         "derived_mph": info.get("derived_mph"), "limit": info.get("limit"), "estimated": info.get("estimated"),
                         "road": info.get("road"), "road_dist_m": info.get("distance_m")})

    DROPOUT_S = 180            # GPS lost while driving (tunnel, overpass): keep the sign up this long after the last movement

    def takeover(self, ctx):
        mode = self.s("drive_mode")
        if mode == "on":
            return True
        if mode != "auto":
            return False
        now = time.time()
        if now < self.moving_until:
            return True
        return not self.info.get("fix") and now - self.moving_until < self.DROPOUT_S

    def render(self, ctx):
        if not self.takeover(ctx):
            return None                                   # parked: the GPS readout is the "gps" attachment's job
        if not self.info.get("fix"):
            return Show([glyphs.speed_sign(None, None, no_fix=True, sats=self.info.get("sats"))], seconds=1)
        blink = int(time.time() * 2) % 2 == 1
        return Show([glyphs.speed_sign(self.info.get("limit"), self.info.get("speed"), estimated=bool(self.info.get("estimated")),
                                       over_margin=float(self.s("over_margin") or 5), blink=blink)], seconds=self.default_seconds)

    def status(self, ctx):
        return dict(self.info, takeover=self.takeover(ctx))


class Ticker(Attachment):
    kind, title, multiple = "ticker", "Scrolling text", True
    description = "Your own message in the rotation."
    settings_schema = {"text": {"type": "text", "default": "Hello", "label": "Text"},
                       "color": {"type": "color", "default": "#00ff88", "label": "Colour"}}

    def render(self, ctx):
        text = str(self.s("text") or "").strip()
        if not text:
            return None
        frames = glyphs.scroll(text, glyphs.hex_color(self.s("color")))
        return Show(frames, fps=glyphs.TEXT_FPS, seconds=len(frames) / glyphs.TEXT_FPS)


class Feed(Attachment):
    kind, title, multiple = "feed", "Live value from a URL", True
    description = "Reads a number or word from any JSON URL (a weather API, a home sensor, a stock price) and scrolls it."
    settings_schema = {"url": {"type": "text", "default": "", "label": "JSON URL"},
                       "path": {"type": "text", "default": "", "label": "Field path, e.g. current.temp or items.0.price"},
                       "label": {"type": "text", "default": "", "label": "Label"},
                       "suffix": {"type": "text", "default": "", "label": "Unit"},
                       "color": {"type": "color", "default": "#ffd000", "label": "Colour"},
                       "every": {"type": "number", "default": 300, "label": "Refresh every (s)"}}
    poll_interval = 5.0

    def __init__(self, iid, settings=None):
        super().__init__(iid, settings)
        self.value, self.fetched = None, 0.0

    async def poll(self, ctx):
        url = str(self.s("url") or "")
        if not url.startswith(("http://", "https://")) or time.time() - self.fetched < max(15, float(self.s("every") or 300)):
            return
        self.fetched = time.time()

        def get():
            req = urllib.request.Request(url, headers={"User-Agent": "deck-matrix/0.2", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read(1_000_000))
        try:
            data = await asyncio.to_thread(get)
            for part in [p for p in str(self.s("path") or "").split(".") if p]:
                data = data[int(part)] if isinstance(data, list) else data[part]
            self.value = round(data, 2) if isinstance(data, float) else data
            self.last_error = ""
        except Exception as exc:
            self.last_error = str(exc)[:160]

    def render(self, ctx):
        if self.value is None or isinstance(self.value, (dict, list)):
            return None
        text = f"{self.s('label')} {self.value}{self.s('suffix')}".strip()
        frames = glyphs.scroll(text, glyphs.hex_color(self.s("color")))
        return Show(frames, fps=glyphs.TEXT_FPS, seconds=len(frames) / glyphs.TEXT_FPS)

    def status(self, ctx):
        return {"value": self.value, "error": self.last_error}


class Picture(Attachment):
    kind, title, multiple = "picture", "Picture or GIF", True
    description = "An image from the command center's library."
    settings_schema = {"image": {"type": "image", "default": "", "label": "Image"},
                       "seconds": {"type": "number", "default": 5, "label": "Seconds"}}

    def render(self, ctx):
        name = Path(str(self.s("image") or "")).name
        p = ctx.images_dir / name
        if not name or not p.exists():
            return None
        frames = load_image_frames(p)
        return Show(frames, fps=3 if len(frames) > 1 else 1, seconds=float(self.s("seconds") or 5))


def _metres(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6371000 * math.asin(math.sqrt(a))


class TripLog:
    """One JSON line a second, a file per drive (a new file after 10 minutes without a line). Files older than
    30 days are deleted. The location history never leaves the Pi unless downloaded from the command center."""
    KEEP_DAYS = 30

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - self.KEEP_DAYS * 86400
        for old in self.dir.glob("trip-*.jsonl"):
            if old.stat().st_mtime < cutoff:
                old.unlink(missing_ok=True)
        recent = sorted(self.dir.glob("trip-*.jsonl"))
        if recent and time.time() - recent[-1].stat().st_mtime < 600:
            self.path = recent[-1]                       # a short stop: carry on with the same drive
        else:
            self.path = self.dir / time.strftime("trip-%Y%m%d-%H%M%S.jsonl")
        self.f = open(self.path, "a", buffering=1, encoding="utf-8")

    def write(self, row: dict) -> None:
        self.f.write(json.dumps(row) + "\n")

    def close(self) -> None:
        try:
            self.f.close()
        except Exception:
            pass


def trip_summary(path: Path) -> dict:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    if not rows:
        return {"name": path.name, "rows": 0}
    fixes = [r for r in rows if r.get("fix")]
    dist = 0.0
    for a, b in zip(fixes, fixes[1:]):
        if b["t"] - a["t"] < 5 and None not in (a.get("lat"), b.get("lat")):
            dist += _metres(a["lat"], a["lon"], b["lat"], b["lon"])
    first_fix = next((r["t"] for r in rows if r.get("fix")), None)
    gaps = sum(1 for a, b in zip(rows, rows[1:]) if a.get("fix") and not b.get("fix"))
    diffs = [abs(r["gps_mph"] - r["derived_mph"]) for r in fixes if r.get("derived_mph") is not None and r.get("gps_mph") is not None
             and r["gps_mph"] > 5]
    return {"name": path.name, "rows": len(rows), "start": rows[0]["t"], "end": rows[-1]["t"], "minutes": round((rows[-1]["t"] - rows[0]["t"]) / 60, 1),
            "fix_pct": round(100 * len(fixes) / len(rows)), "time_to_fix_s": round(first_fix - rows[0]["t"]) if first_fix else None,
            "lost_lock": gaps, "miles": round(dist / 1609.344, 2), "max_mph": max((r.get("gps_mph") or 0 for r in fixes), default=0),
            "max_sats": max((r.get("sats") or 0 for r in rows), default=0),
            "speed_check_mph": round(sum(diffs) / len(diffs), 1) if diffs else None,
            "mapped_limit_pct": round(100 * sum(1 for r in fixes if r.get("limit") and not r.get("estimated")) / len(fixes)) if fixes else 0,
            "size": path.stat().st_size}


def load_image_frames(path: Path, limit: int = 120) -> list:
    src = Image.open(path)
    frames, i = [], 0
    while i < limit:
        frames.append(src.convert("RGB").resize((glyphs.W, glyphs.H), Image.Resampling.LANCZOS))
        i += 1
        try:
            src.seek(i)
        except EOFError:
            break
    return frames


BUILTIN = [Clock, Climate, GuardianStatus, GpsStatus, SpeedLimit, Ticker, Feed, Picture]
DEFAULT_LAYOUT = [{"id": "gps", "kind": "gps"}, {"id": "guardian", "kind": "guardian"}, {"id": "climate", "kind": "climate"},
                  {"id": "clock", "kind": "clock"}, {"id": "speed", "kind": "speed"}]
LAYOUT_VERSION = 2


# ---------------------------------------------------------------- manager
class Manager:
    def __init__(self, cfg: dict, save, custom_dir: Path):
        self.cfg, self.save, self.custom_dir = cfg, save, custom_dir
        self.kinds: dict[str, type] = {}
        self.custom_errors: dict[str, str] = {}
        self.items: list[dict] = []            # {"id", "kind", "enabled", "seconds", "obj"}
        self.load_kinds()
        self.build()

    def load_kinds(self) -> None:
        self.kinds = {k.kind: k for k in BUILTIN}
        self.custom_errors = {}
        self.custom_dir.mkdir(parents=True, exist_ok=True)
        for f in sorted(self.custom_dir.glob("*.py")):
            try:
                spec = importlib.util.spec_from_file_location(f"deck_attachment_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                found = [v for v in vars(mod).values() if isinstance(v, type) and issubclass(v, Attachment) and v is not Attachment
                         and v.kind not in ("base",) and v.__module__ == mod.__name__]
                if not found:
                    raise ValueError("no Attachment subclass with a kind")
                for k in found:
                    if k.kind in {b.kind for b in BUILTIN}:
                        raise ValueError(f"kind {k.kind!r} is a built-in name")
                    k.custom_file = f.name
                    self.kinds[k.kind] = k
            except Exception as exc:
                self.custom_errors[f.name] = f"{type(exc).__name__}: {exc}"[:300]
                log.warning("custom attachment %s: %s", f.name, exc)

    def build(self) -> None:
        layout = self.cfg.get("attachments") or DEFAULT_LAYOUT
        if self.cfg.get("attachments") and self.cfg.get("layout_version", 1) < LAYOUT_VERSION:
            # v2: the parked rotation starts with the GPS readout; the Guardian readout shows for 10 s
            if not any(r.get("kind") == "gps" for r in layout):
                layout = [{"id": "gps", "kind": "gps"}] + layout
            for r in layout:
                if r.get("kind") == "guardian" and float(r.get("seconds") or 0) < 10:
                    r["seconds"] = 10
            self.cfg["layout_version"] = LAYOUT_VERSION
        elif not self.cfg.get("attachments"):
            self.cfg["layout_version"] = LAYOUT_VERSION
        old = {i["id"]: i["obj"] for i in self.items}
        items = []
        for row in layout:
            k = self.kinds.get(row.get("kind"))
            if not k:
                continue
            obj = old.get(row["id"])
            if obj is None or type(obj) is not k:
                obj = k(row["id"], row.get("settings"))
            else:
                obj.settings.update({a: b for a, b in (row.get("settings") or {}).items() if a in k.settings_schema})
            items.append({"id": row["id"], "kind": k.kind, "enabled": row.get("enabled", True),
                          "seconds": float(row.get("seconds") or k.default_seconds), "obj": obj})
        self.items = items
        self.cfg["attachments"] = self.layout()

    def layout(self) -> list[dict]:
        return [{"id": i["id"], "kind": i["kind"], "enabled": i["enabled"], "seconds": i["seconds"], "settings": i["obj"].settings}
                for i in self.items]

    def persist(self) -> None:
        self.cfg["attachments"] = self.layout()
        self.save()

    def get(self, iid: str) -> dict | None:
        return next((i for i in self.items if i["id"] == iid), None)

    def add(self, kind: str, settings: dict | None = None, seconds: float | None = None) -> dict:
        k = self.kinds.get(kind)
        if not k:
            raise ValueError("unknown attachment kind")
        if not k.multiple and any(i["kind"] == kind for i in self.items):
            raise ValueError(f"only one {k.title} can be added")
        n = 1
        while self.get(f"{kind}-{n}") or (n == 1 and self.get(kind)):
            n += 1
        iid = kind if n == 1 and not self.get(kind) else f"{kind}-{n}"
        obj = k(iid, self._clean(k, settings or {}))
        self.items.append({"id": iid, "kind": kind, "enabled": True, "seconds": float(seconds or k.default_seconds), "obj": obj})
        self.persist()
        return self.items[-1]

    @staticmethod
    def _clean(k, settings: dict) -> dict:
        out = {}
        for key, spec in k.settings_schema.items():
            if key not in settings:
                continue
            v, t = settings[key], spec.get("type")
            if t == "number":
                v = float(v)
            elif t == "bool":
                v = bool(v)
            elif t == "select" and v not in spec.get("options", []):
                raise ValueError(f"{key} must be one of {spec.get('options')}")
            else:
                v = str(v)[:500]
            out[key] = v
        return out

    def update(self, iid: str, enabled=None, seconds=None, settings=None) -> dict:
        it = self.get(iid)
        if not it:
            raise KeyError(iid)
        if enabled is not None:
            it["enabled"] = bool(enabled)
        if seconds is not None:
            it["seconds"] = max(1.0, min(600.0, float(seconds)))
        if settings:
            it["obj"].settings.update(self._clean(type(it["obj"]), settings))
        self.persist()
        return it

    def remove(self, iid: str) -> None:
        self.items = [i for i in self.items if i["id"] != iid]
        self.persist()

    def reorder(self, ids: list[str]) -> None:
        pos = {iid: n for n, iid in enumerate(ids)}
        self.items.sort(key=lambda i: pos.get(i["id"], len(pos)))
        self.persist()

    def describe(self, ctx: Ctx) -> dict:
        return {
            "kinds": [{"kind": k.kind, "title": k.title, "description": k.description, "settings": k.settings_schema, "multiple": k.multiple,
                       "custom": getattr(k, "custom_file", None)} for k in self.kinds.values()],
            "items": [{"id": i["id"], "kind": i["kind"], "title": self.kinds[i["kind"]].title, "enabled": i["enabled"], "seconds": i["seconds"],
                       "settings": i["obj"].settings, "status": _safe(lambda: i["obj"].status(ctx)), "error": i["obj"].last_error}
                      for i in self.items],
            "custom_errors": self.custom_errors,
        }

    async def poll_loop(self, ctx: Ctx) -> None:
        due: dict[str, float] = {}
        while True:
            now = time.time()
            for it in list(self.items):
                obj = it["obj"]
                if not it["enabled"] or not obj.poll_interval or now < due.get(it["id"], 0):
                    continue
                due[it["id"]] = now + obj.poll_interval
                try:
                    await asyncio.wait_for(obj.poll(ctx), timeout=max(5, obj.poll_interval * 3))
                except Exception as exc:
                    obj.last_error = f"{type(exc).__name__}: {exc}"[:200]
            await asyncio.sleep(0.25)


def _safe(fn):
    try:
        return fn()
    except Exception as exc:
        return {"error": str(exc)[:120]}
