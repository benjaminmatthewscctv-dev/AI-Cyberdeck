#!/usr/bin/env python3
# Radar ingest + relay + capture + DRIVE LOG (deckhub). Single reader of the Nano
# ESP32 JSON stream (resolves ports BY BOARD NAME). It:
#   - relays compact "RADAR ..." lines to the GIGA (RADAR tab)
#   - logs alerts/events/15s-status to ~/radar_log/
#   - CAPTURE: when ~/radar_data/.capture holds a label, logs EVERY frame (all
#     features) to ~/radar_data/frames_<label>_<date>.csv -> the training dataset.
#   - DRIVE LOG: when ~/radar_data/.drive holds a label, writes ONE clean encounter
#     row per alert to ~/radar_log/drive_<label>_<date>.csv -> every alert + the
#     radar frequency (band + synth MHz + freq label) it was picked up on, peak RSSI,
#     duration, and the GPS lat/lon/speed at detection (from ~/gps_log). This is the
#     drive record: "all alerts and radar frequencies picked up during the drive".
#   - BRIDGE: serves the latest frame to the deck on :8097 (deckd's stats_sources.radar):
#       GET /status  -> {band, freq, strength 0-100, direction, alert, mode, muted, ...detail}  (503 when the Nano is silent > 10 s)
#       GET /events  -> the last 30 alert_start / alert_end events
#       POST /mute   -> {"muted": true|false} remembered in ~/radar_data/.muted (the GIGA's MUTE button, through deckd)
#       GET/POST /volume -> {"volume": 0-100} or {"delta": +-10}: THE Pi's speaker level - the Codec Zero's Lineout mixer, so it
#                      applies to everything that plays here (radar tones, the deck's spoken replies); kept in ~/radar_data/.volume
#                      and re-applied when this starts
#       POST /test   -> {"band": "Ka"}: two seconds of that band's tone, to hear the level
#       POST /play   -> a WAV body (audio/wav): played on the speaker, one at a time (deckd sends its spoken replies here)
#   - AUDIO: every alert_start plays the band's beep pattern on the Codec Zero speaker until alert_end (X 660 Hz, K 880, Ka 1320,
#     laser a long 1760 Hz tone, untuned 740), silent while muted or at volume 0.
# Start/stop with the `radar-cap` / `radar-drive` helpers. Stdlib only, self-healing.
import os, json, datetime, subprocess, time, glob, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
ACLI = os.path.expanduser("~/.local/bin/arduino-cli")
LOG  = os.path.expanduser("~/radar_log");  os.makedirs(LOG, exist_ok=True)
DATA = os.path.expanduser("~/radar_data"); os.makedirs(DATA, exist_ok=True)
GPSD = os.path.expanduser("~/gps_log")
CAPFILE   = os.path.join(DATA, ".capture")
DRIVEFILE = os.path.join(DATA, ".drive")
FRAME_COLS = ["utc","label","t","band","lock","synth","rssi_v","rssi_max_v","rssi_pulses",
              "laser_v","laser_max_v","af_v","vtune_v","alert","src","class"]
DRIVE_COLS = ["start_utc","end_utc","dur_s","band","freq","synth_mhz","peak_v","rssi_max_v",
              "class","src","lat","lon","speed_kn"]
def ts():  return datetime.datetime.now().isoformat(timespec="seconds")
def day(): return datetime.datetime.now().strftime("%Y%m%d")
def logline(fn, s):
    with open(os.path.join(LOG, fn), "a") as f: f.write(s + "\n")
def find_port(match):
    try:
        out = subprocess.run([ACLI, "board", "list"], capture_output=True, text=True, timeout=8).stdout
        for line in out.splitlines():
            if match in line and "/dev/ttyACM" in line:
                return line.split()[0]
    except Exception: pass
    return None

# band name -> human radar-band frequency label. "untuned" slots fall back to the
# synth MHz (the LO we locked) until synth->X/K/Ka calibration is done.
BAND_FREQ = {"X":"10.525 GHz","K":"24.1 GHz","Ka":"33.4-36 GHz","Ku":"13.45 GHz","laser":"905 nm"}
def freq_label(band, synth):
    if band in BAND_FREQ: return BAND_FREQ[band]
    try: return "synth %.0f MHz" % float(synth)
    except Exception: return "synth ?"

