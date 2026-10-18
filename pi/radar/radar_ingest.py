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
#   - UDP: the same JSON frames arrive on UDP :5005 when the Nano is on WiFi (its `udp 255.255.255.255 5005` + `wifi on`), so the
#     detector can live at the windshield, away from the deck; the serial cable is the fallback. Whichever spoke last wins.
#   - LABELS: POST /label {"verdict": "false"|"true", "note"?} marks the most recent alert (the open encounter, else the last one)
#     and appends features + verdict to ~/radar_data/labels.jsonl - the training set for telling false alerts from real ones
#     (radar_dataset.py joins it with the frames). GET /labels lists them.
#   - FRONT: GET /front is the GIGA's STATS + RADAR pages as a web page for the Pi's own 7" screen (chromium kiosk); it reads
#     /front/state (deckd's stats pages and radar view, fetched here with the deck token the Pi reads over USB - the screen
#     never sees the token) and sends its buttons to /front/action.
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
bridge = {"frame": None, "event": None, "at": 0.0, "frames": 0, "alerts": 0, "day": day(), "floor": {}, "port": None, "events": [], "udp_from": None, "udp_at": 0.0,
          "serial_at": 0.0, "stamps": [], "hb": None, "hb_at": 0.0, "boot": None, "boot_at": 0.0, "wifi": None, "diag": None, "diag_at": 0.0, "cmd_log": []}

def note_transport(via):
    """which link delivered the latest frame, and a rate (frames per minute over the last 60 s)"""
    now = time.time()
    if via == "udp": bridge["udp_at"] = now
    else: bridge["serial_at"] = now
    st = bridge["stamps"]; st.append(now); del st[:-600]
    while st and now - st[0] > 60: st.pop(0)

def note_diag_event(o):
    """heartbeats, boots, wifi events and diag answers from Rad, on either link"""
    now = time.time()
    if o.get("diag"): bridge["diag"] = o; bridge["diag_at"] = now; return True
    ev = o.get("event")
    if ev == "hb": bridge["hb"] = o; bridge["hb_at"] = now; return True
    if ev == "boot": bridge["boot"] = o; bridge["boot_at"] = now
    if ev == "wifi": bridge["wifi"] = o
    return False

def rad_diag():
    """everything the deck knows about Rad: link, freshness, rate, its own diag answer, heartbeat, boot, and a verdict"""
    now = time.time(); age = now - bridge["at"] if bridge["at"] else None
    udp_age = now - bridge["udp_at"] if bridge["udp_at"] else None; ser_age = now - bridge["serial_at"] if bridge["serial_at"] else None
    hb_age = now - bridge["hb_at"] if bridge["hb_at"] else None; link = "udp" if (udp_age is not None and (ser_age is None or udp_age < ser_age)) else ("serial" if ser_age is not None else "none")
    rate = len([t for t in bridge["stamps"] if now - t <= 60])
    if age is None: verdict, why = "never seen", "no frame has arrived on serial or UDP since the bridge started"
    elif age < 10: verdict, why = "scanning", "frames arriving over %s, %d per minute" % (link, rate)
    elif hb_age is not None and hb_age < 45: verdict, why = "alive, not scanning", "heartbeats arrive but no frames: the detector loop is stalled or json output is off (`json`)"
    elif age < 120: verdict, why = "silent", "no frames for %.0f s: WiFi dropped, serial unplugged, or Rad is rebooting" % age
    else: verdict, why = "off or unreachable", "no frames or heartbeats for %.0f s: Rad is powered off, out of WiFi range, or asleep" % age
    d = bridge["diag"] or {}
    return {"verdict": verdict, "why": why, "link": link, "frame_age_s": round(age, 1) if age is not None else None, "udp_age_s": round(udp_age, 1) if udp_age is not None else None,
            "serial_age_s": round(ser_age, 1) if ser_age is not None else None, "serial_port": bridge["port"] if ser_age is not None and ser_age < 30 else None,
            "udp_from": bridge["udp_from"], "frames_per_min": rate, "frames_total": bridge["frames"], "heartbeat": bridge["hb"], "heartbeat_age_s": round(hb_age, 1) if hb_age is not None else None,
            "boot": bridge["boot"], "boot_age_s": round(now - bridge["boot_at"], 1) if bridge["boot_at"] else None, "wifi_event": bridge["wifi"],
            "diag": d, "diag_age_s": round(now - bridge["diag_at"], 1) if bridge["diag_at"] else None, "last_frame": bridge["frame"], "floor": dict(bridge["floor"]),
            "cmd_log": bridge["cmd_log"][-10:], "alerts_today": bridge["alerts"], "last_event": bridge["event"]}

