#!/usr/bin/env python3
"""deckworker - the UNO Q's own service.

The UNO Q keeps the hardware that is physically bolted to it: the Modulino Thermo and Movement on its Qwiic connector, reachable only
through this board's arduino-router socket. This service owns that link and serves it over HTTP, so whatever runs the deck - deckd on
this board today, deckd on the Pi 5 tomorrow - reads sensors the same way.

  GET  /sensors   the latest reading (metric and US units, plus roll/pitch/g; "gps" from the module on D0/D1 with mcu_sensors 0.4+)
  GET  /health    bridge state, microcontroller firmware, how many resets it has needed
  POST /reset     reset the microcontroller
  POST /reflash   rebuild and upload its sketch
  GET  /compass              the compass calibration in use, and a running calibration's progress
  POST /compass/calibrate    {"seconds": 45}: turn the deck slowly through a full circle meanwhile; the magnetometer's min/max
                             give the hard-iron offsets and x/y scales, saved to COMPASS_FILE
  POST /compass/declination  {"deg": -3.8, "mount": 0}: magnetic declination (east +) and the module's rotation on the deck

GPS (0.2): "fix" as before; without a fix lat/lon/alt are null (the module reports a placeholder position then - 50.05 N 62.50 W
at 12.5 km on 2026-09-29) and "last_fix" keeps the last real one. "lock" tells how the fix holds: seconds since the last fix, time
to first fix after this service started, how often it was lost, and the share of the last hour with a fix.
Compass (0.2): "heading" is the calibrated magnetic heading once a calibration exists (the raw one before, as in 0.1), plus
"heading_raw", "heading_true" (declination added), "cardinal" and "heading_cal". Not tilt-compensated: keep the module level.

It also carries the watchdog. After a cold boot the sketch sometimes never registers its methods with the router; measured on this
board, a reset alone usually does not bring them back but a reflash always has, so the watchdog resets first and escalates.
"""
import collections, hmac, json, math, os, subprocess, sys, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bridge import Router

VERSION = "0.2"
SOCKET = os.environ.get("DECK_ROUTER_SOCKET", "/var/run/arduino-router.sock")
RESET_CMD = os.environ.get("DECK_MCU_RESET", "/opt/openocd/bin/arduino-reset.sh")
# A reset alone often does not bring the sketch's Bridge methods back after a cold boot; reflashing always has. So the watchdog
# escalates rather than resetting forever. Set DECK_MCU_REFLASH empty to disable (the reset step still runs).
# Compiling on the board is heavy: on 2026-09-29 the UNO Q browned out mid-build and rebooted into a reflash loop. Since then Pansie
# runs with an upload-only command instead (drop-in deckworker.service.d/reflash-prebuilt.conf): the sketch is built on a PC
# (arduino-cli compile --output-dir) and the binaries copied to ~/mcu_build, so a reflash is just the ~20 s upload.
REFLASH_CMD = os.environ.get("DECK_MCU_REFLASH", "cd ~/cyberdeck-src && arduino-cli compile --upload -b arduino:zephyr:unoq mcu_sensors")
PORT = int(os.environ.get("DECK_WORKER_PORT", "8090"))
POLL_HZ = float(os.environ.get("DECK_WORKER_POLL_HZ", "5"))
TOKEN = os.environ.get("DECK_WORKER_TOKEN", "")          # needed for /reset and /reflash from another machine
COMPASS_FILE = os.path.expanduser(os.environ.get("DECK_COMPASS_FILE", "~/.config/deckworker/compass.json"))
# Huntsville, AL: about 3.8 deg west (WMM2025, 2026). Set the deck's own with POST /compass/declination when it lives elsewhere.
DEFAULT_DECLINATION = float(os.environ.get("DECK_DECLINATION", "-3.8"))
CARDINALS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]


def load_compass():
    try:
        with open(COMPASS_FILE) as f: c = json.load(f)
    except (OSError, ValueError): c = {}
    c.setdefault("declination", DEFAULT_DECLINATION); c.setdefault("mount", 0.0)
    return c


