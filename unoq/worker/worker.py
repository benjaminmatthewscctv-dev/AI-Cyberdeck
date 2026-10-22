#!/usr/bin/env python3
"""deckworker - the UNO Q's own service.

The UNO Q keeps the hardware that is physically bolted to it: the Modulino Thermo and Movement on its Qwiic connector, reachable only
through this board's arduino-router socket. This service owns that link and serves it over HTTP, so whatever runs the deck - deckd on
this board today, deckd on the Pi 5 tomorrow - reads sensors the same way.

  GET  /sensors   the latest reading (metric and US units, plus roll/pitch/g; "gps" from the module on D0/D1 with mcu_sensors 0.4+)
  GET  /health    bridge state, microcontroller firmware, how many resets it has needed
  POST /reset     reset the microcontroller
  POST /reflash   rebuild and upload its sketch

It also carries the watchdog. After a cold boot the sketch sometimes never registers its methods with the router; measured on this
board, a reset alone usually does not bring them back but a reflash always has, so the watchdog resets first and escalates.
"""
import hmac, json, math, os, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bridge import Router

VERSION = "0.1"
SOCKET = os.environ.get("DECK_ROUTER_SOCKET", "/var/run/arduino-router.sock")
RESET_CMD = os.environ.get("DECK_MCU_RESET", "/opt/openocd/bin/arduino-reset.sh")
# A reset alone often does not bring the sketch's Bridge methods back after a cold boot; reflashing always has. So the watchdog
# escalates rather than resetting forever. Set DECK_MCU_REFLASH empty to disable.
REFLASH_CMD = os.environ.get("DECK_MCU_REFLASH", "cd ~/cyberdeck-src && arduino-cli compile --upload -b arduino:zephyr:unoq mcu_sensors")
PORT = int(os.environ.get("DECK_WORKER_PORT", "8090"))
POLL_HZ = float(os.environ.get("DECK_WORKER_POLL_HZ", "5"))
TOKEN = os.environ.get("DECK_WORKER_TOKEN", "")          # needed for /reset and /reflash from another machine