def rad_send(cmd):
    """a console line to Rad: over serial when its port is open here, else over UDP to the address its frames come from"""
    cmd = str(cmd).strip()[:180]
    if not cmd: return {"error": "empty"}
    sent = None
    if bridge["port"] and bridge["serial_at"] and time.time() - bridge["serial_at"] < 30:
        try:
            with open(bridge["port"], "w") as w: w.write(cmd + "\n")
            sent = "serial"
        except OSError as e: sent = None
    if sent is None and bridge["udp_from"]:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.sendto((cmd + "\n").encode(), (bridge["udp_from"], 5005)); s.close(); sent = "udp"
        except OSError: sent = None
    bridge["cmd_log"].append({"t": ts(), "cmd": cmd, "via": sent}); del bridge["cmd_log"][:-50]
    logline("ingest.log", "%s rad cmd via %s: %s" % (ts(), sent, cmd))
    return {"ok": sent is not None, "via": sent, "cmd": cmd} if sent else {"ok": False, "error": "Rad is not reachable on serial or UDP"}

def deck_net_mode():
    try: return open("/run/deck-net/mode").read().strip()
    except OSError: return ""
bridge_lock = threading.Lock()
cap_label = None; drive_label = None

LABELS = os.path.join(DATA, "labels.jsonl")
last_alert = {"start": None, "end": None, "peak": None, "frames": 0, "band": "", "synth": None, "src": "", "cls": "", "gps": None, "open": False}

def note_alert_frame(o):
    """keep the strongest frame of the alert that is running or just ended, so a label can carry its features"""
    if not o.get("alert"): return
    try: rm = float(o.get("rssi_max_v", 0))
    except Exception: rm = 0.0
    if not last_alert["open"]:
        last_alert.update({"start": time.time(), "end": None, "peak": o, "frames": 0, "band": str(o.get("band") or ""), "synth": o.get("synth"), "src": str(o.get("src") or ""), "cls": str(o.get("class") or ""), "gps": latest_gps(), "open": True})
    last_alert["frames"] += 1
    try:
        if rm >= float((last_alert["peak"] or {}).get("rssi_max_v", 0)): last_alert["peak"] = o; last_alert["band"] = str(o.get("band") or last_alert["band"]); last_alert["synth"] = o.get("synth", last_alert["synth"])
    except Exception: pass

def label_alert(verdict, note=""):
    if not last_alert["start"]: return {"error": "no alert to label yet"}
    row = {"t": time.time(), "verdict": verdict, "note": str(note or "")[:200], "alert_start": last_alert["start"], "alert_end": last_alert["end"],
           "dur_s": round((last_alert["end"] or time.time()) - last_alert["start"], 1), "band": last_alert["band"], "synth_mhz": last_alert["synth"],
           "src": last_alert["src"], "class": last_alert["cls"], "frames": last_alert["frames"], "peak": last_alert["peak"], "gps": last_alert["gps"],
           "floor_v": bridge["floor"].get(last_alert["band"] or "untuned"), "volume": volume_get(), "muted": is_muted()}
    with open(LABELS, "a") as f: f.write(json.dumps(row) + "\n")
    logline("ingest.log", "%s label: %s alert %s (%s)" % (ts(), verdict, last_alert["band"] or "?", note[:60]))
    return {"ok": True, "verdict": verdict, "band": last_alert["band"], "labels": sum(1 for _ in open(LABELS))}

