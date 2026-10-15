#!/usr/bin/env python3
"""A pretend radar detector bridge, for checking the GIGA's RADAR page without the detector.

  python tools/sim_radar.py [port]          default 8097; then in config.yaml:  stats_sources.radar: { url: "http://<pc>:8097/status", every: 1 }

GET /status  -> {"band","freq","strength","direction","alert","mode","muted"} following a 60 s script: quiet, a K-band signal that
                rises into an alert and fades, a short Ka burst from the rear, laser, quiet again.
POST /mute   -> {"muted": true|false} is remembered and echoed in /status (what radar.mute_url expects of a real bridge).
"""
import json, sys, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8097
T0 = time.time(); MUTED = {"v": False}

def sample(t):
    t %= 60
    if t < 10: return {"band": "", "freq": None, "strength": 0, "direction": "", "alert": "", "mode": "highway"}
    if t < 25:
        s = min(100, int((t - 10) * 9)); return {"band": "K", "freq": 24.150, "strength": s, "direction": "front", "alert": "K band ahead" if s >= 45 else "", "mode": "highway"}
    if t < 32:
        s = max(0, 100 - int((t - 25) * 15)); return {"band": "K", "freq": 24.150, "strength": s, "direction": "front", "alert": "", "mode": "highway"}
    if t < 42: return {"band": "Ka", "freq": 34.700, "strength": 78, "direction": "rear", "alert": "Ka 34.7 rear", "mode": "highway"}
    if t < 47: return {"band": "Laser", "freq": None, "strength": 100, "direction": "front", "alert": "LASER", "mode": "highway"}
    return {"band": "", "freq": None, "strength": 0, "direction": "", "alert": "", "mode": "highway"}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/status"): d = sample(time.time() - T0); d["muted"] = MUTED["v"]; return self._send(200, d)
        self._send(404, {"error": "GET /status or POST /mute"})
    def do_POST(self):
        if self.path.startswith("/mute"):
            n = int(self.headers.get("Content-Length") or 0)
            try: MUTED["v"] = bool(json.loads(self.rfile.read(n) or b"{}").get("muted"))
            except ValueError: pass
            return self._send(200, {"muted": MUTED["v"]})
        self._send(404, {})

if __name__ == "__main__":
    print("sim radar bridge on :%d  (GET /status, POST /mute)" % PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
