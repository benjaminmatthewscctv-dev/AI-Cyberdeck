#!/usr/bin/env python3
"""matrixd - drives the Merkury Innovations 16x16 "MI Matrix Display" from the Pi 5 over Bluetooth LE.

The display takes frames over one GATT characteristic (0xFFD1): "bc 0f f1 08 08 55" switches it to picture mode,
then a frame is 8 packets "bc 0f <block 1..8> <32 pixels x R,G,B> 55". Protocol from offe/mi-led-display and
the-sluggiest-cat/mi-led-interface (MIT). A display connected to the phone app does not advertise: close the app.

What it shows, in priority order:
    alert     a Guardian scam alert (a trusted-circle alert or a held site): red warning + scrolling message
    message   text, an icon, an image or raw pixels sent over HTTP, for a set time
    idle      a rotation of: the time, temperature/humidity from the UNO Q worker, and Guardian's week in numbers

HTTP on MATRIX_PORT (default 8095). Writes need the token in ~/ledmatrix/token.txt ("Authorization: Bearer <t>")
except from this machine:
    GET  /status
    POST /text    {"text", "color": "#rrggbb", "seconds": 20, "speed": 1}
    POST /icon    {"name": shield|warning|check|heart|wifi|thermo|bell|smile|x, "color", "seconds"}
    POST /pixels  {"pixels": [[r,g,b] x 256 row by row], "seconds"}
    POST /image   raw PNG/GIF/JPEG body (?seconds=)
    POST /mode    {"mode": "idle"|"off"}    off = dark until the next message
    POST /brightness {"value": 0.05..1}
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import secrets
import time
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from bleak import BleakClient, BleakScanner
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("matrixd")
HOME = Path(os.environ.get("MATRIX_HOME", Path.home() / "ledmatrix"))
CONFIG = HOME / "config.json"
CHAR = "0000ffd1-0000-1000-8000-00805f9b34fb"
NAME = "MI Matrix Display"
PORT = int(os.environ.get("MATRIX_PORT", "8095"))
W = H = 16
# Drawing uses "graffiti" mode: one 10-byte command per pixel, which fits in a single Bluetooth packet (this display
# negotiates the minimum 23-byte MTU, so the 100-byte "picture" packets arrive split and garble colours or crash it).
# Only changed pixels are sent, plus a few unchanged ones per frame so a lost command repairs itself.
PIXEL_GAP_S = 0.004          # offe/mi-led-display measured ~360 pixels a second as reliable
HEAL_PER_FRAME = 12
MAX_FPS = 3.0
BLACK = (0, 0, 0)


def load_config() -> dict:
    cfg = {"address": "", "brightness": 0.35, "worker": "http://192.168.1.184:8090", "guardian": "http://127.0.0.1:8081",
           "guardian_token": "", "fahrenheit": True, "clock_24h": False}
    try:
        cfg.update(json.loads(CONFIG.read_text()))
    except (OSError, ValueError):
        pass
    return cfg


def token() -> str:
    p = HOME / "token.txt"
    if not p.exists():
        p.write_text(secrets.token_urlsafe(24))
        p.chmod(0o600)
    return p.read_text().strip()


def hex_color(s: str | None, default=(255, 255, 255)) -> tuple[int, int, int]:
    try:
        s = (s or "").lstrip("#")
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)) if len(s) == 6 else default
    except ValueError:
        return default


# ---------------------------------------------------------------- drawing
FONT = ImageFont.load_default_imagefont()          # the crisp built-in bitmap font: about 6 x 11 pixels

ICONS = {   # 16x16, '#' = on
    "warning": ["       ##       ", "      ####      ", "      ####      ", "     ##  ##     ", "     ##  ##     ", "    ###  ###    ",
                "    ###  ###    ", "   ####  ####   ", "   ####  ####   ", "  ############  ", "  ######  ####  ", " #######  ##### ",
                " ############## ", "################", "################", "                "],
    "shield": ["    ########    ", "  ############  ", " ############## ", " ############## ", " ###########  # ", " ##########  ## ",
               " ##  #####  ### ", " ###  ###  #### ", " ####  #  ##### ", "  ####   #####  ", "  ###### #####  ", "   ##########   ",
               "    ########    ", "     ######     ", "      ####      ", "       ##       "],
    "check": ["                ", "               #", "              ##", "             ###", "            ### ", "           ###  ",
              "#         ###   ", "##       ###    ", "###     ###     ", " ###   ###      ", "  ### ###       ", "   #####        ",
              "    ###         ", "     #          ", "                ", "                "],
    "x": ["##            ##", "###          ###", " ###        ### ", "  ###      ###  ", "   ###    ###   ", "    ###  ###    ",
          "     ######     ", "      ####      ", "      ####      ", "     ######     ", "    ###  ###    ", "   ###    ###   ",
          "  ###      ###  ", " ###        ### ", "###          ###", "##            ##"],
    "heart": ["                ", "  ####    ####  ", " ######  ###### ", "################", "################", "################",
              "################", " ############## ", "  ############  ", "   ##########   ", "    ########    ", "     ######     ",
              "      ####      ", "       ##       ", "                ", "                "],
    "wifi": ["                ", "    ########    ", "  ############  ", " ####      #### ", "###          ###", "##   ######   ##",
             "    ########    ", "   ###    ###   ", "   #        #   ", "      ####      ", "     ######     ", "     ##  ##     ",
             "                ", "       ##       ", "      ####      ", "       ##       "],
    "thermo": ["      ###       ", "     ## ##      ", "     ## ## ##   ", "     ## ##      ", "     ## ## ##   ", "     ## ##      ",
               "     ##### ##   ", "     #####      ", "     #####      ", "    #######     ", "   #########    ", "   #########    ",
               "   #########    ", "    #######     ", "     #####      ", "                "],
    "bell": ["       ##       ", "     ######     ", "    ########    ", "   ##########   ", "   ##########   ", "   ##########   ",
             "   ##########   ", "   ##########   ", "  ############  ", "  ############  ", " ############## ", "################",
             "                ", "      ####      ", "       ##       ", "                "],
    "smile": ["     ######     ", "   ##########   ", "  ############  ", " ####  ##  #### ", " ####  ##  #### ", "################",
              "################", "################", "##  ########  ##", "###  ######  ###", " ###        ### ", " ############## ",
              "  ############  ", "   ##########   ", "     ######     ", "                "],
}
ICON_COLORS = {"warning": (255, 40, 0), "shield": (40, 120, 255), "check": (0, 220, 60), "x": (255, 0, 0), "heart": (255, 0, 60),
               "wifi": (0, 160, 255), "thermo": (255, 120, 0), "bell": (255, 200, 0), "smile": (255, 200, 0)}


def icon(name: str, color=None) -> Image.Image:
    img = Image.new("RGB", (W, H))
    c = color or ICON_COLORS.get(name, (255, 255, 255))
    for y, row in enumerate(ICONS[name]):
        for x, ch in enumerate(row[:W]):
            if ch == "#":
                img.putpixel((x, y), c)
    return img


def text_strip(text: str, color) -> Image.Image:
    """The whole text on one 16-pixel-high strip, padded so it scrolls in from the right and out to the left."""
    width = int(FONT.getlength(text)) if hasattr(FONT, "getlength") else FONT.getsize(text)[0]
    strip = Image.new("RGB", (width + 2 * W, H))
    ImageDraw.Draw(strip).text((W, 2), text, font=FONT, fill=color)
    return strip


def small_text(lines: list[tuple[str, tuple]]) -> Image.Image:
    """Up to two short lines in a 3x5 pixel font, for the clock and readouts."""
    img = Image.new("RGB", (W, H))
    for row, (s, color) in enumerate(lines[:2]):
        x = max(0, (W - (len(s) * 4 - 1)) // 2)
        for ch in s:
            glyph = TINY.get(ch.upper(), TINY[" "])
            for gy, bits in enumerate(glyph):
                for gx in range(3):
                    if bits >> (2 - gx) & 1 and 0 <= x + gx < W:
                        img.putpixel((x + gx, 2 + row * 7 + gy), color)
            x += 4
    return img


# 3x5 font: each glyph is 5 rows of 3 bits
TINY = {
    " ": [0, 0, 0, 0, 0], "0": [7, 5, 5, 5, 7], "1": [2, 6, 2, 2, 7], "2": [7, 1, 7, 4, 7], "3": [7, 1, 7, 1, 7], "4": [5, 5, 7, 1, 1],
    "5": [7, 4, 7, 1, 7], "6": [7, 4, 7, 5, 7], "7": [7, 1, 2, 2, 2], "8": [7, 5, 7, 5, 7], "9": [7, 5, 7, 1, 7], ":": [0, 2, 0, 2, 0],
    "%": [5, 1, 2, 4, 5], "F": [7, 4, 6, 4, 4], "C": [7, 4, 4, 4, 7], "-": [0, 0, 7, 0, 0], ".": [0, 0, 0, 0, 2], "A": [2, 5, 7, 5, 5],
    "P": [6, 5, 6, 4, 4], "M": [5, 7, 7, 5, 5], "H": [5, 5, 7, 5, 5], "K": [5, 5, 6, 5, 5], "D": [6, 5, 5, 5, 6], "S": [7, 4, 7, 1, 7],
    "°": [2, 5, 2, 0, 0], "/": [1, 1, 2, 4, 4],
}


def scale(img: Image.Image, brightness: float) -> Image.Image:
    return img.point(lambda v: int(v * brightness))


def pixels_of(img: Image.Image) -> list[tuple[int, int, int]]:
    img = img.convert("RGB").resize((W, H)) if img.size != (W, H) else img.convert("RGB")
    raw = img.tobytes()                       # R,G,B per pixel, row by row from the top left: the display's order
    return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]


def pixel_command(i: int, r: int, g: int, b: int) -> bytes:
    """Graffiti-mode pixel: BC 01 01 00 <index> R G B <index+1, or FF for index 0> 55."""
    end = 0xFF if i == 0 else (i + 1) % 256
    return bytes([0xBC, 0x01, 0x01, 0x00, i, r, g, b, end, 0x55])


INIT = ["bcff010055", "bc00010155", "bc000d0d55"]    # power on, then graffiti mode


# ---------------------------------------------------------------- display link
class Display:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.client: BleakClient | None = None
        self.address = cfg.get("address", "")
        self.shown: list | None = None         # what the display is believed to show, pixel by pixel
        self.heal_at = 0
        self.error = ""
        self.frames = 0

    async def find(self) -> str:
        if self.address:
            return self.address
        found = await BleakScanner.discover(timeout=10, return_adv=True)
        hits = sorted(((adv.rssi, a) for a, (d, adv) in found.items() if (adv.local_name or d.name) == NAME), reverse=True)
        if not hits:
            raise RuntimeError("display not advertising (close the MI Matrix app on the phone)")
        self.address = hits[0][1]           # the strongest one is the one on the deck
        self.cfg["address"] = self.address
        CONFIG.write_text(json.dumps(self.cfg, indent=2))
        log.info("display found at %s (rssi %s)", self.address, hits[0][0])
        return self.address

    async def connected(self) -> BleakClient:
        if self.client and self.client.is_connected:
            return self.client
        addr = await self.find()
        dev = await BleakScanner.find_device_by_address(addr, timeout=15)
        if dev is None:
            raise RuntimeError(f"{addr} not advertising (connected to the phone app?)")
        self.client = BleakClient(dev, timeout=20)
        await self.client.connect()
        try:
            await self.client._acquire_mtu()            # BlueZ: learn the negotiated size instead of assuming 23
        except Exception:
            pass
        for cmd in INIT:                               # the characteristic only takes write-without-response
            await self.client.write_gatt_char(CHAR, bytes.fromhex(cmd), response=False)
            await asyncio.sleep(0.2)
        self.shown = None                              # unknown: the first frame is drawn in full
        log.info("connected to %s", addr)
        return self.client

    async def show(self, img: Image.Image) -> None:
        want = pixels_of(scale(img, float(self.cfg.get("brightness", 0.35))))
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
            await c.write_gatt_char(CHAR, pixel_command(i, *want[i]), response=False)
            shown[i] = want[i]
            await asyncio.sleep(PIXEL_GAP_S)
        self.shown = shown
        self.frames += 1
        self.error = ""


# ---------------------------------------------------------------- content
class State:
    def __init__(self):
        self.message: dict | None = None      # {"kind", "frames": [...], "fps", "until"}
        self.mode = "idle"
        self.alert: dict | None = None
        self.sensors: dict = {}
        self.guardian: dict = {}

    def set_message(self, frames: list[Image.Image], seconds: float, fps: float = 1.0, kind: str = "message"):
        self.message = {"kind": kind, "frames": frames, "fps": fps, "until": time.time() + max(1.0, min(seconds, 3600))}
        if self.mode == "off":
            self.mode = "idle"


def scroll_frames(text: str, color, speed: float = 1.0) -> tuple[list[Image.Image], float]:
    strip = text_strip(text, color)
    step = 2                                  # 2 px per frame: readable at the display's ~3 frames a second
    frames = [strip.crop((x, 0, x + W, H)) for x in range(0, strip.width - W + 1, step)]
    return frames, min(MAX_FPS, 3.0 * max(0.25, min(speed, 4.0)))


def idle_frames(cfg: dict, st: State) -> list[tuple[Image.Image, float]]:
    """(frame, seconds) to show in turn while nothing else is happening."""
    now = datetime.now()
    hh = now.strftime("%H") if cfg.get("clock_24h") else now.strftime("%I").lstrip("0") or "12"
    out = [(small_text([(hh, (0, 140, 255)), (now.strftime("%M"), (0, 140, 255))]), 6)]
    s = st.sensors
    if s.get("temperature") is not None:
        t = s["temperature"] * 9 / 5 + 32 if cfg.get("fahrenheit", True) else s["temperature"]
        out.append((small_text([(f"{round(t)}{'F' if cfg.get('fahrenheit', True) else 'C'}", (255, 120, 0)),
                                (f"{round(s.get('humidity', 0))}%", (0, 200, 255))]), 4))
    g = st.guardian
    if g:
        out.append((icon("shield", (0, 200, 80) if not g.get("pending_holds") else (255, 160, 0)), 3))
    return out


async def poll_sources(cfg: dict, st: State):
    """UNO Q sensors and Guardian, every 20 s. Failures leave the last values in place."""
    def get(url, headers=None):
        req = urllib.request.Request(url, headers=headers or {})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read())
    while True:
        try:
            s = await asyncio.to_thread(get, cfg["worker"].rstrip("/") + "/sensors")
            th = s.get("thermo") or {}
            if s.get("ok") and th.get("temperature") is not None:
                st.sensors = {"temperature": th["temperature"], "humidity": th.get("humidity")}
        except Exception as exc:
            log.debug("sensors: %s", exc)
        if cfg.get("guardian_token"):
            try:
                h = {"Authorization": f"Bearer {cfg['guardian_token']}"}
                d = await asyncio.to_thread(get, cfg["guardian"].rstrip("/") + "/api/circle/dashboard", h)
                v = await asyncio.to_thread(get, cfg["guardian"].rstrip("/") + "/api/circle", h)
                st.guardian = {"pending_holds": d.get("pending_holds", 0), "totals": d.get("totals", {})}
                alerts = [r for r in v.get("requests", []) if r.get("alert") and r.get("status") == "open"]
                fresh = alerts[0] if alerts and time.time() - alerts[0].get("ts", 0) < 1800 else None
                if fresh and (not st.alert or st.alert.get("id") != fresh["id"]):
                    st.alert = {"id": fresh["id"], "text": f"SCAM ALERT: {fresh.get('from', '')} - {fresh.get('summary', '')}", "until": time.time() + 120}
                elif not fresh:
                    st.alert = None
            except Exception as exc:
                log.debug("guardian: %s", exc)
        await asyncio.sleep(20)


async def render_loop(cfg: dict, st: State, disp: Display):
    idle_i, idle_until, backoff, idle_img = 0, 0.0, 2.0, None
    while True:
        try:
            now = time.time()
            if st.alert and now < st.alert["until"]:
                frames, fps = scroll_frames(st.alert["text"], (255, 30, 0), 1.0)
                await disp.show(icon("warning"))
                await asyncio.sleep(1.5)
                for f in frames:
                    t0 = time.time()
                    await disp.show(f)
                    await asyncio.sleep(max(0.05, 1 / fps - (time.time() - t0)))
                continue
            m = st.message
            if m and now < m["until"]:
                for f in m["frames"]:
                    t0 = time.time()
                    await disp.show(f)
                    await asyncio.sleep(max(0.05, 1 / m["fps"] - (time.time() - t0)))
                    if st.message is not m or (st.alert and time.time() < st.alert["until"]):
                        break
                continue
            st.message = None
            if st.mode == "off":
                await disp.show(Image.new("RGB", (W, H)))
                await asyncio.sleep(1)
                continue
            if now >= idle_until or idle_img is None:
                frames = idle_frames(cfg, st)
                idle_i = (idle_i + 1) % len(frames)
                idle_img, secs = frames[idle_i]
                idle_until = now + secs
            await disp.show(idle_img)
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
def make_handler(loop, cfg, st: State, disp: Display, tok: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authed(self):
            if self.client_address[0] in ("127.0.0.1", "::1"):
                return True
            a = self.headers.get("authorization", "")
            return a.startswith("Bearer ") and secrets.compare_digest(a[7:].strip(), tok)

        def do_GET(self):
            if self.path.split("?")[0] == "/status":
                m = st.message
                return self._send(200, {"address": disp.address, "connected": bool(disp.client and disp.client.is_connected),
                                        "frames_sent": disp.frames, "error": disp.error, "mode": st.mode,
                                        "showing": "alert" if st.alert else (m["kind"] if m else st.mode),
                                        "sensors": st.sensors, "brightness": cfg.get("brightness")})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._authed():
                return self._send(401, {"error": "token required"})
            path, _, query = self.path.partition("?")
            n = int(self.headers.get("content-length") or 0)
            if n > 2_000_000:
                return self._send(413, {"error": "too large"})
            raw = self.rfile.read(n) if n else b""
            try:
                body = json.loads(raw) if raw and path != "/image" else {}
            except ValueError:
                return self._send(400, {"error": "body must be JSON"})
            secs = float(body.get("seconds") or dict(p.split("=", 1) for p in query.split("&") if "=" in p).get("seconds", 20))
            try:
                if path == "/text":
                    text = str(body.get("text", ""))[:500]
                    if not text:
                        return self._send(400, {"error": "text is empty"})
                    frames, fps = scroll_frames(text, hex_color(body.get("color")), float(body.get("speed", 1)))
                    st.set_message(frames, max(secs, len(frames) / fps), fps, "text")
                elif path == "/icon":
                    name = body.get("name")
                    if name not in ICONS:
                        return self._send(400, {"error": f"icons: {sorted(ICONS)}"})
                    st.set_message([icon(name, hex_color(body.get("color"), None) if body.get("color") else None)], secs, 1, "icon")
                elif path == "/pixels":
                    px = body.get("pixels") or []
                    if len(px) != W * H:
                        return self._send(400, {"error": "pixels must be 256 [r,g,b] values, row by row"})
                    img = Image.new("RGB", (W, H))
                    img.putdata([tuple(max(0, min(255, int(c))) for c in p[:3]) for p in px])
                    st.set_message([img], secs, 1, "pixels")
                elif path == "/image":
                    src = Image.open(io.BytesIO(raw))
                    frames, i = [], 0
                    while True:
                        frames.append(src.convert("RGB").resize((W, H), Image.Resampling.LANCZOS))
                        i += 1
                        try:
                            src.seek(i)
                        except EOFError:
                            break
                        if i >= 120:
                            break
                    st.set_message(frames, secs, MAX_FPS if len(frames) > 1 else 1, "image")
                elif path == "/mode":
                    if body.get("mode") not in ("idle", "off"):
                        return self._send(400, {"error": "mode is idle or off"})
                    st.mode, st.message = body["mode"], None
                elif path == "/brightness":
                    cfg["brightness"] = max(0.05, min(1.0, float(body.get("value", 0.35))))
                    CONFIG.write_text(json.dumps(cfg, indent=2))
                else:
                    return self._send(404, {"error": "not found"})
            except Exception as exc:
                return self._send(400, {"error": str(exc)[:200]})
            self._send(200, {"ok": True})
    return H


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    HOME.mkdir(parents=True, exist_ok=True)
    cfg, st = load_config(), State()
    disp, tok = Display(cfg), token()
    loop = asyncio.new_event_loop()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(loop, cfg, st, disp, tok))
    Thread(target=srv.serve_forever, daemon=True).start()
    log.info("matrixd on :%d", PORT)
    frames, fps = scroll_frames("DECK ONLINE", (0, 200, 255))
    st.set_message(frames, len(frames) / fps, fps, "text")
    loop.create_task(poll_sources(cfg, st))
    loop.run_until_complete(render_loop(cfg, st, disp))


if __name__ == "__main__":
    main()