def latest_gps():
    """Most recent GPS fix (lat,lon,speed_kn) from today's roadscout log, or blanks."""
    try:
        files = sorted(glob.glob(os.path.join(GPSD, "roadscout_*.csv")))
        if not files: return ("","","")
        # read last ~4KB and scan upward for a row with a real lat
        with open(files[-1], "rb") as f:
            f.seek(0, 2); sz = f.tell(); f.seek(max(0, sz-4096))
            tail = f.read().decode(errors="ignore").splitlines()
        for line in reversed(tail):
            p = line.split(",")
            if len(p) >= 8 and p[4] and p[5] and p[1] not in ("ERR","0"):
                return (p[4], p[5], p[7])
    except Exception: pass
    return ("","","")

def cap_frame(o, label):
    path = os.path.join(DATA, "frames_%s_%s.csv" % (label, day()))
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new: f.write(",".join(FRAME_COLS) + "\n")
        f.write(",".join(str(x) for x in [ts(), label, o.get("t",""), o.get("band",""), o.get("lock",""),
            o.get("synth",""), o.get("rssi_v",""), o.get("rssi_max_v",""), o.get("rssi_pulses",""),
            o.get("laser_v",""), o.get("laser_max_v",""), o.get("af_v",""), o.get("vtune_v",""),
            o.get("alert",""), o.get("src",""), o.get("class","")]) + "\n")

def drive_row(label, enc, end_event):
    """Write one encounter row to the drive log when an alert ends."""
    path = os.path.join(LOG, "drive_%s_%s.csv" % (label, day()))
    new = not os.path.exists(path)
    band  = enc.get("band") or end_event.get("band","?")
    synth = enc.get("synth","")
    peak  = end_event.get("peak_v", enc.get("rmax",""))
    dur   = end_event.get("dur_ms")
    dur_s = ("%.1f" % (dur/1000.0)) if isinstance(dur,(int,float)) else ""
    lat, lon, spd = enc.get("gps", ("","",""))
    with open(path, "a") as f:
        if new: f.write(",".join(DRIVE_COLS) + "\n")
        f.write(",".join(str(x) for x in [enc.get("start_ts",ts()), ts(), dur_s, band,
            freq_label(band, synth), synth, peak, enc.get("rmax",""),
            enc.get("cls",""), enc.get("src",""), lat, lon, spd]) + "\n")
    logline("drive_%s_%s.csv" % (label, day()), "") if False else None
    return path

# ---------------------------------------------------------------- bridge to the deck (deckd pulls /status once a second)
BRIDGE_PORT = int(os.environ.get("RADAR_BRIDGE_PORT", "8097"))
MUTEFILE = os.path.join(DATA, ".muted")
BAND_GHZ = {"X": 10.525, "K": 24.15, "Ka": 34.7, "Ku": 13.45}          # centre of each band for the display; laser has none
SPAN_V = 1.5                                                            # RSSI volts over the learned floor that count as 100 %
# The bar is for the eye; the Nano decides alerts with its own CFAR threshold (kSigma, `sens` on its console; radar_tune.py), so
# showing 0 % while quiet takes nothing away from weak, distant signals - they still raise alert_start when they clear that threshold.
bridge = {"frame": None, "event": None, "at": 0.0, "frames": 0, "alerts": 0, "day": day(), "floor": {}, "port": None, "events": []}
bridge_lock = threading.Lock()
cap_label = None; drive_label = None

def bridge_frame(o):
    """one JSON frame from the Nano -> remembered for /status, with a per-band RSSI floor learned while quiet"""
    with bridge_lock:
        if bridge["day"] != day(): bridge["day"] = day(); bridge["alerts"] = 0
        b = str(o.get("band") or "untuned")
        try: rv = float(o.get("rssi_v", 0))
        except Exception: rv = 0.0
        try: rm = float(o.get("rssi_max_v", rv))
        except Exception: rm = rv
        if not o.get("alert"):                                           # the floor is the quiet burst PEAK (noise), so background reads 0 %
            f = bridge["floor"].get(b); bridge["floor"][b] = rm if f is None else f + 0.02 * (rm - f)
        elif b not in bridge["floor"]: bridge["floor"][b] = rm
        bridge["frame"] = o; bridge["at"] = time.time(); bridge["frames"] += 1
    if o.get("alert"): audio["band"] = disp_band(b, str(o.get("src") or ""))              # the band can firm up during an encounter