def save_compass(c):
    os.makedirs(os.path.dirname(COMPASS_FILE), exist_ok=True)
    with open(COMPASS_FILE + ".tmp", "w") as f: json.dump(c, f, indent=1)
    os.replace(COMPASS_FILE + ".tmp", COMPASS_FILE)


def heading_from(mag, cal):
    """(magnetic heading, calibrated?) - same axes as the sketch (atan2(y, x)), with the saved hard-iron offsets and x/y scales"""
    x, y = mag[0], mag[1]
    if cal.get("offset"):
        x = (x - cal["offset"][0]) * cal["scale"][0]; y = (y - cal["offset"][1]) * cal["scale"][1]
    return (math.degrees(math.atan2(y, x)) + cal.get("mount", 0.0)) % 360, bool(cal.get("offset"))


class Sensors(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.data = {"ok": False, "error": "starting", "t": 0}
        self.resets = 0; self.reflashes = 0; self.mcu_version = None; self.last_reset = 0; self.last_reflash = 0; self.busy = ""
        self.op = threading.Lock()                               # one reset or reflash at a time, watchdog or HTTP
        self.compass = load_compass(); self.cal_run = None     # a calibration in progress: {"until", "samples"}
        self.lock_t0 = time.time(); self.first_fix = None; self.last_fix = None; self.last_pos = None; self.losses = 0
        self.had_fix = False; self.fix_hist = collections.deque()   # (t, fix) once a second for the last hour

    def _track(self, gps):
        """lock history, compass calibration and heading - adds to the gps dict in place"""
        now = time.time(); fixed = gps["fix"] == 1
        if fixed:
            self.last_fix = now; self.first_fix = self.first_fix or now
            self.last_pos = {"lat": gps["lat"], "lon": gps["lon"], "alt": gps["alt"], "t": round(now, 1)}
        elif self.had_fix and gps["fix"] == 0: self.losses += 1
        self.had_fix = fixed
        if not fixed: gps["lat"] = gps["lon"] = gps["alt"] = gps["alt_ft"] = None
        if not self.fix_hist or now - self.fix_hist[-1][0] >= 1.0: self.fix_hist.append((now, 1 if fixed else 0))
        while self.fix_hist and now - self.fix_hist[0][0] > 3600: self.fix_hist.popleft()
        gps["last_fix"] = self.last_pos
        gps["lock"] = {"since_fix_s": round(now - self.last_fix, 1) if self.last_fix else None,
                       "ttff_s": round(self.first_fix - self.lock_t0, 1) if self.first_fix else None,
                       "lost": self.losses, "fix_pct_1h": round(100.0 * sum(f for _, f in self.fix_hist) / len(self.fix_hist), 1),
                       "window_s": round(now - self.fix_hist[0][0])}
        if gps.get("heading", -1) >= 0 and any(gps["mag"]):
            run = self.cal_run
            if run is not None:
                if now < run["until"]: run["samples"].append(gps["mag"])
                else: self._finish_calibration()
            raw = gps["heading"]; h, cal = heading_from(gps["mag"], self.compass)
            true = (h + self.compass.get("declination", 0.0)) % 360
            gps.update(heading_raw=raw, heading=round(h, 1), heading_true=round(true, 1), heading_cal=cal,
                       cardinal=CARDINALS[int((true + 11.25) // 22.5) % 16])

    def start_calibration(self, seconds):
        self.cal_run = {"until": time.time() + seconds, "samples": [], "seconds": seconds}

    def _finish_calibration(self):
        s = self.cal_run["samples"]; self.cal_run = None
        if len(s) < 20: self.compass["last_result"] = "too few samples (%d)" % len(s); return
        lo = [min(m[i] for m in s) for i in range(3)]; hi = [max(m[i] for m in s) for i in range(3)]
        off = [(a + b) / 2 for a, b in zip(lo, hi)]; span = [b - a for a, b in zip(lo, hi)]
        sectors = len({int((math.degrees(math.atan2(m[1] - off[1], m[0] - off[0])) % 360) // 30) for m in s})
        if sectors < 10 or min(span[0], span[1]) < 200:
            self.compass["last_result"] = ("not a full circle: %d of 12 directions seen, x/y spans %.0f/%.0f - turn slower, all the way round"
                                           % (sectors, span[0], span[1]))
            return
        avg = (span[0] + span[1]) / 2
        self.compass.update(offset=[round(v, 1) for v in off], scale=[round(avg / span[0], 4), round(avg / span[1], 4), 1.0],
                            spans=[round(v) for v in span], samples=len(s), sectors=sectors,
                            calibrated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                            last_result="ok: offsets x %.0f y %.0f z %.0f, x/y scale %.3f/%.3f"
                                        % (off[0], off[1], off[2], avg / span[0], avg / span[1]))
        save_compass(self.compass)

    def compass_status(self):
        c = dict(self.compass); run = self.cal_run
        if run: c["calibrating"] = {"remaining_s": round(max(0, run["until"] - time.time()), 1), "samples": len(run["samples"])}
        return c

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
        try: return self._run(REFLASH_CMD, 480)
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
                "nav_msgs": f[21] if len(f) > 21 else None}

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
                if gps:
                    try: gps["detail"] = str(r.call("gps_detail"))           # mcu_sensors 0.6+: version, constellations, satellites
                    except Exception: pass
                    self._track(gps)
                    out["gps"] = gps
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
                    if down_for > 90 and REFLASH_CMD and time.time() - self.last_reflash > 900: self.reflash_mcu("still missing after a reset")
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
            elif path == "/compass": self._send(200, sensors.compass_status())
            elif path in ("/health", "/"):
                d = sensors.snapshot()
                self._send(200, {"service": "deckworker", "version": VERSION, "bridge_ok": bool(d.get("ok")),
                                 "error": d.get("error"), "mcu_version": sensors.mcu_version, "resets": sensors.resets, "reflashes": sensors.reflashes, "busy": sensors.busy,
                                 "age": round(time.time() - d.get("t", 0), 2) if d.get("t") else None})
            else: self._send(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(min(n, 65536))
            try: body = json.loads(raw or b"{}")
            except ValueError: body = {}
            given = self.headers.get("X-Deck-Token")
            local = self.client_address[0] in ("127.0.0.1", "::1") and given is not None and not self.headers.get("Origin")
            if not local and not (TOKEN and given and hmac.compare_digest(given.encode(), TOKEN.encode())):
                self._send(403, {"error": "send X-Deck-Token (DECK_WORKER_TOKEN) - or call from this board"}); return
            if sensors.busy: self._send(409, {"error": "busy: " + sensors.busy}); return
            if path == "/reset": self._send(200, {"ok": sensors.reset_mcu("http"), "resets": sensors.resets})
            elif path == "/reflash": self._send(200, {"ok": sensors.reflash_mcu("http"), "reflashes": sensors.reflashes})
            elif path == "/compass/calibrate":
                secs = max(15.0, min(180.0, float(body.get("seconds", 45))))
                sensors.start_calibration(secs)
                self._send(200, {"ok": True, "seconds": secs, "do": "turn the deck slowly through a full circle"})
            elif path == "/compass/declination":
                c = sensors.compass
                if "deg" in body: c["declination"] = float(body["deg"])
                if "mount" in body: c["mount"] = float(body["mount"])
                save_compass(c); self._send(200, sensors.compass_status())
            else: self._send(404, {"error": "not found"})
    return H


def main():
    s = Sensors(); s.start()
    print("deckworker %s on port %d (bridge %s)" % (VERSION, PORT, SOCKET), flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), make_handler(s)).serve_forever()


if __name__ == "__main__": main()
