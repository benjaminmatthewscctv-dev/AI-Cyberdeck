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
    description = "Shield: green when clear, amber while a site is held for review."
    default_seconds = 3

    def render(self, ctx):
        if not ctx.guardian:
            return None
        return Show([glyphs.icon("shield", (0, 200, 80) if not ctx.guardian.get("pending_holds") else (255, 160, 0))], seconds=self.default_seconds)


class SpeedLimit(Attachment):
    kind, title = "speed", "Speed limit"
    description = ("The limit of the road you are on, from the GPS and OpenStreetMap, with your speed underneath. "
                   "White = mapped limit, amber = estimated from the road type, red frame = over the limit.")
    settings_schema = {
        "drive_mode": {"type": "select", "default": "auto", "options": ["auto", "on", "off"], "label": "Take over the display",
                       "help": "auto: while moving faster than the threshold"},
        "threshold_mph": {"type": "number", "default": 5, "label": "Moving above (mph)"},
        "units": {"type": "select", "default": "mph", "options": ["mph", "km/h"], "label": "Units"},
        "over_margin": {"type": "number", "default": 5, "label": "Warn when over by"},
        "estimates": {"type": "bool", "default": True, "label": "Estimate unmapped limits from the road type"},
    }
    poll_interval = 1.0
    default_seconds = 4

    def __init__(self, iid, settings=None):
        super().__init__(iid, settings)
        self.limits = SpeedLimits()
        self.info: dict = {}
        self.moving_until = 0.0

    def _speed(self, ctx):
        g = ctx.gps
        if not g.get("fix") or g.get("lat") is None:
            return None
        return float(g.get("kmh") or 0) if self.s("units") == "km/h" else float(g.get("mph") or 0)

    async def poll(self, ctx):
        g = ctx.gps
        if not g.get("fix") or g.get("lat") is None:
            self.info = {"fix": False}
            return
        lat, lon = float(g["lat"]), float(g["lon"])
        mph = float(g.get("mph") or 0)
        if self.limits.needs_fetch(lat, lon):
            asyncio.get_running_loop().run_in_executor(None, self.limits.fetch, lat, lon, mph * 0.44704)
        moving = mph > max(1.0, float(self.s("threshold_mph") or 5))
        if moving:
            self.moving_until = time.time() + 30                     # stay up through a red light
        m = self.limits.match(lat, lon, float(g.get("course") or 0), moving)
        info = self.limits.limit_for(m, "km/h" if self.s("units") == "km/h" else "mph")
        if info.get("estimated") and not self.s("estimates"):
            info.update(limit=None, estimated=False, source="no limit mapped")
        info.update(fix=True, speed=self._speed(ctx), roads_cached=len(self.limits.ways), map_error=self.limits.error,
                    distance_m=round(m["dist"], 1) if m else None)
        self.info = info

    def takeover(self, ctx):
        mode = self.s("drive_mode")
        return mode == "on" or (mode == "auto" and time.time() < self.moving_until)

    def render(self, ctx):
        if not self.info.get("fix"):
            if self.s("drive_mode") == "on":
                return Show([glyphs.speed_sign(None, None, no_fix=True)], seconds=1)
            return None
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
        return Show(frames, fps=3, seconds=len(frames) / 3)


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
        return Show(frames, fps=3, seconds=len(frames) / 3)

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


BUILTIN = [Clock, Climate, GuardianStatus, SpeedLimit, Ticker, Feed, Picture]
DEFAULT_LAYOUT = [{"id": "clock", "kind": "clock"}, {"id": "climate", "kind": "climate"}, {"id": "guardian", "kind": "guardian"},
                  {"id": "speed", "kind": "speed"}]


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