def udp_frames():
    """the Nano's frames over WiFi (port 5005): fed into the same path as the serial ones"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0", 5005))
    while True:
        try:
            data, addr = s.recvfrom(2048); line = data.decode(errors="ignore").strip()
            if not line.startswith("{"): continue
            o = json.loads(line); bridge["udp_from"] = addr[0]
            if note_diag_event(o): continue
            if "event" in o: bridge_event(o); logline("events_%s.log" % day(), "%s %s" % (ts(), json.dumps(o)))
            elif "band" in o:
                note_transport("udp"); bridge_frame(o); note_alert_frame(o)
                if o.get("alert"): logline("alerts_%s.csv" % day(), "%s,%s" % (ts(), line))
        except Exception as e: logline("ingest.log", "%s udp frames: %s" % (ts(), e)); time.sleep(1)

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
    if o.get("event") == "alert_end" and last_alert["open"]: last_alert["end"] = time.time(); last_alert["open"] = False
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
    band = "Laser" if (alerting and src == "laser") else "Lidar" if (alerting and src == "lidar") else band_raw if band_raw in BAND_GHZ else "?" if band_raw else ""
    try: rmax = float(o.get("rssi_max_v", 0))
    except Exception: rmax = 0.0
    if alerting and src in ("laser", "lidar"): strength = 100
    elif floor is None: strength = 0
    else: strength = int(max(0.0, min(100.0, (rmax - floor) / SPAN_V * 100)))
    if not alerting: strength = min(strength, 34)                      # quiet frames never reach the amber / red segments
    if not alerting and strength < 3: strength = 0                       # noise jitter around the floor is not signal
    label = "laser" if band == "Laser" else "lidar" if band == "Lidar" else ("%s band" % band) if band in BAND_GHZ else "untuned RF"
    alert = ("%s%s%s" % ("SIM " if o.get("sim") else "", label, "" if (not cls or cls in label) else " " + cls)).strip() if alerting else ""
    try: muted = open(MUTEFILE).read().strip() == "1"
    except Exception: muted = False
    mode = "sim" if o.get("sim") else "untuned" if band_raw == "untuned" else "locked" if o.get("lock") else "unlocked"
    return {"ok": age is not None and age < 10, "band": band, "freq": BAND_GHZ.get(band), "strength": strength, "strength_pct": strength, "direction": "",
            "alert": alert, "mode": mode, "muted": muted, "age_s": round(age, 1) if age is not None else None,
            "band_raw": band_raw, "synth_mhz": o.get("synth"), "lock": o.get("lock"), "rssi_v": o.get("rssi_v"), "rssi_max_v": o.get("rssi_max_v"),
            "rssi_pulses": o.get("rssi_pulses"), "laser_v": o.get("laser_v"), "laser_max_v": o.get("laser_max_v"), "laser_pulses": o.get("laser_pulses"), "laser_duty": o.get("laser_duty"), "laser_blind": o.get("laser_blind"), "floor_v": round(floor, 3) if floor is not None else None,
            "class": cls, "src": src, "sim": bool(o.get("sim")), "frames": frames, "alerts_today": alerts, "last_event": ev, "port": port,
            "capture": cap_label, "drive": drive_label, "volume": volume_get(), "relay": dict(relay),
            "udp_from": bridge.get("udp_from"), "udp_age_s": round(time.time() - bridge["udp_at"], 1) if bridge.get("udp_at") else None,
            "link": rad_diag()["link"], "verdict": rad_diag()["verdict"],
            "labels": (sum(1 for _ in open(LABELS)) if os.path.exists(LABELS) else 0), "deck_net": deck_net_mode()}


# ---------------------------------------------------------------- alert audio on the Codec Zero speaker (aplay, software gain)
VOLFILE = os.path.join(DATA, ".volume")
TONES = {"X": (660, 150, 150), "K": (880, 120, 120), "Ka": (1320, 80, 80), "Ku": (760, 150, 150), "Laser": (1760, 600, 60), "Lidar": (1180, 200, 150), "?": (740, 200, 300)}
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
    return "Laser" if src == "laser" else "Lidar" if src == "lidar" else band_raw if band_raw in BAND_GHZ else "?"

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

_tok = {"v": "", "t": 0.0}
def deck_token():
    """deckd's api token: ~/.config/deckd/api.token on this Pi, else read from the UNO Q over the USB cable (never written anywhere else)"""
    if _tok["v"] and time.time() - _tok["t"] < 3600: return _tok["v"]
    try: v = open(os.path.expanduser("~/.config/deckd/api.token")).read().strip()
    except OSError: v = ""
    if not v:
        try: v = subprocess.run(["adb", "shell", "python3 -c \"import yaml;print(yaml.safe_load(open('/home/arduino/.config/deckd/config.yaml')).get('api',{}).get('token') or '')\""], capture_output=True, text=True, timeout=15).stdout.strip()
        except Exception: v = ""
    _tok.update({"v": v, "t": time.time()}); return v