class Sensors(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.data = {"ok": False, "error": "starting", "t": 0}
        self.resets = 0; self.reflashes = 0; self.mcu_version = None; self.last_reset = 0; self.last_reflash = 0; self.busy = ""
        self.op = threading.Lock()                               # one reset or reflash at a time, watchdog or HTTP

    def snapshot(self):
        with self.lock: return dict(self.data)

    def _run(self, cmd, timeout):
        try: return subprocess.run(cmd, shell=True, timeout=timeout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except Exception: return False

    def reset_mcu(self, reason="asked"):
        if not self.op.acquire(blocking=False): return False
        self.last_reset = time.time(); self.resets += 1; self.busy = "resetting (%s)" % reason
        try: return self._run(RESET_CMD, 40)
        finally: self.busy = ""; self.op.release()

    def reflash_mcu(self, reason="asked"):
        """the heavier remedy: rebuild and upload the sketch. Takes about a minute and always works when a reset does not."""
        if not REFLASH_CMD or not self.op.acquire(blocking=False): return False
        self.last_reflash = time.time(); self.reflashes += 1; self.busy = "reflashing (%s)" % reason
        try:
            ok = self._run(REFLASH_CMD, 480)
            # the upload writes the sketch to flash but the running one keeps going until the MCU is reset (seen 2026-10-22:
            # three "successful" uploads of 1.0, the board still answering 0.8 until arduino-reset.sh ran); reset, and forget
            # the cached version string so the next poll reads the new sketch's
            if ok and RESET_CMD: self.busy = "reset after reflash"; self._run(RESET_CMD, 40); self.mcu_version = None
            return ok
        finally: self.busy = ""; self.op.release()

    @staticmethod
    def _gps(r):
        """the GPS module on D0/D1 + its compass on SDA/SCL (mcu_sensors 0.4+); None with an older sketch"""
        try: f = str(r.call("read_gps")).split(",")
        except Exception: return None
        if len(f) < 19: return None
        knots = float(f[5]); alt = float(f[3])
        return {"fix": int(f[0]), "lat": float(f[1]), "lon": float(f[2]), "alt": alt, "alt_ft": alt * 3.28084, "sats": int(f[4]),
                "knots": knots, "mph": knots * 1.15078, "kmh": knots * 1.852, "course": float(f[6]), "utc": f[7], "date": f[8],
                "baud": int(f[9]), "proto": f[10], "frames": int(f[11]), "raw_bytes": int(f[12]),
                "compass": f[13], "heading": float(f[14]), "mag": [float(f[15]), float(f[16]), float(f[17])], "i2c": f[18],
                "source": "uno-q",
                # mcu_sensors 0.5+: satellites heard at all (-1 = no per-satellite report yet), strongest C/N0 (dB-Hz), NAV ids seen
                "visible": int(f[19]) if len(f) > 21 else None, "best_cno": int(f[20]) if len(f) > 21 else None,
                "nav_msgs": f[21] if len(f) > 21 else None,
                # mcu_sensors 0.6+: fixes per second as the module delivers them, and whether the 5 Hz request has been sent
                "fixes_per_s": int(f[22]) if len(f) > 23 else None, "rate_set": bool(int(f[23])) if len(f) > 23 else None}

    def run(self):
        r = Router(SOCKET); down_since = None
        while True:
            try:
                # "temperature,humidity,ax,ay,az,gx,gy,gz,flags"  flags bit0 = thermo present, bit1 = movement present
                f = [float(x) for x in str(r.call("read_sensors")).split(",")]
                flags = int(f[8]); out = {"ok": True, "t": time.time(), "flags": flags, "error": None}
                if flags & 1:
                    out["thermo"] = {"temperature": f[0], "temperature_f": f[0] * 9 / 5 + 32, "humidity": f[1]}
                if flags & 2:
                    ax, ay, az = f[2], f[3], f[4]
                    out["move"] = {"ax": ax, "ay": ay, "az": az, "gx": f[5], "gy": f[6], "gz": f[7],
                                   "roll": math.degrees(math.atan2(ay, az)),
                                   "pitch": math.degrees(math.atan2(-ax, math.hypot(ay, az))),
                                   "g": math.sqrt(ax * ax + ay * ay + az * az)}
                gps = self._gps(r)
                if gps: out["gps"] = gps
                if self.mcu_version is None:
                    try: self.mcu_version = str(r.call("mcu_version"))
                    except Exception: pass
                with self.lock: self.data = out
                down_since = None
                time.sleep(1.0 / max(0.2, POLL_HZ))
            except Exception as e:
                with self.lock: self.data = {"ok": False, "error": str(e), "t": time.time()}
                r.close(); time.sleep(2.0)
                # After a cold power-up the sketch's registration sometimes never lands. Reset first, reflash if that did not take.
                down_since = down_since or time.time(); down_for = time.time() - down_since
                if "not available" in str(e):
                    if down_for > 90 and time.time() - self.last_reflash > 900: self.reflash_mcu("still missing after a reset")
                    elif down_for > 25 and time.time() - self.last_reset > 90: self.reset_mcu("methods missing")


def make_handler(sensors):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a): pass

        def _send(self, code, body):
            body = json.dumps(body).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/sensors": self._send(200, sensors.snapshot())
            elif path in ("/health", "/"):
                d = sensors.snapshot()
                self._send(200, {"service": "deckworker", "version": VERSION, "bridge_ok": bool(d.get("ok")),
                                 "error": d.get("error"), "mcu_version": sensors.mcu_version, "resets": sensors.resets, "reflashes": sensors.reflashes, "busy": sensors.busy,
                                 "age": round(time.time() - d.get("t", 0), 2) if d.get("t") else None})
            else: self._send(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            n = int(self.headers.get("Content-Length") or 0); self.rfile.read(min(n, 65536))
            given = self.headers.get("X-Deck-Token")
            local = self.client_address[0] in ("127.0.0.1", "::1") and given is not None and not self.headers.get("Origin")
            if not local and not (TOKEN and given and hmac.compare_digest(given.encode(), TOKEN.encode())):
                self._send(403, {"error": "send X-Deck-Token (DECK_WORKER_TOKEN) - or call from this board"}); return
            if sensors.busy: self._send(409, {"error": "busy: " + sensors.busy}); return
            if path == "/reset": self._send(200, {"ok": sensors.reset_mcu("http"), "resets": sensors.resets})
            elif path == "/reflash": self._send(200, {"ok": sensors.reflash_mcu("http"), "reflashes": sensors.reflashes})
            else: self._send(404, {"error": "not found"})
    return H


def main():
    s = Sensors(); s.start()
    print("deckworker %s on port %d (bridge %s)" % (VERSION, PORT, SOCKET), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(s)).serve_forever()


if __name__ == "__main__": main()