def bridge_event(o):
    with bridge_lock:
        if o.get("event") == "alert_start": bridge["alerts"] += 1
        bridge["event"] = o; bridge["events"].append({"utc": ts(), **o}); del bridge["events"][:-30]
    if o.get("event") == "alert_start": audio_start(disp_band(str(o.get("band") or ""), str(o.get("src") or "")))
    elif o.get("event") == "alert_end": audio_stop()

def bridge_status():
    """the picture deckd expects (band / freq / strength / direction / alert / mode / muted) plus the raw detail"""
    with bridge_lock:
        o = bridge["frame"] or {}; age = time.time() - bridge["at"] if bridge["at"] else None
        floor = bridge["floor"].get(str(o.get("band") or "untuned"))
        frames, alerts, ev, port = bridge["frames"], bridge["alerts"], bridge["event"], bridge["port"]
    band_raw = str(o.get("band") or ""); src = str(o.get("src") or ""); cls = str(o.get("class") or "")
    alerting = bool(o.get("alert")) and age is not None and age < 10
    band = "Laser" if (alerting and src == "laser") else band_raw if band_raw in BAND_GHZ else "?" if band_raw else ""
    try: rmax = float(o.get("rssi_max_v", 0))
    except Exception: rmax = 0.0
    if alerting and src == "laser": strength = 100
    elif floor is None: strength = 0
    else: strength = int(max(0.0, min(100.0, (rmax - floor) / SPAN_V * 100)))
    if not alerting: strength = min(strength, 34)                      # quiet frames never reach the amber / red segments
    if not alerting and strength < 3: strength = 0                       # noise jitter around the floor is not signal
    label = "laser" if band == "Laser" else ("%s band" % band) if band in BAND_GHZ else "untuned RF"
    alert = ("%s%s%s" % ("SIM " if o.get("sim") else "", label, "" if (not cls or cls in label) else " " + cls)).strip() if alerting else ""
    try: muted = open(MUTEFILE).read().strip() == "1"
    except Exception: muted = False
    mode = "sim" if o.get("sim") else "untuned" if band_raw == "untuned" else "locked" if o.get("lock") else "unlocked"
    return {"ok": age is not None and age < 10, "band": band, "freq": BAND_GHZ.get(band), "strength": strength, "strength_pct": strength, "direction": "",
            "alert": alert, "mode": mode, "muted": muted, "age_s": round(age, 1) if age is not None else None,
            "band_raw": band_raw, "synth_mhz": o.get("synth"), "lock": o.get("lock"), "rssi_v": o.get("rssi_v"), "rssi_max_v": o.get("rssi_max_v"),
            "rssi_pulses": o.get("rssi_pulses"), "laser_v": o.get("laser_v"), "laser_max_v": o.get("laser_max_v"), "floor_v": round(floor, 3) if floor is not None else None,
            "class": cls, "src": src, "sim": bool(o.get("sim")), "frames": frames, "alerts_today": alerts, "last_event": ev, "port": port,
            "capture": cap_label, "drive": drive_label, "volume": volume_get(), "relay": dict(relay)}


# ---------------------------------------------------------------- alert audio on the Codec Zero speaker (aplay, software gain)
VOLFILE = os.path.join(DATA, ".volume")
TONES = {"X": (660, 150, 150), "K": (880, 120, 120), "Ka": (1320, 80, 80), "Ku": (760, 150, 150), "Laser": (1760, 600, 60), "?": (740, 200, 300)}
audio = {"thread": None, "stop": threading.Event(), "band": "?"}

def volume_get():
    try: return max(0, min(100, int(open(VOLFILE).read().strip())))
    except Exception: return 60

MIXER = os.environ.get("RADAR_MIXER", "Lineout")                      # the Codec Zero's output control (card 2, see pi/setup-audio.sh)
MIXER_CARD = os.environ.get("RADAR_MIXER_CARD", "2")
MIXER_FLOOR = 40                                                         # 0 % on the deck = this mixer %, so "quiet" is still audible

def volume_apply(v):
    """the deck's 0-100 -> the mixer (40..100 %), so one level covers everything the Pi plays"""
    pct = MIXER_FLOOR + (100 - MIXER_FLOOR) * max(0, min(100, int(v))) // 100
    for args in (["amixer", "-q", "-c", MIXER_CARD, "sset", MIXER, "%d%%" % pct], ["amixer", "-q", "sset", "Master", "%d%%" % pct]):
        try:
            if subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode == 0: return True
        except Exception: pass
    return False