def deckd_base():
    """where deckd answers from here: the USB forward first (works on any network), then Tailscale, then the LAN name"""
    for base in ("http://127.0.0.1:18080", "http://%s:8080" % DECKD_TS, "http://pansie:8080"):
        if base.startswith("http://127.0.0.1"): subprocess.run(["adb", "forward", "tcp:18080", "tcp:8080"], capture_output=True, timeout=10)
        try:
            urllib.request.urlopen(base + "/", timeout=2).read(16); return base
        except Exception: continue
    return ""

import urllib.request
def deckd_get(path):
    base = deckd_base()
    if not base: return None
    req = urllib.request.Request(base + path, headers={"X-Deck-Token": deck_token()})
    with urllib.request.urlopen(req, timeout=5) as r: return json.loads(r.read())

def front_state():
    try:
        s = deckd_get("/state")
        if s is None: return {"ok": False, "error": "deckd unreachable", "pages": [], "radar": bridge_status(), "deck_net": deck_net_mode()}
        return {"ok": True, "pages": (s.get("stats") or {}).get("pages") or [], "radar": s.get("radar_view") or {}, "links": s.get("links"), "deck_net": deck_net_mode(), "t": time.time()}
    except Exception as e: return {"ok": False, "error": str(e)[:80], "pages": [], "radar": bridge_status(), "deck_net": deck_net_mode()}

def front_action(verb):
    """the RADAR buttons from the Pi's own screen: the same verbs the GIGA sends, handled here directly"""
    if verb in ("VOLUP", "VOLDN"): v = volume_set(volume_get() + (10 if verb == "VOLUP" else -10)); audio_test("K", 0.6); return {"ok": True, "message": "volume %d%%" % v}
    if verb == "MUTE":
        m = not is_muted(); open(MUTEFILE, "w").write("1" if m else "0"); return {"ok": True, "message": "muted" if m else "unmuted"}
    if verb == "TEST": audio_test("Ka", 2.0); return {"ok": True, "message": "test tone"}
    if verb == "FALSE": r = label_alert("false", "from the Pi screen"); return {"ok": r.get("ok", False), "message": "marked false (%s)" % r.get("labels", 0) if r.get("ok") else r.get("error")}
    if verb == "CLEAR":
        with bridge_lock: bridge["events"].clear()
        return {"ok": True, "message": "history cleared here (deckd keeps its own)"}
    return {"ok": False, "error": "unknown verb " + verb}

class BridgeHandler(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, obj):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.send_header("Access-Control-Allow-Origin", "*"); self.end_headers(); self.wfile.write(b)
    def do_OPTIONS(self):                                                # the window (:8130) and the GIGA front send JSON POSTs cross-origin: answer the preflight
        self.send_response(204); self.send_header("Access-Control-Allow-Origin", "*"); self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type"); self.send_header("Access-Control-Max-Age", "600"); self.end_headers()

    def do_GET(self):
        if self.path.startswith("/status"): st = bridge_status(); return self._send(200 if st["ok"] else 503, st)
        if self.path.startswith("/events"):
            with bridge_lock: return self._send(200, {"events": list(bridge["events"])})
        if self.path.startswith("/volume"): return self._send(200, {"volume": volume_get(), "muted": is_muted()})
        if self.path.startswith("/labels"):
            rows = [json.loads(l) for l in open(LABELS)] if os.path.exists(LABELS) else []
            return self._send(200, {"labels": [{k: r.get(k) for k in ("t", "verdict", "note", "band", "dur_s", "src", "class")} for r in rows[-50:]], "count": len(rows)})
        if self.path == "/front" or self.path == "/front/":
            try: body = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "deck_front.html"), "rb").read()
            except OSError: return self._send(404, {"error": "deck_front.html missing beside radar_ingest.py"})
            self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
        if self.path.startswith("/front/state"): return self._send(200, front_state())
        if self.path.startswith("/diag"): return self._send(200, rad_diag())
        self._send(404, {"error": "GET /status /events /labels /front, GET/POST /volume, POST /mute /test /play /label /front/action"})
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
        if self.path.startswith("/label"):
            n = int(self.headers.get("Content-Length") or 0)
            try: body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError: body = {}
            v = str(body.get("verdict") or "false").lower(); v = "false" if v.startswith("f") else "true"
            r = label_alert(v, body.get("note") or ""); return self._send(200 if r.get("ok") else 400, r)
        if self.path.startswith("/rad/cmd"):
            n = int(self.headers.get("Content-Length") or 0)
            try: body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError: body = {}
            r = rad_send(body.get("cmd") or "")
            if r.get("ok") and str(body.get("cmd") or "").strip() == "diag":          # wait briefly for Rad's answer and hand it back
                t0 = time.time(); was = bridge["diag_at"]
                while time.time() - t0 < 2.5 and bridge["diag_at"] == was: time.sleep(0.1)
                r["diag"] = bridge["diag"] if bridge["diag_at"] != was else None; r["answered"] = bridge["diag_at"] != was
            return self._send(200 if r.get("ok") else 503, r)
        if self.path.startswith("/front/action"):
            n = int(self.headers.get("Content-Length") or 0)
            try: verb = str(json.loads(self.rfile.read(n) or b"{}").get("verb") or "").upper()
            except ValueError: verb = ""
            return self._send(200, front_action(verb))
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

