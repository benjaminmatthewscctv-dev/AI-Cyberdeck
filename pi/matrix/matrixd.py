#!/usr/bin/env python3
"""matrixd - drives the Merkury Innovations 16x16 "MI Matrix Display" from the Pi 5 over Bluetooth LE, and serves
the command center at http://<pi>:8095/.

The display (characteristic 0xFFD1) is put in graffiti mode ("bc 00 01 01 55", "bc 00 0d 0d 55") and drawn one
pixel per command ("bc 01 01 00 <i> R G B <i+1> 55"). It negotiates the minimum 23-byte BLE MTU, so 100-byte picture
packets arrive split (garbled colours, then a crash); single-pixel commands fit. Only changed pixels are sent,
plus a few unchanged ones per frame so a lost command repairs itself. Protocol: offe/mi-led-display and
the-sluggiest-cat/mi-led-interface (MIT). While the Pi holds the display, the phone app cannot connect.

What it shows, highest priority first:
    alert       a Guardian trusted-circle alert (a risky call...): red warning + the message
    message     text, an icon, an image, pixels, or an attachment sent on demand
    takeover    an attachment that claims the screen (the speed limit while driving)
    rotation    the enabled attachments in order (clock, climate, Guardian, speed, tickers, feeds, pictures, custom)

Requests from other machines need the token in ~/ledmatrix/token.txt ("Authorization: Bearer <token>"); the
command center page asks for it once. The page itself and GET /status are open.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import math
import os
import re
import secrets
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from bleak import BleakClient, BleakScanner
from PIL import Image

import dimming
import glyphs
import trips
from attachments import Ctx, Manager, load_image_frames, trip_summary

log = logging.getLogger("matrixd")
HOME = Path(os.environ.get("MATRIX_HOME", Path.home() / "ledmatrix"))
CODE = Path(__file__).resolve().parent
CONFIG = HOME / "config.json"
IMAGES = HOME / "images"
CUSTOM = HOME / "custom"
TRIPS = HOME / "trips"
CHAR = "0000ffd1-0000-1000-8000-00805f9b34fb"
NAME = "MI Matrix Display"
PORT = int(os.environ.get("MATRIX_PORT", "8095"))
W = H = glyphs.W
PIXEL_GAP_S = 0.004          # offe/mi-led-display measured ~360 pixels a second as reliable
HEAL_PER_FRAME = 12
MAX_FPS = 3.0                 # pictures and GIFs; scrolling text runs at glyphs.TEXT_FPS
INIT = ["bcff010055", "bc00010155", "bc000d0d55"]    # power on, then graffiti mode
ICON_NAMES = sorted(glyphs.ICONS)
# the UNO Q over the USB cable (unoq-link.service keeps an adb forward here): tried first, it needs no network
USB_WORKER = "http://127.0.0.1:18090"
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def load_config() -> dict:
    # the UNO Q worker: its home Wi-Fi address first, then its Tailscale address for the road (hotspot)
    cfg = {"address": "", "brightness": 0.35, "worker": "http://192.168.1.184:8090", "guardian": "http://127.0.0.1:8081",
           "guardian_token": "", "workers": ["http://192.168.1.184:8090", "http://100.124.191.33:8090"]}
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except (OSError, ValueError):
        pass
    return cfg


def save_config(cfg: dict) -> None:
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2))
    tmp.chmod(0o600)
    tmp.replace(CONFIG)


def token() -> str:
    p = HOME / "token.txt"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(24))
        p.chmod(0o600)
    return p.read_text().strip()


# ---------------------------------------------------------------- display link
async def release_link(addr: str) -> bool:
    """Drop a Bluetooth link the system still holds to the display (left over when this service stopped without
    disconnecting). Returns True when there was one. The display does not advertise while it believes it is connected,
    which is what used to need a power-cycle after every restart."""
    import subprocess

    def run() -> bool:
        info = subprocess.run(["bluetoothctl", "info", addr], capture_output=True, text=True, timeout=10).stdout
        if "Connected: yes" not in info:
            return False
        subprocess.run(["bluetoothctl", "disconnect", addr], capture_output=True, text=True, timeout=10)
        return True
    try:
        held = await asyncio.to_thread(run)
    except Exception as exc:
        log.debug("bluetoothctl: %s", exc)
        return False
    if held:
        await asyncio.sleep(2)
    return held


class Display:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.client: BleakClient | None = None
        self.address = cfg.get("address", "")
        self.shown: list | None = None
        self.current = glyphs.blank()        # the last frame asked for, before brightness (the live preview)
        self.heal_at = 0
        self.error = ""
        self.frames = 0
        self.connected_since = 0.0
        self.level = lambda: float(cfg.get("brightness", 0.35))     # replaced by the dimming rule in main()

    async def find(self) -> str:
        if self.address:
            return self.address
        found = await BleakScanner.discover(timeout=10, return_adv=True)
        hits = sorted(((adv.rssi, a) for a, (d, adv) in found.items() if (adv.local_name or d.name) == NAME), reverse=True)
        if not hits:
            raise RuntimeError("display not advertising (close the MI Matrix app on the phone)")
        self.address = hits[0][1]           # the strongest one is the one on the deck
        self.cfg["address"] = self.address
        save_config(self.cfg)
        log.info("display found at %s (rssi %s)", self.address, hits[0][0])
        return self.address

    async def connected(self) -> BleakClient:
        if self.client and self.client.is_connected:
            return self.client
        addr = await self.find()
        dev = await BleakScanner.find_device_by_address(addr, timeout=15)
        if dev is None and await release_link(addr):
            # the Pi's Bluetooth still held the link from before a restart, so the display thought it was connected
            # and stopped advertising; with the link dropped it advertises again within a second or two
            log.info("dropped a stale Bluetooth link to %s", addr)
            dev = await BleakScanner.find_device_by_address(addr, timeout=15)
        if dev is None:
            raise RuntimeError(f"{addr} not advertising (unplug and replug the display if this lasts)")
        self.client = BleakClient(dev, timeout=20)
        await self.client.connect()
        for cmd in INIT:                               # the characteristic only takes write-without-response
            await self.client.write_gatt_char(CHAR, bytes.fromhex(cmd), response=False)
            await asyncio.sleep(0.2)
        self.shown = None                              # unknown: the first frame is drawn in full
        self.connected_since = time.time()
        log.info("connected to %s", addr)
        return self.client

    async def show(self, img: Image.Image) -> None:
        self.current = img
        want = glyphs.pixels_of(glyphs.scale(img, self.level()))
        c = await self.connected()
        if self.shown is None:
            todo = list(range(W * H))
        else:
            todo = [i for i in range(W * H) if want[i] != self.shown[i]]
            for _ in range(HEAL_PER_FRAME):            # a few unchanged pixels again: lost commands repair themselves
                self.heal_at = (self.heal_at + 1) % (W * H)
                if self.heal_at not in todo:
                    todo.append(self.heal_at)
        shown = list(self.shown or [None] * (W * H))
        for i in todo:
            await c.write_gatt_char(CHAR, glyphs.pixel_command(i, *want[i]), response=False)
            shown[i] = want[i]
            await asyncio.sleep(PIXEL_GAP_S)
        self.shown = shown
        self.frames += 1
        self.error = ""


# ---------------------------------------------------------------- state and data sources
class State:
    def __init__(self):
        self.message: dict | None = None      # {"kind", "frames", "fps", "until"}
        self.mode = "idle"                    # idle | off
        self.alert: dict | None = None
        self.sim: dict | None = None          # simulated GPS for testing indoors
        self.worker_ok = False
        self.worker_url = ""

    def set_message(self, frames: list, seconds: float, fps: float = 1.0, kind: str = "message"):
        self.message = {"kind": kind, "frames": frames, "fps": min(fps, glyphs.TEXT_FPS) if len(frames) > 1 else 1,
                        "until": time.time() + max(1.0, min(seconds, 3600))}
        if self.mode == "off":
            self.mode = "idle"


def _get(url, headers=None, timeout=5):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def move(lat, lon, course, metres):
    """Dead reckoning for the simulator: the point `metres` away along `course`."""
    d = metres / 6371000.0
    br, la, lo = math.radians(course), math.radians(lat), math.radians(lon)
    la2 = math.asin(math.sin(la) * math.cos(d) + math.cos(la) * math.sin(d) * math.cos(br))
    lo2 = lo + math.atan2(math.sin(br) * math.sin(d) * math.cos(la), math.cos(d) - math.sin(la) * math.sin(la2))
    return math.degrees(la2), math.degrees(lo2)


async def poll_worker(cfg: dict, st: State, ctx: Ctx):
    """UNO Q sensors and GPS once a second (the worker itself reads them five times a second). If the UNO Q stops
    answering (it dropped off the hotspot, rebooted), the fix is dropped after 3 seconds: a driver must never see
    the last speed frozen on the sign."""
    last = time.time()
    last_ok = time.time()
    while True:
        now = time.time()
        try:
            urls = list(dict.fromkeys([USB_WORKER] + [st.worker_url] * bool(st.worker_url) + list(cfg.get("workers") or []) + [cfg["worker"]]))
            s, err = None, None
            for url in urls:                                   # the one that answered last time goes first
                try:
                    s = await asyncio.to_thread(_get, url.rstrip("/") + "/sensors", None, 3)
                    st.worker_url = url
                    break
                except Exception as exc:
                    err = exc
            if s is None:
                raise err or RuntimeError("no worker address")
            st.worker_ok = bool(s.get("ok"))
            last_ok = now
            th = s.get("thermo") or {}
            if s.get("ok") and th.get("temperature") is not None:
                mv = s.get("move") or {}
                ctx.sensors = {"temperature": th["temperature"], "humidity": th.get("humidity"),
                               "g": mv.get("g"), "gyro": math.sqrt(sum((mv.get(k) or 0) ** 2 for k in ("gx", "gy", "gz"))) if mv else None}
            g = s.get("gps") or {}
            if not st.sim:
                ctx.gps = {"fix": int(g.get("fix") or 0), "lat": g.get("lat"), "lon": g.get("lon"), "mph": g.get("mph") or 0.0,
                           "kmh": g.get("kmh") or 0.0, "course": g.get("course") or 0.0, "sats": g.get("sats") or 0,
                           "visible": g.get("visible"), "fix_t": (g.get("last_fix") or {}).get("t"), "alt": g.get("alt"),
                           "simulated": False}
        except Exception as exc:
            st.worker_ok = False
            log.debug("worker: %s", exc)
            if not st.sim and now - last_ok > 3 and ctx.gps.get("fix"):
                ctx.gps = {"fix": 0, "lat": None, "lon": None, "mph": 0.0, "kmh": 0.0, "course": 0.0, "sats": 0,
                           "visible": None, "stale": True, "simulated": False}
                log.warning("UNO Q not answering: GPS dropped")
        sim = st.sim
        if sim:
            if sim.get("move") and sim.get("mph"):
                sim["lat"], sim["lon"] = move(sim["lat"], sim["lon"], sim.get("course", 0), sim["mph"] * 0.44704 * (now - last))
            ctx.gps = {"fix": 1, "lat": sim["lat"], "lon": sim["lon"], "mph": sim.get("mph", 0), "kmh": sim.get("mph", 0) * 1.609344,
                       "course": sim.get("course", 0), "sats": 0, "fix_t": now, "simulated": True}
        last = now
        await asyncio.sleep(1)


async def poll_guardian(cfg: dict, st: State, ctx: Ctx):
    while True:
        if cfg.get("guardian_token"):
            try:
                h = {"Authorization": f"Bearer {cfg['guardian_token']}"}
                d = await asyncio.to_thread(_get, cfg["guardian"].rstrip("/") + "/api/circle/dashboard", h)
                v = await asyncio.to_thread(_get, cfg["guardian"].rstrip("/") + "/api/circle", h)
                alerts = [r for r in v.get("requests", []) if r.get("alert") and r.get("status") == "open"]
                ctx.guardian = {"pending_holds": d.get("pending_holds", 0), "totals": d.get("totals", {}), "reachable": True,
                                "open_requests": (d.get("circle") or {}).get("open_requests", 0),
                                "alerts": sum(1 for r in alerts if time.time() - r.get("ts", 0) < 1800)}
                fresh = alerts[0] if alerts and time.time() - alerts[0].get("ts", 0) < 1800 else None
                if fresh and (not st.alert or st.alert.get("id") != fresh["id"]):
                    st.alert = {"id": fresh["id"], "text": f"SCAM ALERT: {fresh.get('from', '')} - {fresh.get('summary', '')}",
                                "until": time.time() + 120}
                elif not fresh:
                    st.alert = None
            except Exception as exc:
                log.debug("guardian: %s", exc)
                ctx.guardian = {**(ctx.guardian or {}), "reachable": False}
        await asyncio.sleep(20)


# ---------------------------------------------------------------- rendering
async def play(disp: Display, frames: list, fps: float, interrupted) -> bool:
    """Show frames at fps; False if something more important came in."""
    for f in frames:
        t0 = time.time()
        await disp.show(f)
        if interrupted():
            return False
        await asyncio.sleep(max(0.05, 1 / max(0.2, fps) - (time.time() - t0)))
    return True


def _try(fn):
    try:
        return fn()
    except Exception as exc:
        log.debug("attachment: %s", exc)
        return None


async def render_loop(st: State, disp: Display, mgr: Manager, ctx: Ctx):
    rot_i, rot_until, backoff = -1, 0.0, 2.0

    def alert_on():
        return bool(st.alert and time.time() < st.alert["until"])

    while True:
        try:
            now = time.time()
            if alert_on():
                await disp.show(glyphs.icon("warning"))
                await asyncio.sleep(1.5)
                await play(disp, glyphs.scroll(st.alert["text"], (255, 30, 0)), glyphs.TEXT_FPS, lambda: False)
                continue
            m = st.message
            if m and now < m["until"]:
                await play(disp, m["frames"], m["fps"], lambda: st.message is not m or alert_on())
                if len(m["frames"]) == 1:
                    await asyncio.sleep(0.5)
                continue
            st.message = None
            if st.mode == "off":
                await disp.show(glyphs.blank())
                await asyncio.sleep(1)
                continue
            items = [i for i in mgr.items if i["enabled"]]
            take = next((i for i in items if _try(lambda i=i: i["obj"].takeover(ctx))), None)
            if take:
                show = _try(lambda: take["obj"].render(ctx))
                if show:
                    await play(disp, show.frames, show.fps, lambda: alert_on() or bool(st.message))
                await asyncio.sleep(0.4)
                continue
            if not items:
                await disp.show(glyphs.blank())
                await asyncio.sleep(1)
                continue
            if now >= rot_until or rot_i >= len(items):
                rot_i = (rot_i + 1) % len(items)
                rot_until = now + items[rot_i]["seconds"]
            it = items[rot_i]
            show = _try(lambda: it["obj"].render(ctx))
            if not show or not show.frames:
                rot_until = 0                        # nothing to show from this one: next
                await asyncio.sleep(0.05)
                continue
            if len(show.frames) > 1:
                await play(disp, show.frames, show.fps, lambda: alert_on() or bool(st.message))
                if time.time() >= rot_until:
                    rot_until = 0
            else:
                await disp.show(show.frames[0])
                await asyncio.sleep(0.5)
            backoff = 2.0
        except Exception as exc:
            disp.error = f"{type(exc).__name__}: {(str(exc).splitlines() or [''])[0][:180]}".rstrip(": ")
            log.warning("display: %s", disp.error)
            try:
                if disp.client:
                    await disp.client.disconnect()
            except Exception:
                pass
            disp.client = None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


# ---------------------------------------------------------------- HTTP
def image_list() -> list[dict]:
    IMAGES.mkdir(parents=True, exist_ok=True)
    return [{"name": p.name, "size": p.stat().st_size} for p in sorted(IMAGES.iterdir()) if p.suffix.lower() in (".png", ".gif")]


def frames_from(src: Image.Image, limit: int = 120) -> list:
    frames, i = [], 0
    while i < limit:
        frames.append(src.convert("RGB").resize((W, H), Image.Resampling.LANCZOS))
        i += 1
        try:
            src.seek(i)
        except EOFError:
            break
    return frames


_trip_cache: dict[str, tuple[float, dict]] = {}


def trip_info(p: Path) -> dict:
    """Summaries are cached by file modification time: a long log is read once, not on every page refresh."""
    m = p.stat().st_mtime
    hit = _trip_cache.get(p.name)
    if hit and hit[0] == m:
        return hit[1]
    s = trips.summary(p)
    _trip_cache[p.name] = (m, s)
    return s


def make_handler(cfg, st: State, disp: Display, mgr: Manager, ctx: Ctx, tok: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(data)))
            self.send_header("cache-control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            if self.client_address[0] in ("127.0.0.1", "::1"):
                return True
            a = self.headers.get("authorization", "")
            return a.startswith("Bearer ") and secrets.compare_digest(a[7:].strip(), tok)

        def _body(self) -> tuple[bytes, dict]:
            n = int(self.headers.get("content-length") or 0)
            if n > 3_000_000:
                raise ValueError("too large")
            raw = self.rfile.read(n) if n else b""
            ctype = self.headers.get("content-type", "")
            if raw and not ctype.startswith("image/") and raw[:1] in (b"{", b"["):
                return raw, json.loads(raw)
            return raw, {}

        def _query(self) -> dict:
            return dict(urllib.parse.parse_qsl(self.path.partition("?")[2]))

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                return self._send(200, (CODE / "command.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/trip":                     # the map page; its data needs the token like everything else
                return self._send(200, (CODE / "trip.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/status":                   # open summary without location
                return self._send(200, {"connected": bool(disp.client and disp.client.is_connected), "frames_sent": disp.frames,
                                        "error": disp.error, "mode": st.mode, "gps_fix": bool(ctx.gps.get("fix"))})
            if not self._authed():
                return self._send(401, {"error": "token required"})
            if path == "/api/state":
                m = st.message
                return self._send(200, {
                    "display": {"address": disp.address, "connected": bool(disp.client and disp.client.is_connected),
                                "connected_since": disp.connected_since, "frames_sent": disp.frames, "error": disp.error,
                                "brightness": cfg.get("brightness")},
                    "dimming": {**dimming.settings(cfg), **dimming.effective(cfg, ctx.gps)[1]}, "worker_url": st.worker_url,
                    "showing": "alert" if st.alert else (m["kind"] if m else st.mode), "mode": st.mode,
                    "gps": ctx.gps, "sensors": ctx.sensors, "worker_ok": st.worker_ok, "guardian": ctx.guardian,
                    "attachments": mgr.describe(ctx), "images": image_list(), "icons": ICON_NAMES, "sim": st.sim,
                    "corrections": (mgr.get("speed")["obj"].limits.overrides if mgr.get("speed") else {})})
            if path == "/api/trips":
                TRIPS.mkdir(parents=True, exist_ok=True)
                return self._send(200, {"trips": [trip_info(p) for p in sorted(TRIPS.glob("trip-*.jsonl"), reverse=True)[:50]]})
            if path.startswith("/api/trips/"):
                stem, _, fmt = Path(path.rsplit("/", 1)[1]).name.rpartition(".")
                p = TRIPS / f"{stem}.jsonl"
                if not stem.startswith("trip-") or not p.exists():
                    return self._send(404, {"error": "no such drive"})
                if fmt == "summary":
                    return self._send(200, trip_info(p))
                rows = trips.read_rows(p)
                if fmt == "points":
                    return self._send(200, trips.map_points(rows, every=max(1, len(rows) // 20000 + 1)))
                exports = {"gpx": (lambda: trips.to_gpx(rows, stem), "application/gpx+xml"),
                           "kml": (lambda: trips.to_kml(rows, stem), "application/vnd.google-earth.kml+xml"),
                           "geojson": (lambda: json.dumps(trips.to_geojson(rows, stem)), "application/geo+json"),
                           "csv": (lambda: trips.to_csv(rows), "text/csv")}
                if fmt not in exports:
                    return self._send(404, {"error": "formats: gpx, kml, geojson, csv"})
                make, ctype = exports[fmt]
                data = make().encode()
                self.send_response(200)
                self.send_header("content-type", ctype)
                self.send_header("content-disposition", f'attachment; filename="{stem}.{fmt}"')
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            if path == "/api/frame":
                return self._send(200, {"pixels": [list(p) for p in glyphs.pixels_of(disp.current)]})
            if path.startswith("/api/images/"):
                p = IMAGES / Path(path.rsplit("/", 1)[1]).name
                if p.exists():
                    return self._send(200, p.read_bytes(), "image/gif" if p.suffix == ".gif" else "image/png")
            self._send(404, {"error": "not found"})

        def do_DELETE(self):
            if not self._authed():
                return self._send(401, {"error": "token required"})
            path = self.path.split("?")[0]
            if path.startswith("/api/attachments/"):
                mgr.remove(path.rsplit("/", 1)[1])
                return self._send(200, {"ok": True})
            if path.startswith("/api/images/"):
                (IMAGES / Path(path.rsplit("/", 1)[1]).name).unlink(missing_ok=True)
                return self._send(200, {"ok": True})
            if path.startswith("/api/trips/"):
                stem = Path(path.rsplit("/", 1)[1]).name.removesuffix(".jsonl")
                if stem.startswith("trip-"):
                    (TRIPS / f"{stem}.jsonl").unlink(missing_ok=True)
                    _trip_cache.pop(f"{stem}.jsonl", None)
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._authed():
                return self._send(401, {"error": "token required"})
            path = self.path.split("?")[0]
            q = self._query()
            try:
                raw, body = self._body()
                secs = float(body.get("seconds") or q.get("seconds") or 20)
                if path in ("/text", "/api/text"):
                    text = str(body.get("text", ""))[:500]
                    if not text:
                        return self._send(400, {"error": "text is empty"})
                    frames = glyphs.scroll(text, glyphs.hex_color(body.get("color")))
                    fps = min(glyphs.TEXT_FPS * 1.5, glyphs.TEXT_FPS * max(0.25, min(float(body.get("speed", 1)), 1.5)))
                    st.set_message(frames, max(float(body.get("seconds") or 0), len(frames) / fps), fps, "text")
                elif path in ("/icon", "/api/icon"):
                    if body.get("name") not in glyphs.ICONS:
                        return self._send(400, {"error": f"icons: {ICON_NAMES}"})
                    color = glyphs.hex_color(body.get("color"), None) if body.get("color") else None
                    st.set_message([glyphs.icon(body["name"], color)], secs, 1, "icon")
                elif path in ("/pixels", "/api/pixels"):
                    px = body.get("pixels") or []
                    if len(px) != W * H:
                        return self._send(400, {"error": "pixels must be 256 [r,g,b] values, row by row"})
                    img = glyphs.blank()
                    img.putdata([tuple(max(0, min(255, int(c))) for c in p[:3]) for p in px])
                    st.set_message([img], secs, 1, "pixels")
                elif path in ("/image", "/api/image"):
                    frames = frames_from(Image.open(io.BytesIO(raw)))
                    st.set_message(frames, secs, MAX_FPS if len(frames) > 1 else 1, "image")
                elif path in ("/mode", "/api/mode"):
                    if body.get("mode") not in ("idle", "off"):
                        return self._send(400, {"error": "mode is idle or off"})
                    st.mode, st.message = body["mode"], None
                elif path in ("/brightness", "/api/brightness"):
                    # the manual level; a manual change also switches dimming to manual so it sticks
                    cfg["brightness"] = max(dimming.MIN, min(1.0, float(body.get("value", 0.35))))
                    if body.get("manual", True):
                        dimming.update(cfg, {"mode": "manual"})
                    save_config(cfg)
                elif path == "/api/dimming":
                    dimming.update(cfg, body)
                    save_config(cfg)
                    return self._send(200, {"ok": True, "dimming": {**dimming.settings(cfg), **dimming.effective(cfg, ctx.gps)[1]}})
                elif path == "/api/clear":
                    st.message = None
                elif path == "/api/repaint":
                    disp.shown = None
                elif path == "/api/attachments":
                    it = mgr.add(str(body.get("kind")), body.get("settings") or {}, body.get("seconds"))
                    return self._send(200, {"ok": True, "id": it["id"]})
                elif path == "/api/attachments-order":
                    mgr.reorder([str(i) for i in body.get("ids") or []])
                elif path == "/api/attachments-reload":
                    mgr.load_kinds()
                    mgr.build()
                    return self._send(200, {"ok": True, "custom_errors": mgr.custom_errors})
                elif path.startswith("/api/attachments/") and path.endswith("/show"):
                    it = mgr.get(path.split("/")[3])
                    if not it:
                        return self._send(404, {"error": "no such attachment"})
                    show = it["obj"].render(ctx)
                    if not show:
                        return self._send(409, {"error": "it has nothing to show right now"})
                    st.set_message(show.frames, max(it["seconds"], len(show.frames) / max(show.fps, 0.2)), show.fps, it["kind"])
                elif path.startswith("/api/attachments/"):
                    mgr.update(path.rsplit("/", 1)[1], body.get("enabled"), body.get("seconds"), body.get("settings"))
                elif path == "/api/images":
                    stem = _SAFE_NAME.sub("_", Path(q.get("name") or "image").stem)[:50] or "image"
                    src = Image.open(io.BytesIO(raw))
                    IMAGES.mkdir(parents=True, exist_ok=True)
                    if getattr(src, "is_animated", False):
                        frames = frames_from(src)
                        name = stem + ".gif"
                        frames[0].save(IMAGES / name, save_all=True, append_images=frames[1:], duration=333, loop=0)
                    else:
                        name = stem + ".png"
                        src.convert("RGB").resize((W, H), Image.Resampling.LANCZOS).save(IMAGES / name)
                    return self._send(200, {"ok": True, "name": name})
                elif path.startswith("/api/images/") and path.endswith("/show"):
                    p = IMAGES / Path(path.split("/")[3]).name
                    if not p.exists():
                        return self._send(404, {"error": "no such image"})
                    frames = load_image_frames(p)
                    st.set_message(frames, secs, MAX_FPS if len(frames) > 1 else 1, "image")
                elif path == "/api/speed/correct":
                    # the posted limit is different from what the sign shows: fix the road segment you are on (or
                    # the whole named road as far as it is loaded around you)
                    sp = mgr.get("speed")
                    if not sp or not sp["obj"].limits.current:
                        return self._send(409, {"error": "not on a road right now"})
                    limit = float(body.get("limit") or 0)
                    if not 5 <= limit <= 130:
                        return self._send(400, {"error": "limit must be between 5 and 130"})
                    lim, cur = sp["obj"].limits, sp["obj"].limits.current
                    ids = lim.same_road(cur["way"]) if body.get("scope") == "road" else [cur["way"]["id"]]
                    road = cur["way"]["tags"].get("ref") or cur["way"]["tags"].get("name")
                    n = lim.correct(ids, limit, sp["obj"].s("units") if sp["obj"].s("units") == "mph" else "km/h", road)
                    return self._send(200, {"ok": True, "segments": n, "road": road})
                elif path.startswith("/api/speed/uncorrect/"):
                    sp = mgr.get("speed")
                    if sp:
                        sp["obj"].limits.uncorrect(path.rsplit("/", 1)[1])
                elif path == "/api/gps/simulate":
                    if body.get("off"):
                        st.sim = None
                    else:
                        st.sim = {"lat": float(body["lat"]), "lon": float(body["lon"]), "mph": float(body.get("mph", 0)),
                                  "course": float(body.get("course", 0)) % 360, "move": bool(body.get("move", True))}
                else:
                    return self._send(404, {"error": "not found"})
            except KeyError as exc:
                return self._send(404, {"error": f"not found: {exc}"})
            except Exception as exc:
                return self._send(400, {"error": f"{type(exc).__name__}: {exc}"[:200]})
            self._send(200, {"ok": True})
    return Handler


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    HOME.mkdir(parents=True, exist_ok=True)
    cfg, st = load_config(), State()
    ctx = Ctx(images_dir=IMAGES, cfg=cfg)
    mgr = Manager(cfg, lambda: save_config(cfg), CUSTOM)
    save_config(cfg)
    disp, tok = Display(cfg), token()
    disp.level = lambda: dimming.effective(cfg, ctx.gps)[0]
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(cfg, st, disp, mgr, ctx, tok))
    Thread(target=srv.serve_forever, daemon=True).start()
    log.info("matrixd on :%d, command center at http://<this pi>:%d/", PORT, PORT)
    st.set_message(glyphs.scroll("DECK ONLINE", (0, 200, 255)), 14, glyphs.TEXT_FPS, "text")
    loop.create_task(poll_worker(cfg, st, ctx))
    loop.create_task(poll_guardian(cfg, st, ctx))
    loop.create_task(mgr.poll_loop(ctx))
    loop.run_until_complete(render_loop(st, disp, mgr, ctx))


if __name__ == "__main__":
    main()