def volume_set(v):
    v = max(0, min(100, int(v)))
    with open(VOLFILE, "w") as f: f.write(str(v))
    volume_apply(v)
    return v

play_lock = threading.Lock()
def play_bytes(wav):
    """speech from deckd: one clip at a time, through the same mixer as the alert tones"""
    path = os.path.join(DATA, "play_%d.wav" % (threading.get_ident() % 4))
    with open(path, "wb") as f: f.write(wav)
    with play_lock: return play_file(path)

def is_muted():
    try: return open(MUTEFILE).read().strip() == "1"
    except Exception: return False

def disp_band(band_raw, src=""):
    return "Laser" if src == "laser" else band_raw if band_raw in BAND_GHZ else "?"

def tone_file(band, vol):
    """a 1.5 s WAV of the band's beep pattern at this volume (software gain, so other audio is untouched); cached on disk"""
    import wave, math, struct
    f, on, off = TONES.get(band, TONES["?"]); path = os.path.join(DATA, "tones", "%s_%d.wav" % (band.replace("?", "untuned"), vol))
    if os.path.exists(path): return path
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rate = 22050; amp = 32000 * (vol / 100.0) ** 1.6; total = int(rate * 1.5); period = on + off; out = bytearray()
    for i in range(total):
        t_ms = (i * 1000 // rate) % period
        env = 0.0 if t_ms >= on else 0.5 if (t_ms < 8 or t_ms > on - 8) else 1.0          # soft edges, no clicks
        out += struct.pack("<h", int(amp * env * math.sin(2 * math.pi * f * i / rate)))
    with wave.open(path, "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(out))
    return path

def wav_seconds(path):
    try:
        import wave
        with wave.open(path, "rb") as w: return w.getnframes() / float(w.getframerate() or 1)
    except Exception: return 5.0

def play_file(path):
    limit = wav_seconds(path) + 8                                        # a 40 s reply plays to the end; a wedged player still dies
    for cmd in (["aplay", "-q", path], ["pw-play", path]):
        try:
            if subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=limit).returncode == 0: return True
        except Exception: pass
    return False

def audio_loop():
    t0 = time.time()
    while not audio["stop"].is_set() and time.time() - t0 < 90:                            # never beeps for more than 90 s on one alert
        if is_muted() or volume_get() == 0: time.sleep(0.3); continue
        play_file(tone_file(audio["band"], 100))                                                  # the mixer sets the level
    audio["thread"] = None

def audio_start(band):
    audio["band"] = band
    if audio["thread"] is None or not audio["thread"].is_alive():
        audio["stop"] = threading.Event(); audio["thread"] = threading.Thread(target=audio_loop, daemon=True); audio["thread"].start()

def audio_stop(): audio["stop"].set()

def audio_test(band="Ka", seconds=2.0):
    def run():
        t0 = time.time()
        while time.time() - t0 < seconds and not is_muted(): play_file(tone_file(band, 100))
    threading.Thread(target=run, daemon=True).start()

class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path.startswith("/status"): st = bridge_status(); return self._send(200 if st["ok"] else 503, st)
        if self.path.startswith("/events"):
            with bridge_lock: return self._send(200, {"events": list(bridge["events"])})
        if self.path.startswith("/volume"): return self._send(200, {"volume": volume_get(), "muted": is_muted()})
        self._send(404, {"error": "GET /status, GET /events, GET/POST /volume, POST /mute, POST /test"})
    def do_POST(self):
        if self.path.startswith("/mute"):
            n = int(self.headers.get("Content-Length") or 0)
            try: muted = bool(json.loads(self.rfile.read(n) or b"{}").get("muted"))
            except ValueError: muted = False
            with open(MUTEFILE, "w") as f: f.write("1" if muted else "0")
            logline("ingest.log", "%s bridge: %s" % (ts(), "muted" if muted else "unmuted")); return self._send(200, {"muted": muted})
        if self.path.startswith("/volume"):
            n = int(self.headers.get("Content-Length") or 0)
            try: body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError: body = {}
            v = volume_set(body["volume"]) if "volume" in body else volume_set(volume_get() + int(body.get("delta") or 0))
            logline("ingest.log", "%s bridge: volume %d" % (ts(), v)); audio_test(audio["band"] if audio["thread"] else "K", 0.6)
            return self._send(200, {"volume": v, "muted": is_muted()})
        if self.path.startswith("/test"):
            n = int(self.headers.get("Content-Length") or 0)
            try: band = str(json.loads(self.rfile.read(n) or b"{}").get("band") or "Ka")
            except ValueError: band = "Ka"
            audio_test(band if band in TONES else "Ka", 2.0); return self._send(200, {"test": band, "volume": volume_get(), "muted": is_muted()})
        if self.path.startswith("/play"):
            n = int(self.headers.get("Content-Length") or 0)
            if n < 44 or n > 20_000_000: return self._send(400, {"error": "a WAV body is required"})
            wav = self.rfile.read(n)
            if wav[:4] != b"RIFF": return self._send(400, {"error": "not a WAV"})
            ok = play_bytes(wav); return self._send(200 if ok else 500, {"played": ok, "bytes": n, "volume": volume_get()})
        self._send(404, {})

def bridge_serve():
    while True:
        try: ThreadingHTTPServer(("0.0.0.0", BRIDGE_PORT), BridgeHandler).serve_forever()
        except Exception as e: logline("ingest.log", "%s bridge port %d: %s" % (ts(), BRIDGE_PORT, e)); time.sleep(10)


# ---------------------------------------------------------------- deck relay: the GIGA reaches deckd through this Pi when they are on
# different networks (the phone hotspot carries the home network's name, so at home the boards can split between the two access
# points; broadcasts cross between them, unicast does not). The GIGA's "DECK?" probe is answered with THIS Pi's address when deckd's
# own beacon comes from outside this Pi's subnet, and its two TCP ports are piped to deckd over Tailscale. Idle when deckd is local.
DECKD_TS = os.environ.get("DECKD_TS", "100.124.191.33")                   # the UNO Q on the tailnet
RELAY_PORTS = (47801, 47802)
relay = {"beacon_from": "", "beacon_at": 0.0, "answered": 0, "pipes": 0, "last": ""}

def _same_subnet(ip):
    try:
        mine = subprocess.run(["ip", "-4", "-o", "addr", "show", "wlan0"], capture_output=True, text=True, timeout=3).stdout.split()[3]
        import ipaddress; return ipaddress.ip_address(ip) in ipaddress.ip_network(mine, strict=False)
    except Exception: return True

def _deckd_reachable():
    try:
        s = socket.create_connection((DECKD_TS, RELAY_PORTS[0]), timeout=3); s.close(); return True
    except OSError: return False

def relay_udp():
    import socket as _s
    srv = _s.socket(_s.AF_INET, _s.SOCK_DGRAM); srv.setsockopt(_s.SOL_SOCKET, _s.SO_REUSEADDR, 1); srv.bind(("0.0.0.0", 47800))
    while True:
        try:
            data, addr = srv.recvfrom(64)
            if data.startswith(b"DECKD"): relay["beacon_from"] = addr[0]; relay["beacon_at"] = time.time(); continue
            if not data.startswith(b"DECK?") or addr[0] == my_ip(): continue
            local_deckd = relay["beacon_from"] and time.time() - relay["beacon_at"] < 5 and _same_subnet(relay["beacon_from"])
            if local_deckd or not _deckd_reachable(): continue
            srv.sendto(b"DECKD,%d,%d" % RELAY_PORTS, addr); relay["answered"] += 1; relay["last"] = "%s %s" % (ts(), addr[0])
        except Exception as e: logline("ingest.log", "%s relay udp: %s" % (ts(), e)); time.sleep(2)

def my_ip():
    try: return subprocess.run(["ip", "-4", "-o", "addr", "show", "wlan0"], capture_output=True, text=True, timeout=3).stdout.split()[3].split("/")[0]
    except Exception: return ""

def _pipe(a, b):
    try:
        while True:
            d = a.recv(65536)
            if not d: break
            b.sendall(d)
    except OSError: pass
    finally:
        for x in (a, b):
            try: x.shutdown(socket.SHUT_RDWR)
            except OSError: pass

def relay_tcp(port):
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); srv.bind(("0.0.0.0", port)); srv.listen(2)
    while True:
        c, addr = srv.accept()
        try:
            up = socket.create_connection((DECKD_TS, port), timeout=5)
            for s_ in (c, up): s_.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            relay["pipes"] += 1; logline("ingest.log", "%s relay: %s -> deckd:%d" % (ts(), addr[0], port))
            threading.Thread(target=_pipe, args=(c, up), daemon=True).start(); threading.Thread(target=_pipe, args=(up, c), daemon=True).start()
        except OSError as e:
            logline("ingest.log", "%s relay: deckd unreachable for %s (%s)" % (ts(), addr[0], e)); c.close()

