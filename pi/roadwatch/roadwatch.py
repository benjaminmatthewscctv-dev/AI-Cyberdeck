#!/usr/bin/env python3
"""roadwatch - license plate reader (ALPR / Flock) awareness for the deck, served at http://<pi>:8096/.

Sources:
    map     ALPR cameras mapped in OpenStreetMap (DeFlock's data): a warning on the LED matrix before you reach one
    ble     Flock radio signatures in Bluetooth LE advertisements (battery packs, accessories, Raven units)
    wifi    Flock SoftAP / Flock-XXXXXX beacons seen by the Pi's Wi-Fi (passive: NetworkManager's scan list)
    ir      infrared illuminators / strobes (needs the IR sensor - see README)

Every detection is written to ~/roadwatch/events.jsonl with the GPS position, speed, heading and a snapshot of what
else was on the air (privacy-reduced: see radios.py). GPS comes from matrixd (it reads the UNO Q, and honours its
simulator, which makes this testable from the desk). Data needs the deck token (~/ledmatrix/token.txt) unless the
request comes from the Pi itself.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import subprocess
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from alpr import AlprMap, distance_bearing
from radios import DailyHasher, Heard

log = logging.getLogger("roadwatch")
HOME = Path(os.environ.get("ROADWATCH_HOME", Path.home() / "roadwatch"))
CODE = Path(__file__).resolve().parent
PORT = int(os.environ.get("ROADWATCH_PORT", "8096"))
MATRIX = os.environ.get("ROADWATCH_MATRIX", "http://127.0.0.1:8095")
TOKEN_FILE = Path(os.environ.get("ROADWATCH_TOKEN", Path.home() / "ledmatrix" / "token.txt"))
MOVING_MPH, MOVING_HOLD_S = 5.0, 30.0
REPEAT_S = {"map": 900, "ble": 600, "wifi": 600, "ir": 120}
COLORS = {"map": "#ff7a00", "ble": "#ff00c8", "wifi": "#ff00c8", "ir": "#ff2020"}


def load_config() -> dict:
    cfg = {"matrix_alerts": True, "alert_kinds": ["map", "ble", "wifi", "ir"], "min_level": "medium",
           "ble_scan": True, "wifi_scan": True}
    try:
        cfg.update(json.loads((HOME / "config.json").read_text()))
    except (OSError, ValueError):
        pass
    return cfg


def _http(url: str, body: dict | None = None, timeout: float = 4) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"content-type": "application/json"} if data else {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


class Watch:
    """State shared by the loops and the web server."""

    def __init__(self, cfg: dict, home: Path = HOME):
        self.cfg, self.home = cfg, home
        home.mkdir(parents=True, exist_ok=True)
        self.gps: dict = {"fix": 0}
        self.moving_until = 0.0
        self.alpr = AlprMap(home / "alpr_cache.json")
        self.heard = Heard(DailyHasher(home / "hash.key"))
        self.last_seen: dict[str, float] = {}         # "kind:id" -> when it was last logged
        self.counts = {"map": 0, "ble": 0, "wifi": 0, "ir": 0}
        self.recent: list[dict] = []
        self.status = {"ble": "off", "wifi": "off", "ir": "no sensor"}
        self.notify = self._matrix

    # ------------------------------------------------------------------ motion
    def update_gps(self, g: dict, now: float | None = None) -> None:
        now = now or time.time()
        self.gps = g or {"fix": 0}
        if g.get("fix") and float(g.get("mph") or 0) > MOVING_MPH:
            self.moving_until = now + MOVING_HOLD_S

    def moving(self, now: float | None = None) -> bool:
        return (now or time.time()) < self.moving_until

    def where(self) -> dict:
        g = self.gps
        if not g.get("fix"):
            return {"lat": None, "lon": None}
        return {"lat": g.get("lat"), "lon": g.get("lon"), "mph": round(float(g.get("mph") or 0), 1),
                "course": g.get("course"), "alt": g.get("alt"), "simulated": bool(g.get("simulated"))}

    # ------------------------------------------------------------------ events
    def record(self, kind: str, key: str, level: str, detail: dict, now: float | None = None) -> dict | None:
        """Log a detection once per REPEAT_S for the same thing; returns the event if it was new."""
        now = now or time.time()
        k = f"{kind}:{key}"
        if now - self.last_seen.get(k, 0) < REPEAT_S.get(kind, 600):
            return None
        self.last_seen[k] = now
        ev = {"t": round(now, 1), "time": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(now)), "kind": kind,
              "level": level, **self.where(), "detail": detail, "nearby": self.heard.snapshot(now)}
        with open(self.home / "events.jsonl", "a") as f:
            f.write(json.dumps(ev) + "\n")
        self.counts[kind] = self.counts.get(kind, 0) + 1
        self.recent = ([ev] + self.recent)[:50]
        log.info("%s %s %s", kind, level, json.dumps(detail)[:200])
        if self.cfg.get("matrix_alerts") and kind in self.cfg.get("alert_kinds", []) and self._level_ok(level):
            self.notify(kind, ev)
        return ev

    def _level_ok(self, level: str) -> bool:
        order = {"low": 1, "medium": 2, "high": 3}
        return order.get(level, 0) >= order.get(self.cfg.get("min_level", "medium"), 2)

    def _matrix(self, kind: str, ev: dict) -> None:
        d = ev["detail"]
        text = {"map": f"ALPR {d.get('distance_m', '')}M AHEAD", "ble": "FLOCK RADIO NEAR", "wifi": "FLOCK WIFI NEAR",
                "ir": "IR FLASH"}.get(kind, kind.upper())

        def send():
            try:
                _http(MATRIX + "/api/text", {"text": text, "color": COLORS.get(kind, "#ff7a00"), "seconds": 6})
            except Exception as exc:
                log.debug("matrix: %s", exc)
        Thread(target=send, daemon=True).start()

    # ------------------------------------------------------------------ checks
    def check_map(self, now: float | None = None) -> list[dict]:
        g = self.gps
        if not g.get("fix") or g.get("lat") is None:
            return []
        out = []
        for cam in self.alpr.ahead(float(g["lat"]), float(g["lon"]), g.get("course"), self.moving(now))[:2]:
            ev = self.record("map", cam["id"], "high", cam, now)
            if ev:
                out.append(ev)
        return out

    def on_ble(self, address: str, name, rssi, company_ids, uuids, now: float | None = None) -> dict | None:
        rec = self.heard.add_ble(address, name, rssi, company_ids, uuids, now)
        if rec["level"]:
            return self.record("ble", address, rec["level"], {"address": address, "name": name or "", "rssi": rssi,
                                                             "reasons": rec["reasons"]}, now)
        return None

    def on_wifi(self, bssid: str, ssid, signal, now: float | None = None) -> dict | None:
        rec = self.heard.add_wifi(bssid, ssid, signal, now)
        if rec["level"]:
            return self.record("wifi", bssid, rec["level"], {"bssid": bssid, "ssid": ssid or "", "signal": signal,
                                                            "reasons": rec["reasons"]}, now)
        return None


# ---------------------------------------------------------------------- loops
async def gps_loop(w: Watch):
    while True:
        try:
            s = await asyncio.to_thread(_http, MATRIX + "/api/state", None, 3)
            w.update_gps(s.get("gps") or {"fix": 0})
        except Exception as exc:
            w.update_gps({"fix": 0})
            log.debug("gps: %s", exc)
        await asyncio.sleep(1)


async def map_loop(w: Watch):
    while True:
        g = w.gps
        if g.get("fix") and g.get("lat") is not None and w.alpr.needs_fetch(g["lat"], g["lon"]):
            n = await asyncio.to_thread(w.alpr.fetch, float(g["lat"]), float(g["lon"]))
            log.info("ALPR map: %d cameras cached%s", n, f" (error: {w.alpr.error})" if w.alpr.error else "")
        w.check_map()
        await asyncio.sleep(1)


async def ble_loop(w: Watch):
    from bleak import BleakScanner

    def cb(dev, adv):
        try:
            w.on_ble(dev.address, adv.local_name or dev.name, adv.rssi, list(adv.manufacturer_data), list(adv.service_uuids))
        except Exception as exc:
            log.debug("ble: %s", exc)
    while True:
        if not w.cfg.get("ble_scan", True):
            w.status["ble"] = "off"
            await asyncio.sleep(10)
            continue
        try:
            async with BleakScanner(detection_callback=cb):
                w.status["ble"] = "scanning"
                while w.cfg.get("ble_scan", True):
                    await asyncio.sleep(5)
                    w.heard.prune()
        except Exception as exc:
            w.status["ble"] = f"error: {exc}"[:120]
            log.warning("BLE scan: %s", exc)
            await asyncio.sleep(15)


_NMCLI_SPLIT = re.compile(r"(?<!\\):")


def parse_nmcli(text: str) -> list[tuple[str, str, int]]:
    """'BSSID:SSID:SIGNAL' lines from nmcli -t (colons inside fields are escaped as \\:)."""
    out = []
    for line in text.splitlines():
        parts = [p.replace("\\:", ":") for p in _NMCLI_SPLIT.split(line)]
        if len(parts) >= 3:
            try:
                out.append((parts[0].lower(), parts[1], int(parts[2] or 0)))
            except ValueError:
                pass
    return out


async def wifi_loop(w: Watch):
    """NetworkManager already scans; reading its list costs nothing and does not disturb the hotspot link."""
    while True:
        if w.cfg.get("wifi_scan", True):
            try:
                r = await asyncio.to_thread(subprocess.run, ["nmcli", "-t", "-f", "BSSID,SSID,SIGNAL", "dev", "wifi", "list",
                                                             "--rescan", "auto"], capture_output=True, text=True, timeout=20)
                for bssid, ssid, sig in parse_nmcli(r.stdout):
                    w.on_wifi(bssid, ssid, sig)
                w.status["wifi"] = "listening"
            except Exception as exc:
                w.status["wifi"] = f"error: {exc}"[:120]
        await asyncio.sleep(20)


# ---------------------------------------------------------------------- web
def read_events(home: Path, since: float = 0, limit: int = 2000) -> list[dict]:
    p = home / "events.jsonl"
    out = []
    if p.exists():
        with open(p) as f:
            for line in f:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue                                  # a line cut short by a power cut
                if ev.get("t", 0) > since:
                    out.append(ev)
    return out[-limit:]


def to_geojson(events: list[dict]) -> dict:
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [e["lon"], e["lat"]]},
              "properties": {k: e[k] for k in ("time", "kind", "level", "mph", "course") if k in e} | {"detail": e.get("detail")}}
             for e in events if e.get("lat") is not None]
    return {"type": "FeatureCollection", "features": feats}


def make_server(w: Watch, tok: str) -> ThreadingHTTPServer:
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body, ctype: str = "application/json", extra: dict | None = None):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-type", ctype)
            self.send_header("content-length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _authed(self) -> bool:
            if self.client_address[0] in ("127.0.0.1", "::1"):
                return True
            a = self.headers.get("authorization", "")
            return bool(tok) and a.startswith("Bearer ") and secrets.compare_digest(a[7:].strip(), tok)

        def do_GET(self):
            path, _, qs = self.path.partition("?")
            q = dict(urllib.parse.parse_qsl(qs))
            if path in ("/", "/map"):
                return self._send(200, (CODE / "map.html").read_bytes(), "text/html; charset=utf-8")
            if path == "/status":                     # open: counts only, no location
                return self._send(200, {"gps_fix": bool(w.gps.get("fix")), "moving": w.moving(), "counts": w.counts,
                                        "cameras_cached": len(w.alpr.cameras), "map_error": w.alpr.error, "radios": w.status,
                                        "heard_now": {"ble": len(w.heard.ble), "wifi": len(w.heard.wifi)}})
            if not self._authed():
                return self._send(401, {"error": "token required"})
            if path == "/api/state":
                return self._send(200, {"gps": w.where(), "moving": w.moving(), "counts": w.counts, "recent": w.recent[:20],
                                        "radios": w.status, "cameras_cached": len(w.alpr.cameras), "map_error": w.alpr.error,
                                        "config": w.cfg})
            if path == "/api/events":
                return self._send(200, {"events": read_events(w.home, float(q.get("since") or 0))})
            if path == "/api/events.geojson":
                return self._send(200, to_geojson(read_events(w.home)), "application/geo+json",
                                  {"content-disposition": 'attachment; filename="roadwatch-events.geojson"'})
            if path == "/api/cameras":
                try:
                    lat, lon, r = float(q["lat"]), float(q["lon"]), min(float(q.get("r") or 5000), 20000)
                except (KeyError, ValueError):
                    return self._send(400, {"error": "lat, lon (and r metres) required"})
                cams = [{"id": cid, **c} for cid, c in w.alpr.cameras.items()
                        if distance_bearing(lat, lon, c["lat"], c["lon"])[0] <= r]
                return self._send(200, {"cameras": cams[:3000]})
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._authed():
                return self._send(401, {"error": "token required"})
            path = self.path.split("?")[0]
            n = int(self.headers.get("content-length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}") if 0 < n < 100_000 else {}
            if path == "/api/config":
                for k in ("matrix_alerts", "ble_scan", "wifi_scan"):
                    if k in body:
                        w.cfg[k] = bool(body[k])
                if body.get("min_level") in ("low", "medium", "high"):
                    w.cfg["min_level"] = body["min_level"]
                if isinstance(body.get("alert_kinds"), list):
                    w.cfg["alert_kinds"] = [k for k in body["alert_kinds"] if k in REPEAT_S]
                (w.home / "config.json").write_text(json.dumps(w.cfg, indent=2))
                return self._send(200, {"ok": True, "config": w.cfg})
            if path == "/api/test-alert":                # see the warning on the matrix without a camera nearby
                w.notify(str(body.get("kind") or "map"), {"detail": {"distance_m": 250}})
                return self._send(200, {"ok": True})
            self._send(404, {"error": "not found"})

    return ThreadingHTTPServer(("0.0.0.0", PORT), H)


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config()
    w = Watch(cfg)
    try:
        tok = TOKEN_FILE.read_text().strip()
    except OSError:
        tok = ""
    srv = make_server(w, tok)
    Thread(target=srv.serve_forever, daemon=True).start()
    log.info("roadwatch on :%d, %d ALPR cameras cached", PORT, len(w.alpr.cameras))
    await asyncio.gather(gps_loop(w), map_loop(w), ble_loop(w), wifi_loop(w))


if __name__ == "__main__":
    asyncio.run(main())