USB_PORTS = {47801: 47811, 47802: 47812}                                 # adb forwards to deckd over the USB cable

def _usb_forward():
    for port, local in USB_PORTS.items(): subprocess.run(["adb", "forward", "tcp:%d" % local, "tcp:%d" % port], capture_output=True, timeout=10)
    subprocess.run(["adb", "reverse", "tcp:%d" % BRIDGE_PORT, "tcp:%d" % BRIDGE_PORT], capture_output=True, timeout=10)   # the UNO Q reaches this bridge at 127.0.0.1:8097

def usb_reverse_keeper():
    """keep the reverse forward alive across cable and adb restarts: deckd's radar source, speech and buttons then need no network"""
    while True:
        try: _usb_forward()
        except Exception: pass
        time.sleep(30)
threading.Thread(target=usb_reverse_keeper, daemon=True).start()

def _deckd_target(port):
    """(host, port) that reaches deckd's port from here: the USB cable first (local and fast - a firmware image through a
    Tailscale DERP relay was too slow for the GIGA's receive timeouts), Tailscale when the cable is not there"""
    try:
        _usb_forward(); s = socket.create_connection(("127.0.0.1", USB_PORTS[port]), timeout=3); s.close(); return ("127.0.0.1", USB_PORTS[port])
    except OSError: pass
    try:
        s = socket.create_connection((DECKD_TS, port), timeout=3); s.close(); return (DECKD_TS, port)
    except OSError: return None

def _deckd_reachable(): return _deckd_target(RELAY_PORTS[0]) is not None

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
            tgt = _deckd_target(port)
            if not tgt: raise OSError("deckd unreachable over Tailscale and USB")
            up = socket.create_connection(tgt, timeout=5)
            for s_ in (c, up): s_.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            relay["pipes"] += 1; logline("ingest.log", "%s relay: %s -> deckd:%d" % (ts(), addr[0], port))
            threading.Thread(target=_pipe, args=(c, up), daemon=True).start(); threading.Thread(target=_pipe, args=(up, c), daemon=True).start()
        except OSError as e:
            logline("ingest.log", "%s relay: deckd unreachable for %s (%s)" % (ts(), addr[0], e)); c.close()

import socket
def bridge_beacon():
    """deckd finds this bridge by address on whatever network both boards share (the Tailscale name fails when Tailscale is
    down in the field): BRIDGE,<port> on UDP 47800, the port deckd already listens to for its own discovery"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    msg = ("BRIDGE,%d" % BRIDGE_PORT).encode()
    while True:
        targets = {"255.255.255.255"}
        try:
            for line in subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=3).stdout.splitlines():
                if " brd " in line: targets.add(line.split(" brd ")[1].split()[0])
        except Exception: pass
        for t in targets:
            try: s.sendto(msg, (t, 47800))
            except OSError: pass
        time.sleep(2.0)
threading.Thread(target=bridge_beacon, daemon=True).start()
threading.Thread(target=relay_udp, daemon=True).start()
for _p in RELAY_PORTS: threading.Thread(target=relay_tcp, args=(_p,), daemon=True).start()
threading.Thread(target=udp_frames, daemon=True).start()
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
                if note_diag_event(o): continue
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
                    note_transport("serial"); bridge_frame(o); note_alert_frame(o)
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
                    # (the old "RADAR ..." relay to the GIGA's serial port is gone: cyberdeck.py owns that port and the RADAR page comes from the bridge)
    except Exception as e:
        logline("ingest.log", "%s reopen %s" % (ts(), type(e).__name__))
        enc = None; time.sleep(3)