import socket
threading.Thread(target=relay_udp, daemon=True).start()
for _p in RELAY_PORTS: threading.Thread(target=relay_tcp, args=(_p,), daemon=True).start()
threading.Thread(target=bridge_serve, daemon=True).start()
volume_apply(volume_get())                                                # the saved level survives a reboot
logline("ingest.log", "%s ingest+relay+capture+drive+bridge start (bridge on :%d)" % (ts(), BRIDGE_PORT))
last_status = 0; last_relay = 0; last_flagchk = 0
cap_label = None; drive_label = None; giga = None
enc = None   # open alert encounter while a drive is active
while True:
    try:
        port = find_port("Nano ESP32")
        if not port: time.sleep(3); continue
        subprocess.run(["stty", "-F", port, "115200", "raw", "-echo"], stderr=subprocess.DEVNULL)
        logline("ingest.log", "%s reading %s" % (ts(), port))
        with bridge_lock: bridge["port"] = port
        with open(port, "r", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line.startswith("{"): continue
                try: o = json.loads(line)
                except Exception: continue
                now = time.time()
                # refresh capture + drive labels every 2 s
                if now - last_flagchk >= 2.0:
                    last_flagchk = now
                    try:
                        with open(CAPFILE) as cf: cap_label = cf.read().strip() or None
                    except Exception: cap_label = None
                    try:
                        with open(DRIVEFILE) as df: drive_label = df.read().strip() or None
                    except Exception: drive_label = None
                if "event" in o:
                    bridge_event(o)
                    logline("events_%s.log" % day(), "%s %s" % (ts(), json.dumps(o)))
                    ev = o.get("event")
                    if drive_label and ev == "alert_start":
                        enc = {"start_ts": ts(), "band": o.get("band",""), "cls": o.get("class",""),
                               "src": o.get("src",""), "synth": "", "rmax": 0.0,
                               "gps": latest_gps()}
                    elif ev == "alert_end":
                        if drive_label and enc is not None:
                            p = drive_row(drive_label, enc, o)
                            logline("ingest.log", "%s drive encounter -> %s" % (ts(), os.path.basename(p)))
                        enc = None
                elif "band" in o:
                    bridge_frame(o)
                    if cap_label: cap_frame(o, cap_label)                 # full-frame dataset
                    # track strongest slot (freq) during an open drive encounter
                    if enc is not None and o.get("alert"):
                        try: rm = float(o.get("rssi_max_v", 0))
                        except Exception: rm = 0.0
                        if rm >= enc["rmax"]:
                            enc["rmax"] = rm; enc["synth"] = o.get("synth","")
                            if o.get("band"): enc["band"] = o.get("band")
                            if o.get("class"): enc["cls"] = o.get("class")
                    if o.get("alert"):
                        logline("alerts_%s.csv" % day(), "%s,%s" % (ts(), line))
                    elif now - last_status >= 15:
                        last_status = now
                        logline("status_%s.log" % day(), "%s lock=%s rssi=%.3f band=%s cap=%s drive=%s" %
                                (ts(), o.get("lock"), float(o.get("rssi_v", 0)), o.get("band", ""),
                                 cap_label or "-", drive_label or "-"))
                    if now - last_relay >= 0.3:
                        last_relay = now
                        if giga is None:
                            gp = find_port("Arduino Giga")
                            if gp:
                                try:
                                    subprocess.run(["stty","-F",gp,"115200","raw","-echo"], stderr=subprocess.DEVNULL)
                                    giga = open(gp, "w")
                                except Exception: giga = None
                        if giga:
                            try:
                                giga.write("RADAR %s %.0f %.3f %d %d %s %s\n" % (
                                    o.get("band","?"), float(o.get("synth",0)), float(o.get("rssi_v",0)),
                                    int(o.get("alert",0)), int(o.get("lock",0)), o.get("src","-"), o.get("class","clear")))
                                giga.flush()
                            except Exception:
                                try: giga.close()
                                except Exception: pass
                                giga = None
    except Exception as e:
        logline("ingest.log", "%s reopen %s" % (ts(), type(e).__name__))
        try:
            if giga: giga.close()
        except Exception: pass
        giga = None; enc = None; time.sleep(3)
