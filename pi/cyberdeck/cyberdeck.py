#!/usr/bin/env python3
"""cyberdeck - the deck's one application, on the Pi 5 (code name "cyberdeck").

Everything hangs off this Pi by USB and is powered by it; this app is the hub for all of it (2026-10-15):

  cyberbuff   the GIGA + display, on USB serial: the front interface. It gets the same pages the window shows (STATS tiles as X lines,
              the RADAR page as Y lines, macro button labels as B lines) and sends back touches, voice audio and its GPS. Its
              keyboard / trackpad reach this Pi as a USB HID device, no software needed.
  deck hub    the UNO Q, on USB (adb): its worker serves the Modulino sensors and the u-blox GPS at 127.0.0.1:18090 (unoq-link keeps
              the forward); its own deckd stays as the secondary road (Tailscale) and keeps the gauge dashboard and the app store.
  Rad         the Nano ESP32 radar detector, wireless: frames reach the radar bridge (radar_ingest.py, :8097, this Pi) over UDP.
  the PC      BIMO's mind (:8121), his voice (Kokoro :8098) and ears (Whisper :8099), reached from THIS Pi over Tailscale - the one
              Tailscale link the deck relies on; the UNO Q's own is the fallback.
  the map     God's Eye View (pi/godseye/, upstream untouched) at 127.0.0.1:4173: the MAP tab frames it, nav.py drives it - the
              deck's GPS on the globe, driving directions spoken through the deck's voice, and the globe's tools offered to the mind.

The window (chromium, :8130) and the GIGA render the same state: `stats.pages` and `radar_view`, built here by the very same
stats.py / radar.py that deckd uses. Actions are the same verbs everywhere (RADAR buttons, VOL, macro buttons).
Run:  python3 cyberdeck.py        config: cyberdeck.yaml beside it (local overrides in ~/.config/cyberdeck/config.yaml)
"""
import base64, collections, glob, json, os, queue, re, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error, wave
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import yaml
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from core import State
from stats import StatsFeed
from nav import Nav, GevClient, DECK_TOOLS, gev_tool_specs, GEV_LAYERS, GEV_STYLES, GEV_MAPS
import screen
from bimo import Bimo
from roadinfo import RoadInfo
from studio import Studio, receive_body
try: import serial
except ImportError: serial = None

VERSION = "0.3"
NAMES = {"pi": "cyberdeck", "giga": "cyberbuff", "unoq": "deck hub", "nano": "Rad"}


def load_config():
    cfg = yaml.safe_load(open(os.path.join(HERE, "cyberdeck.yaml"), encoding="utf-8")) or {}
    p = os.path.expanduser("~/.config/cyberdeck/config.yaml")
    if os.path.exists(p):
        for k, v in (yaml.safe_load(open(p, encoding="utf-8")) or {}).items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict): cfg[k].update(v)
            else: cfg[k] = v
    return cfg


def hmmd_cmd(name):
    """compose a named HMMD command frame (FD FC FB FA | len | cmd | value | 04 03 02 01) -> hex string, or None.
    Read/mode commands are the documented ones; config writes are added in a later pass once confirmed against the sensor's ACK."""
    MODE = {"report": 0x04, "normal": 0x64, "debug": 0x00}
    if name in MODE: cmd, val = b"\x12\x00", b"\x00\x00" + bytes([MODE[name]]) + b"\x00\x00\x00"
    elif name == "read_fw": cmd, val = b"\x00\x00", b""
    elif name == "read_params": cmd, val = b"\x08\x00", b"\x01\x00"        # parameter 0x0100 = maximum distance gate
    else: return None
    body = cmd + val
    return (bytes([0xFD, 0xFC, 0xFB, 0xFA]) + len(body).to_bytes(2, "little") + body + bytes([0x04, 0x03, 0x02, 0x01])).hex().upper()


def http_json(url, body=None, headers=None, timeout=6, raw=False):
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    h = {"Content-Type": "application/octet-stream" if isinstance(body, bytes) else "application/json"}; h.update(headers or {})
    with urllib.request.urlopen(urllib.request.Request(url, data, h), timeout=timeout) as r:
        return r.read() if raw else json.loads(r.read() or b"{}")


# ---------------------------------------------------------------- the GIGA over USB serial (cyberbuff)
class Giga(threading.Thread):
    """the deck line protocol over the GIGA's USB-C (see giga/deck_input/deck_input.ino): the same lines deckd speaks over WiFi"""
    def __init__(self, cfg, state, on_event, on_audio):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state; self.on_event = on_event; self.on_audio = on_audio
        self.ser = None; self.tx = queue.Queue(); self.labels_sent = False; self.stats_sent = False
        self._rec_mode = None; self._rec = bytearray(); self._rate = 16000
        self._snf = None; self._snf_path = ""; self._snf_rx = 0.0; self._snf_n = 0; self._snf_tail = bytearray()   # the SNIFF page's U lines

    @staticmethod
    def _esc(t): return t.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
    def send(self, line): self.tx.put(line)
    def status(self, text): self.send("S," + text[:60])
    def reply(self, text): self.send("R," + self._esc(text[:560]))
    def type_text(self, text):
        text = "".join(c for c in text if c in "\n\t" or 32 <= ord(c) < 127)
        for i in range(0, len(text), 120): self.send("T," + self._esc(text[i:i + 120]))
    def labels(self, buttons):
        for i, b in enumerate(buttons[:12]): self.send("B,%d,%s" % (i, str(b.get("label", ""))[:19]))

    def _sniff(self, data):
        """sniffed UART bytes from cyberbuff's SNIFF page: one file per burst (a new one after 10 s of quiet) under ~/sniff"""
        now = time.time()
        if self._snf is None or now - self._snf_rx > 10:
            try: self._snf and self._snf.close()
            except OSError: pass
            d = os.path.expanduser("~/sniff"); os.makedirs(d, exist_ok=True)
            self._snf_path = os.path.join(d, time.strftime("sniff_%Y%m%d_%H%M%S.bin")); self._snf = open(self._snf_path, "ab"); self._snf_n = 0
        self._snf.write(data); self._snf.flush(); self._snf_rx = now; self._snf_n += len(data)
        self._snf_tail = (self._snf_tail + data)[-8192:]
        self.state.update("sniff", {"file": self._snf_path, "file_bytes": self._snf_n, "rx": now})
    def sniff_tail(self, n=4096):
        t = bytes(self._snf_tail[-n:]).decode("latin1").replace(chr(13), "")
        return "".join(c if (32 <= ord(c) < 127 or c in (chr(10), chr(9))) else "." for c in t)

    def port(self):
        pat = str(self.cfg.get("giga", {}).get("port") or "/dev/serial/by-id/usb-Arduino_Giga_*-if01")
        hits = sorted(glob.glob(pat)); return os.path.realpath(hits[0]) if hits else ""

    def _gps_log(self, g):
        """the Road Scout GPS log the radar analysis reads (~/gps_log/roadscout_YYYYMMDD.csv, one row every 15 s) - written here
        now that this app is the only reader of the GIGA port (the old roadscout_logger.py read the same port and stole its bytes)"""
        now = time.time()
        if now - getattr(self, "_gps_log_t", 0) < 15: return
        self._gps_log_t = now
        try:
            d = os.path.expanduser("~/gps_log"); os.makedirs(d, exist_ok=True)
            path = os.path.join(d, time.strftime("roadscout_%Y%m%d.csv", time.gmtime(now))); new = not os.path.exists(path)
            with open(path, "a") as fh:
                if new: fh.write("utc,fix_quality,sats_used,hdop,lat,lon,alt_m,speed_kn,course,date\n")
                ok = g.get("fix", 0) > 0
                fh.write("%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n" % (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), g.get("fix", 0), g.get("sats", 0), g.get("hdop", ""),
                         "%.6f" % g["lat"] if ok else "", "%.6f" % g["lon"] if ok else "", g.get("alt", "") if ok else "", g.get("knots", "") if ok else "",
                         g.get("course", "") if ok else "", g.get("date", "")))
        except OSError: pass

    def handle(self, line):
        kind, _, rest = line.partition(",")
        rx = self.__dict__.setdefault("_rx", {"t0": time.time()})            # what arrives from the GIGA, by line type (D lines by subtype)
        k = kind + ("," + rest.split(",", 1)[0] if kind == "D" else "")
        rx[k] = rx.get(k, 0) + 1
        try:
            if kind == "A":
                if self._rec_mode: self._rec += base64.b64decode(rest)
            elif kind == "U": self._sniff(base64.b64decode(rest))
            elif kind == "G":
                f = rest.split(",")
                if len(f) >= 9:
                    g = {"fix": int(f[0]), "lat": float(f[1]), "lon": float(f[2]), "alt": float(f[3]), "sats": int(f[4]), "knots": float(f[5]), "course": float(f[6]),
                         "utc": f[7], "date": f[8], "mph": float(f[5]) * 1.15078, "kmh": float(f[5]) * 1.852, "alt_ft": float(f[3]) * 3.28084, "source": "giga"}
                    if len(f) >= 11: g["visible"] = int(f[9]); g["hdop"] = float(f[10])
                    prev = self.state.get("gps_giga") or {}; now = time.time()
                    self._glines = [x for x in (getattr(self, "_glines", []) + [now]) if now - x <= 2.0]   # every G line, moving or not: the delivery rate
                    if (prev.get("utc"), prev.get("lat"), prev.get("lon")) == (g["utc"], g["lat"], g["lon"]) and g["fix"] > 0:
                        self.state.set("gps_giga.rx", now); self.state.set("gps_giga.fixes_per_s", round(len(self._glines) / 2.0, 1))   # the same fix again: fresh, no new sample
                    else:
                        g["t"] = now; g["rx"] = now; g["fixes_per_s"] = round(len(self._glines) / 2.0, 1)
                        self.state.update("gps_giga", g)
                    if self.state.get("gps.source") != "uno-q": self.state.update("gps", g)
                    self._gps_log(g)
            elif kind == "V":
                f = rest.split(",")
                if f[0] == "START": self._rec_mode = f[1] if len(f) > 1 else "ASK"; self._rate = int(f[2]) if len(f) > 2 else 16000; self._rec = bytearray(); self.state.set("voice.status", "listening")
                elif f[0] == "STOP" and self._rec_mode:
                    mode, pcm = self._rec_mode, bytes(self._rec); self._rec_mode = None; self._rec = bytearray()
                    threading.Thread(target=self.on_audio, args=(mode, pcm, self._rate), daemon=True).start()
            elif kind == "E":
                k, _, arg = rest.partition(","); threading.Thread(target=self.on_event, args=(k, arg), daemon=True).start()
            elif kind == "D":
                if rest.startswith("snif,"):                                   # D,snif,<armed>,<baud>,<total>,<rate>,<stream>
                    f = rest.split(",")
                    if len(f) >= 6: self.state.update("sniff", {"armed": f[1] == "1", "baud": int(f[2]), "total": int(f[3]), "rate": int(f[4]), "stream": f[5] == "1", "t": time.time()})
                    return
                if rest.startswith("pinid,"):                                  # D,pinid,<A|B|C>,<pin>,<verdict>,<edges>,<idle>,<pd>,<bitcyc>,<baud>,<std>   D,pinid,END,<msg>
                    f = rest.split(",", 2)
                    if f[1] == "END": self.state.update("sniff", {"pinid_msg": f[2] if len(f) > 2 else "", "pinid_t": time.time()})
                    else:
                        g = rest.split(",")
                        if len(g) >= 10: self.state.update("sniff", {"pinid_" + g[1]: {"pin": "D" + g[2], "verdict": g[3], "edges": int(g[4]), "idle_pct": int(g[5]), "pulldown_pct": int(g[6]),
                                                                                          "bit_cycles": int(g[7]), "baud": int(g[8]), "std_baud": int(g[9]) or None}})
                    return
                if rest.startswith("hmmd,"):                                   # D,hmmd,<present>,<dist_cm>,<e0..e15>  (HMMD mmWave on GIGA Serial2)
                    f = rest.split(",")
                    if len(f) >= 19:
                        now = time.time(); present, dist, energy = f[1] == "1", int(f[2]), [int(x) for x in f[3:19]]
                        hist = self.__dict__.setdefault("hm_hist", collections.deque(maxlen=900))   # the last ~90 s of frames: the Pi keeps the history, not the GIGA
                        hist.append((round(now, 2), present, dist, energy))
                        fps = sum(1 for x in hist if now - x[0] <= 2.0) / 2.0
                        self.state.update("hmmd", {"present": present, "dist_cm": dist, "energy": energy, "t": now, "fps": fps})
                    return
                if rest.startswith("irpwm,"):                                  # GIGA 0.36 IR pulse generator on D10: on,hz,width_us,burst_hz,burst_on_ms,seconds_left
                    f = (rest.split(",") + ["0"] * 7)[1:7]
                    try: self.state.update("irpwm", {"on": f[0] == "1", "hz": int(f[1]), "width_us": int(f[2]), "burst_hz": int(f[3]), "burst_on_ms": int(f[4]), "left_s": int(f[5]), "t": time.time()})
                    except ValueError: pass
                    return
                if rest.startswith("hmmdack,"): self.state.update("hmmd", {"ack": rest.split(",", 1)[1], "ack_t": time.time()}); return   # the sensor's reply to a config write
                if rest.startswith("hmraw,"): self.state.update("hmmd", {"raw": rest.split(",", 1)[1], "raw_t": time.time()}); return      # raw bytes until a report frame parses
                f = rest.split(",", 5)
                if len(f) >= 6 and f[0] == "gps": self.state.update("giga_gps", {"locked": f[1] == "1", "port": f[2], "baud": int(f[3]), "sentences": int(f[4]), "raw_bytes": int(f[5])})
            elif kind == "H": self.state.set("links.giga_version", rest); self.labels_sent = False; self.stats_sent = False
        except (ValueError, IndexError) as e:
            self.state.set("links.giga_note", "bad line: %s" % str(e)[:60]); rx["bad"] = rx.get("bad", 0) + 1
            self.state.set("giga_rx_bad_line", {"line": line[:140], "t": time.time()})
        self.state.set("giga_rx", dict(rx))

    def run(self):
        buf = b""; last_ping = 0.0
        while True:
            try:
                if self.ser is None:
                    p = self.port()
                    if not p or serial is None: self.state.set("links.giga", False); time.sleep(1.0); continue
                    self.ser = serial.Serial(p, 115200, timeout=0.02); self.ser.dtr = True
                    self.state.set("links.giga", True); self.state.set("links.giga_port", p); self.labels_sent = False; self.stats_sent = False; self.send("?")
                data = self.ser.read(4096)
                if data:
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1); self.handle(line.decode("ascii", "replace").strip())
                while not self.tx.empty():
                    out = self.tx.get(); self.ser.write((out + "\n").encode("ascii", "replace"))
                    if out.startswith("T,"): time.sleep(len(out) * 0.005)
                if time.time() - last_ping > 2: last_ping = time.time(); self.ser.write(b"P\n")
            except (OSError, Exception) as e:
                self.state.set("links.giga", False)
                try: self.ser and self.ser.close()
                except Exception: pass
                self.ser = None; buf = b""; time.sleep(1.0)


# ---------------------------------------------------------------- sources: the deck hub's worker, the Pi itself
class Sources(threading.Thread):
    def __init__(self, cfg, state): super().__init__(daemon=True); self.cfg = cfg; self.state = state

    def worker(self):
        url = str(self.cfg.get("sensors", {}).get("worker_url") or "http://127.0.0.1:18090").rstrip("/")
        d = http_json(url + "/sensors", timeout=4)
        if not isinstance(d, dict): return
        for k in ("thermo", "move"):
            if isinstance(d.get(k), dict): self.state.update(k, d[k])
        if isinstance(d.get("gps"), dict) and not self.state.get("gps.t"): self.state.update("gps", d["gps"]); self.state.set("gps.source", "uno-q")
        self.state.set("links.mcu", bool(d.get("ok", True))); self.state.set("links.worker", True)

    def pi(self):
        try:
            with open("/proc/loadavg") as f: load1 = float(f.read().split()[0])
            self.state.set("sys.cpu", min(100.0, load1 / max(1, os.cpu_count() or 4) * 100))
        except Exception: pass
        try:
            mem = dict(l.split(":")[0:1] + [l.split(":")[1].split()[0]] for l in open("/proc/meminfo") if ":" in l)
            tot, avail = float(mem.get("MemTotal", 1)), float(mem.get("MemAvailable", 0)); self.state.set("sys.mem", (1 - avail / tot) * 100)
        except Exception: pass
        try:
            t = float(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000; self.state.set("sys.temp", t); self.state.set("sys.temp_f", t * 9 / 5 + 32)
        except Exception: pass
        try: self.state.set("sys.uptime", int(float(open("/proc/uptime").read().split()[0])))
        except Exception: pass
        try: self.state.set("links.tailscale", "Running" in subprocess.run(["tailscale", "status", "--peers=false"], capture_output=True, text=True, timeout=3).stdout)
        except Exception: self.state.set("links.tailscale", None)

    def gps_fast(self):
        """the deck hub's GPS at its own rate (5 Hz with mcu_sensors 0.6): only the gps part of /sensors, stamped when it changes"""
        url = str(self.cfg.get("sensors", {}).get("worker_url") or "http://127.0.0.1:18090").rstrip("/"); last = None
        hz = float((self.cfg.get("sensors") or {}).get("gps_hz") or 5)
        while True:
            try:
                g = (http_json(url + "/sensors", timeout=2) or {}).get("gps")
                if isinstance(g, dict):
                    key = (g.get("utc"), g.get("lat"), g.get("lon"), g.get("knots"))
                    if key != last: last = key; g = dict(g); g["t"] = time.time(); self.state.update("gps", g); self.state.set("gps.source", "uno-q")
            except Exception: pass
            time.sleep(1.0 / max(1.0, hz))

    def run(self):
        threading.Thread(target=self.gps_fast, daemon=True).start()
        while True:
            try: self.worker()
            except Exception as e: self.state.set("links.worker", False); self.state.set("links.mcu_error", str(e)[:60])
            try: self.pi()
            except Exception: pass
            time.sleep(1.0)


# ---------------------------------------------------------------- voice: the PC's ears, BIMO's mind, BIMO's voice, this Pi's speaker
class Voice:
    def __init__(self, cfg, state, giga):
        self.cfg = cfg; self.state = state; self.giga = giga; self.player = None; self.lock = threading.Lock()
        self.tool_specs = None; self.run_tool = None                       # set by Deck: the globe's tools + navigation
    def pc(self, key): return str(self.cfg.get("pc", {}).get(key) or "").rstrip("/")

    def transcribe(self, pcm, rate):
        if len(pcm) < rate // 2: return ""
        self.state.set("voice.status", "transcribing")
        try: return str(http_json(self.pc("stt"), body=pcm, timeout=60).get("text") or "").strip()
        except Exception as e: self.state.set("voice.error", "stt: %s" % str(e)[:60]); return ""

    def ask(self, text):
        """one question to the mind; it may call tools the deck runs (the globe's, navigation) before it answers - up to 4 rounds"""
        self.state.chat_add("user", text); self.state.set("ai.status", "thinking"); self.state.set("ui.page", "chat")
        tools = (self.tool_specs() if self.tool_specs else []) or None
        msgs = [{"role": "user", "content": text}]; reply = ""
        hdr = {"X-BiMo-Surface": "deck", "X-BiMo-Speaker": str(self.cfg.get("speaker") or "")}
        try:
            for _ in range(5):
                body = {"messages": msgs, "max_tokens": 320, "user": str(self.cfg.get("speaker") or "")}
                if tools: body["tools"] = tools
                d = http_json(self.pc("mind") + "/v1/chat/completions", body=body, headers=hdr, timeout=240)
                m = d["choices"][0]["message"]; calls = m.get("tool_calls") or []
                if not calls: reply = str(m.get("content") or "").strip(); break
                msgs.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": calls})
                for c in calls:
                    fn = c.get("function") or {}
                    try: args = json.loads(fn.get("arguments") or "{}") if isinstance(fn.get("arguments"), str) else (fn.get("arguments") or {})
                    except ValueError: args = {}
                    self.state.set("ai.status", "using %s" % fn.get("name", "tool")[:24])
                    res = self.run_tool(fn.get("name", ""), args) if self.run_tool else {"error": "no tools here"}
                    msgs.append({"role": "tool", "tool_call_id": c.get("id", ""), "name": fn.get("name", ""), "content": json.dumps(res, default=str)[:6000]})
            else: reply = "I got lost in my own tools; ask me again."
        except Exception as e:
            reply = "I can't reach the mind right now (%s)." % str(e)[:50]
        self.state.chat_add("assistant", reply); self.state.set("ai.status", "ready"); self.giga.reply(reply)
        threading.Thread(target=self.say, args=(reply,), daemon=True).start(); return reply

    def say(self, text):
        text = re.sub(r"[*_#`]+", "", text).strip()
        if not text or self.state.get("voice.muted"): return
        with self.lock:
            self.state.set("voice.status", "speaking")
            try:
                parts = [p.strip() for p in re.split(r"(?<=[.!?:;])\s+|\n+", text) if p.strip()] or [text]
                for p in parts:
                    wav = http_json(self.pc("tts"), body={"text": p[:600], "voice": self.cfg.get("voice", {}).get("tts_voice", "bm_george"), "speed": 1.0}, timeout=30, raw=True)
                    if wav[:4] != b"RIFF": continue
                    path = os.path.join(tempfile.gettempdir(), "cyberdeck_tts.wav"); open(path, "wb").write(wav)
                    self.player = subprocess.Popen(str(self.cfg.get("voice", {}).get("play_cmd") or "aplay -q {wav}").replace("{wav}", path), shell=True); self.player.wait()
                    if self.state.get("voice.cancel"): break
            except Exception as e: self.state.set("voice.error", "tts: %s" % str(e)[:60])
            finally: self.state.set("voice.status", "idle"); self.state.set("voice.cancel", False); self.player = None

    def stop(self):
        self.state.set("voice.cancel", True); p = self.player
        if p and p.poll() is None: p.terminate()

    def on_audio(self, mode, pcm, rate):
        text = self.transcribe(pcm, rate); self.state.set("voice.status", "idle")
        if not text: self.giga.reply("(nothing heard)"); return
        if mode == "DICTATE": self.giga.reply(text); self.giga.type_text(text + " ")
        else: self.ask(text)


# ---------------------------------------------------------------- reserved programs: idle until asked for, stopped again when nobody uses them
class Programs:
    """The heavy things on this Pi - the camera recorder (picamera2 on the ultrawide) and God's Eye View (node + Cesium) - stay in
    RESERVE until a page or the phone asks for them, then run in the foreground, then go back to reserve after idle_min without
    a viewer. Two kinds: a user systemd unit (systemctl --user, no sudo) and a plain child process run as this user. The old
    system units for the camera must be disabled once with sudo (pi/cyberdeck/reserve-programs.sh) or they keep the camera busy."""
    def __init__(self, cfg, state):
        self.cfg = cfg.get("programs") or {}; self.state = state; self.lock = threading.Lock(); self.procs = {}; self.used = {}; self.started = {}
        threading.Thread(target=self.reaper, daemon=True).start()

    def names(self): return [n for n in self.cfg if isinstance(self.cfg.get(n), dict)]

    def touch(self, name): self.used[name] = time.time()

    def state_of(self, name):
        p = self.cfg.get(name) or {}
        if p.get("unit"):
            try: active = subprocess.run(["systemctl", "--user", "is-active", p["unit"]], capture_output=True, text=True, timeout=5).stdout.strip() == "active"
            except Exception: active = False
        else:
            pr = self.procs.get(name); active = bool(pr and pr.poll() is None)
        sysunit = p.get("system_unit")
        if sysunit:
            try: sys_active = subprocess.run(["systemctl", "is-active", sysunit], capture_output=True, text=True, timeout=5).stdout.strip() == "active"
            except Exception: sys_active = False
            if sys_active: return {"state": "system", "note": "%s runs as a system service; run reserve-programs.sh once (sudo) to put it in reserve" % sysunit}
        st = "active" if active else "reserved"
        if active and name in self.started and time.time() - self.started[name] < float(p.get("warm_s", 8)): st = "starting"
        return {"state": st, "since": self.started.get(name), "idle_s": round(time.time() - self.used[name]) if name in self.used else None, "idle_min": p.get("idle_min")}

    def start(self, name):
        p = self.cfg.get(name)
        if not isinstance(p, dict): return {"ok": False, "error": "unknown program"}
        with self.lock:
            self.touch(name); cur = self.state_of(name)
            if cur["state"] in ("active", "starting", "system"): return {"ok": True, "state": cur["state"], "message": "%s already %s" % (p.get("label", name), cur["state"])}
            try:
                if p.get("unit"): subprocess.run(["systemctl", "--user", "start", p["unit"]], check=True, timeout=30)
                else:
                    logd = os.path.expanduser("~/cyberdeck/logs"); os.makedirs(logd, exist_ok=True)      # the program's output: ~/cyberdeck/logs/<name>.log (2026-10-21: was /dev/null)
                    lf = open(os.path.join(logd, name + ".log"), "ab"); lf.write(("--- %s start" % time.strftime("%Y-%m-%d %H:%M:%S")).encode() + b"\n")
                    self.procs[name] = subprocess.Popen(str(p["cmd"]), shell=True, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True); lf.close()
            except Exception as e: return {"ok": False, "error": "start failed: %s" % str(e)[:80]}
            self.started[name] = time.time(); return {"ok": True, "state": "starting", "message": "%s starting" % p.get("label", name)}

    def stop(self, name, why="asked"):
        p = self.cfg.get(name)
        if not isinstance(p, dict): return {"ok": False, "error": "unknown program"}
        with self.lock:
            try:
                if p.get("unit"): subprocess.run(["systemctl", "--user", "stop", p["unit"]], check=True, timeout=30)
                else:
                    pr = self.procs.pop(name, None)
                    if pr and pr.poll() is None:
                        try: os.killpg(pr.pid, 15)
                        except Exception: pr.terminate()
            except Exception as e: return {"ok": False, "error": "stop failed: %s" % str(e)[:80]}
            self.started.pop(name, None); self.used.pop(name, None); return {"ok": True, "state": "reserved", "message": "%s back in reserve (%s)" % (p.get("label", name), why)}

    def snapshot(self):
        return {n: {"label": self.cfg[n].get("label", n), "page": self.cfg[n].get("page"), **self.state_of(n)} for n in self.names()}

    def reaper(self):
        while True:
            time.sleep(30)
            for n in self.names():
                p = self.cfg[n]; idle = float(p.get("idle_min") or 0)
                if idle <= 0: continue
                st = self.state_of(n)
                if st["state"] == "active" and n in self.used and time.time() - self.used[n] > idle * 60: self.stop(n, "idle %d min" % idle)
                elif st["state"] == "active" and n not in self.used and n in self.started and time.time() - self.started[n] > idle * 60: self.stop(n, "unused")


# ---------------------------------------------------------------- the BIMO display (V833 dash display, V833-display/firmware)
class DisplayLink:
    """The deck's screen mirrored to the BIMO display: ~/bimo/bimo-mirror.py (the V833-display project's Linux client) started here
    from the window or from DeckD (POST /display/link {host?, output?}; blank host = find the display by its UDP beacon), stopped with
    /display/unlink. The hub side of the display (its telemetry, buttons and GPS feed) is ~/bimo/deck_agent.py, started by cron.
    (From the V833 display session's bimo-display branch, 2026-10-21; the map itself is display_map.py.)"""
    def __init__(self, state): self.state = state; self.proc = None; self.host = ""; self.output = ""; self.since = 0; self.lock = threading.Lock()

    def _alive(self):
        if self.proc is not None and self.proc.poll() is not None: self.proc = None
        return self.proc is not None

    def status(self):
        with self.lock:
            alive = self._alive()
            try: agent = subprocess.run(["pgrep", "-f", "deck_agent.py"], capture_output=True, text=True, timeout=5).returncode == 0
            except Exception: agent = False
            return {"ok": True, "linked": alive, "host": self.host, "output": self.output or "DSI-2", "since": self.since if alive else None,
                    "agent": agent, "script": os.path.exists(os.path.expanduser("~/bimo/bimo-mirror.py"))}

    def link(self, host="", output=""):
        with self.lock:
            script = os.path.expanduser("~/bimo/bimo-mirror.py")
            if not os.path.exists(script): return {"ok": False, "error": "~/bimo/bimo-mirror.py is not installed on the deck"}
            if self._alive(): self._stop()
            cmd = [sys.executable, script] + (["--host", host] if host else []) + (["--output", output] if output else [])
            env = dict(os.environ); env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid()); env.setdefault("WAYLAND_DISPLAY", "wayland-0"); env.setdefault("DISPLAY", ":0")
            logd = os.path.expanduser("~/cyberdeck/logs"); os.makedirs(logd, exist_ok=True)
            try:
                with open(os.path.join(logd, "display.log"), "ab") as lf:
                    lf.write(("--- %s link %s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), host or "(beacon)", output or "")).encode())
                    self.proc = subprocess.Popen(cmd, env=env, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
            except Exception as e: return {"ok": False, "error": "start failed: %s" % str(e)[:80]}
            self.host = host; self.output = output; self.since = time.time()
            return {"ok": True, "message": "mirroring the deck to the BIMO display" + (" at " + host if host else " (found by beacon)")}

    def _stop(self):
        pr = self.proc; self.proc = None
        if pr is not None and pr.poll() is None:
            try: os.killpg(pr.pid, 15)
            except Exception: pr.terminate()

    def unlink(self):
        with self.lock:
            was = self._alive(); self._stop()
            return {"ok": True, "message": "display link closed" if was else "no display link was running"}


# ---------------------------------------------------------------- the app
class Deck:
    def __init__(self):
        self.cfg = load_config(); self.state = State(); self.state.set("names", NAMES); self.state.set("version", VERSION)
        self.giga = Giga(self.cfg, self.state, self.on_event, self.on_audio)
        self.voice = Voice(self.cfg, self.state, self.giga)
        self.audio_out(str((self.cfg.get("voice") or {}).get("output") or "both"))
        self.stats = StatsFeed(self.cfg, self.state, self.giga)
        self.sources = Sources(self.cfg, self.state)
        self.gev = GevClient(str((self.cfg.get("godseye") or {}).get("url") or "http://127.0.0.1:4173"))
        self.programs = Programs(self.cfg, self.state)
        self.bimo = Bimo(self.cfg)                                       # BIMO's panel + chat through his own token (bimo.py)
        self.token = self.load_token()
        self.nav = Nav(self.cfg, self.state, self.gev, self.say_nav)
        self.roadinfo = RoadInfo(self.cfg, self.state, self.nav)          # speed limit, ALPR / Flock, DOT events, Rad detections, reports (roadinfo.py)
        self.studio = Studio(self.cfg, self.state, self.programs, self.nav)   # STUDIO tab: ScrapWired hub + editor, deck recordings as takes (studio.py)
        self.display = DisplayLink(self.state)                            # the BIMO display: the deck's screen mirrored to it (DisplayLink)
        self.voice.tool_specs = self.tool_specs; self.voice.run_tool = self.run_tool

    def load_token(self):
        """the deck token the phone must send (X-Deck-Token) for anything that writes: api.token in the config, else ~/.config/deckd/api.token"""
        t = str((self.cfg.get("api") or {}).get("token") or "").strip()
        if not t:
            try: t = open(os.path.expanduser("~/.config/deckd/api.token")).read().strip()
            except OSError: t = ""
        return t

    def phone_sensors(self, body, ip):
        """the phone's fused location, heading and barometer (DeckD's Phone sensors service): a GPS source the deck can fall back to,
        and the only one with a heading while stopped"""
        try: lat, lon = float(body["lat"]), float(body["lon"])
        except (KeyError, TypeError, ValueError): return {"ok": False, "error": "lat and lon required"}
        g = {"fix": 1 if body.get("fix", True) else 0, "lat": lat, "lon": lon, "alt": float(body.get("alt") or 0), "mph": float(body.get("speed_mps") or 0) * 2.23694,
             "knots": float(body.get("speed_mps") or 0) * 1.94384, "course": float(body["bearing"]) if body.get("bearing") is not None else None, "heading": body.get("heading"),
             "acc_m": body.get("acc"), "pressure_hpa": body.get("pressure_hpa"), "sats": None, "rx": time.time(), "from": ip, "source": "phone"}
        # the fix's own time. A fix stamped in the past is OLD, not a clock error: before 2026-10-24 anything over 60 s was re-stamped
        # "now", so the phone's last-known location (its GPS idle, the app still posting) counted as fresh and the map jumped to it.
        # Only a time in the future (the phone's clock ahead) is replaced; a fix older than 15 s is kept but marked without a fix.
        now = time.time()
        try: t = float(body.get("t"))
        except (TypeError, ValueError): t = now
        if t > now + 5: t = now
        g["t"] = t; g["fix_age_s"] = round(now - t, 1)
        if now - t > 15: g["fix"] = 0
        prev = self.state.get("gps_phone") or {}
        if prev.get("t") == g["t"] and prev.get("lat") == lat and prev.get("lon") == lon: self.state.set("gps_phone.rx", g["rx"]); return {"ok": True, "dup": True}
        self.state.update("gps_phone", g); self.state.set("links.phone", True); return {"ok": True}

    def say_nav(self, text):
        """a turn instruction: shown on cyberbuff and the window, spoken unless the voice is muted; never queued behind a long answer"""
        if not text: return
        self.state.set("nav.said", text); self.giga.status(("NAV " + text)[:60])
        if not self.state.get("voice.muted"): threading.Thread(target=self.voice.say, args=(text,), daemon=True).start()

    def tool_specs(self):
        gcfg = self.cfg.get("godseye") or {}
        specs = list(DECK_TOOLS) if gcfg.get("nav_tools", True) else []
        if gcfg.get("ai_tools", True) and self.state.get("gev.ok"): specs += gev_tool_specs(self.gev, int(gcfg.get("ai_tool_limit", 32)))
        return specs

    def run_tool(self, name, args):
        if name == "navigate_to":
            if args.get("lat") is not None and args.get("lon") is not None: return {"result": self.nav.go({"lat": args["lat"], "lon": args["lon"]}, args.get("destination"))}
            return {"result": self.nav.go(str(args.get("destination") or ""))} if args.get("destination") else {"error": "destination required"}
        if name == "stop_navigation": return {"result": self.nav.stop()}
        if name == "where_am_i": return self.nav.where()
        try: res = self.gev.call(name, args)
        except Exception as e: return {"error": "map tool failed: %s" % str(e)[:80]}
        view = ((res.get("data") or {}).get("view")) if isinstance(res.get("data"), dict) else None
        if name == "show_in_gods_eye_view" and isinstance(view, dict): self.nav.request_view(view); res["shown"] = "on the deck's MAP tab"
        return res

    def start(self):
        self.giga.start(); self.sources.start(); self.stats.start(); self.nav.start(); self.roadinfo.start()
        try: self.bimo.proxy()                                          # 127.0.0.1:8140 = his whole panel, framed by the BIMO tab
        except OSError as e: print('bimo proxy not started:', e, flush=True)
        threading.Thread(target=self.phone_watch, daemon=True).start()
        threading.Thread(target=self.housekeeping, daemon=True).start()
        threading.Thread(target=self.serve, daemon=True).start()

    def phone_watch(self):
        while True:
            g = self.state.get("gps_phone") or {}
            if g and time.time() - float(g.get("rx") or g.get("t") or 0) > 15: self.state.set("links.phone", False)
            time.sleep(5)

    def mind_alive(self):
        """a quick up-check of BIMO's mind (the PC's LLM, GET /v1/models): True reachable, False down, None not configured"""
        base = str(self.cfg.get("pc", {}).get("mind") or "").rstrip("/")
        if not base: return None
        try: http_json(base + "/v1/models", timeout=4); return True
        except Exception: return False

    def housekeeping(self):
        n = 0
        while True:
            if n % 5 == 0:                                                   # the globe: is it up (its tools are offered to the mind only when it is)
                self.state.set("gev.ok", self.gev.alive()); self.state.set("gev.url", self.gev.base)
                if self.state.get("gev.ok"):
                    try: self.state.set("gev.tools", len(self.gev.tools()))
                    except Exception as e: self.state.set("gev.tools", 0); self.state.set("gev.error", str(e)[:60])
                st = self.state.get("ai.status")                             # the mind: up-check so the display reads "mind ok" when reachable, not a stale "starting" (but never stomp an ask in flight)
                if st not in ("thinking",) and not str(st or "").startswith("using"):
                    alive = self.mind_alive()
                    if alive is not None: self.state.set("ai.status", "ready" if alive else "offline")
            n += 1
            if self.state.get("links.giga") and not self.giga.labels_sent:
                self.giga.labels_sent = True; self.giga.labels(self.cfg.get("buttons", [])); self.giga.stats_sent = False
            if self.state.get("links.giga"):
                r = self.state.get("radar_view", {}) or {}
                self.giga.status("%s | radar %s | %s" % (NAMES["pi"], r.get("source", "-"), "mind ok" if self.state.get("ai.status") == "ready" else "mind %s" % (self.state.get("ai.status") or "?")))
            time.sleep(2)

    def on_audio(self, mode, pcm, rate): self.voice.on_audio(mode, pcm, rate)

    def on_event(self, kind, arg):
        if kind == "RADAR": m = self.stats.radar.event(arg); self.toast(m)
        elif kind == "VOL": m = self.stats.radar.event("VOLUP" if arg.upper().startswith("UP") else "VOLDN"); self.toast(m)
        elif kind == "TTS_STOP": self.voice.stop()
        elif kind == "STATS": self.state.set("ui.stats_page", arg)
        elif kind == "TILE":
            p, _, t = arg.partition(","); act = self.stats.tile_action(p, t)
            if act: self.action(act)
        elif kind == "BTN":
            try: self.action(str(self.cfg.get("buttons", [])[int(arg)].get("action") or ""))
            except (ValueError, IndexError): pass
        elif kind == "APP": pass

    def action(self, act):
        verb, _, arg = act.partition(":")
        if verb == "radar": return self.toast(self.stats.radar.event(arg.upper()))
        if verb == "say": return threading.Thread(target=self.voice.say, args=(arg,), daemon=True).start()
        if verb == "ask": return threading.Thread(target=self.voice.ask, args=(arg,), daemon=True).start()
        if verb == "stats": return self.state.set("ui.stats_page", arg)
        if verb == "audio":                                                  # audio:speaker | aux | both | next  -> the Codec Zero's outputs
            cur = str(self.state.get("voice.output") or "both"); order = ["both", "speaker", "aux"]
            mode = order[(order.index(cur) + 1) % 3] if arg == "next" else arg
            if mode not in order: return self.toast("audio: speaker | aux | both | next")
            return self.toast(self.audio_out(mode))
        if verb == "tts" and arg == "mute": m = not self.state.get("voice.muted"); self.state.set("voice.muted", m); self.voice.stop(); return self.toast("voice muted" if m else "voice on")
        if verb == "nav":                                                    # nav:stop | nav:home | nav:<place or address> | nav:repeat
            if arg == "stop": return self.toast(self.nav.stop())
            if arg == "repeat": n = self.state.get("nav") or {}; return self.say_nav("%s, in %s." % (n.get("step_text"), n.get("step_dist")) if n.get("active") and n.get("step_text") not in (None, "--") else "No route is running.")
            dest = str((self.cfg.get("nav") or {}).get("home") or "") if arg == "home" else arg
            if not dest: return self.toast("no home set in cyberdeck.yaml (nav.home)")
            return threading.Thread(target=lambda: self.say_nav(self.nav.go(dest)), daemon=True).start()
        if verb == "sniff":                                                  # sniff:on|off|stat|clear|pins|pinid|baud=<n>  -> cyberbuff's SNIFF page
            a = arg.strip().upper().replace("BAUD=", "BAUD,").replace("TXLOW=", "TXLOW,")
            if a in ("ON", "OFF", "STAT", "CLEAR", "PINS", "PINID") or a.startswith("BAUD,") or a.startswith("TXLOW,"): self.giga.send("U," + a); return self.toast("sniff " + arg.lower())
            return self.toast("sniff: on|off|stat|clear|pins|pinid|baud=<n>")
        if verb == "sh":
            out = subprocess.run(arg, shell=True, capture_output=True, text=True, timeout=60).stdout.strip()[-300:]; return self.toast(out or "done")

    def audio_out(self, mode):
        """the Codec Zero's two outputs: 'Lineout' drives the speaker terminals (mono amp), 'Headphone' is the AUX OUT jack"""
        mode = mode if mode in ("speaker", "aux", "both") else "both"
        card = "Zero"
        try:
            for line in subprocess.run(["aplay", "-l"], capture_output=True, text=True, timeout=5).stdout.splitlines():
                if "Zero" in line and line.startswith("card "): card = line.split()[1].rstrip(":"); break
        except Exception: pass
        spk = "on" if mode in ("speaker", "both") else "off"; aux = "on" if mode in ("aux", "both") else "off"
        try:
            subprocess.run(["amixer", "-q", "-c", card, "sset", "Lineout", "playback", spk], capture_output=True, timeout=5)
            subprocess.run(["amixer", "-q", "-c", card, "sset", "Headphone", "playback", aux], capture_output=True, timeout=5)
            subprocess.run(["sudo", "-n", "alsactl", "store"], capture_output=True, timeout=5)      # best effort: persists across reboots when sudo allows it
        except Exception as e: return "audio: %s" % str(e)[:60]
        self.state.set("voice.output", mode)
        return {"speaker": "audio: speaker only", "aux": "audio: AUX out only", "both": "audio: speaker + AUX"}[mode]

    def toast(self, text):
        if text: self.state.set("ui.toast", (text, time.time())); self.giga.status(str(text)[:60])

    def gps_report(self):
        """GET /gps: every receiver the deck hears (deck hub u-blox, cyberbuff's road-scout module, the phone through DeckD) and the one
        placing the deck right now (nav.position's choice) - what the BIMO display's GPS view and deck_agent.py read"""
        now = time.time(); s = self.state
        def one(d, recv):
            if not isinstance(d, dict) or not d: return None
            t = d.get("rx") or d.get("t")
            try: age = round(now - float(t), 1) if t else None
            except (TypeError, ValueError): age = None
            try: fix = int(d.get("fix") or 0)
            except (TypeError, ValueError): fix = 1 if d.get("fix") else 0
            return {"recv": recv, "fix": max(0, fix), "sats": d.get("sats"), "visible": d.get("visible"), "lat": d.get("lat"), "lon": d.get("lon"), "alt": d.get("alt"),
                    "mph": d.get("mph"), "course": d.get("course"), "heading": d.get("heading"), "hdop": d.get("hdop"), "acc_m": d.get("acc_m"),
                    "utc": d.get("utc"), "fixes_per_s": d.get("fixes_per_s"), "age_s": age}
        hub = s.get("gps") or {}
        rec = {"hub": one(hub if hub.get("source") in (None, "uno-q") else None, "uno-q"), "giga": one(s.get("gps_giga"), "giga"), "phone": one(s.get("gps_phone"), "phone")}
        p = self.nav.position()
        return {"ok": True, "t": now, "fix": bool(p), "position": p, "receivers": {k: v for k, v in rec.items() if v},
                "window": (s.get("ui") or {}).get("current"), "display": self.display.status()}

    # ---- the window
    def view(self):
        s = self.state.snapshot() if hasattr(self.state, "snapshot") else {}
        return {"ok": True, "names": NAMES, "version": VERSION, "pages": (s.get("stats") or {}).get("pages") or [], "radar": s.get("radar_view") or {},
                "links": s.get("links") or {}, "ai": s.get("ai") or {}, "voice": {k: (s.get("voice") or {}).get(k) for k in ("status", "muted", "error", "output")},
                "chat": (s.get("chat") or [])[-6:], "toast": (s.get("ui") or {}).get("toast"), "deck_net": self.deck_net(), "nav": s.get("nav") or {}, "gev": s.get("gev") or {},
                "programs": self.programs.snapshot(), "phone": {"linked": bool((s.get("links") or {}).get("phone")), "t": (s.get("gps_phone") or {}).get("t")},
                "receivers": {"hub": {k: (s.get("gps") or {}).get(k) for k in ("fix", "sats", "fixes_per_s", "baud", "rate_set")}, "giga": {k: (s.get("gps_giga") or {}).get(k) for k in ("fix", "sats", "visible", "fixes_per_s")},
                              "giga_port": s.get("giga_gps"), "phone": {k: (s.get("gps_phone") or {}).get(k) for k in ("fix", "acc_m")}},
                "hmmd": {k: (s.get("hmmd") or {}).get(k) for k in ("present", "dist_cm", "t", "fps")}, "giga_rx": s.get("giga_rx"), "irpwm": s.get("irpwm"),
                "ui_tab": (s.get("ui") or {}).get("tab"), "window": (s.get("ui") or {}).get("current"), "t": time.time()}

    @staticmethod
    def deck_net():
        try: return open("/run/deck-net/mode").read().strip()
        except OSError: return ""

    def serve(self):
        deck = self
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _json(self, code, obj):
                b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
            def _local_or_token(self):
                return self.client_address[0] in ("127.0.0.1", "::1") or bool(deck.token and self.headers.get("X-Deck-Token", "") == deck.token)
            def do_GET(self):
                if self.path.split("?")[0] in ("/", "/index.html"):             # ?kiosk=map etc. is the same page
                    try: body = open(os.path.join(HERE, "front.html"), "rb").read()
                    except OSError: return self._json(404, {"error": "front.html missing"})
                    self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
                if self.path.startswith("/bimo/"):                              # BIMO: only from this Pi, or with the deck token
                    if not self._local_or_token(): return self._json(401, {"error": "BIMO control is local to the deck (or X-Deck-Token)"})
                    if self.path.startswith("/bimo/status"): return self._json(200, deck.bimo.status())
                    if self.path.startswith("/bimo/broll"): return self._json(200, deck.bimo.broll_status())   # the b-roll show: state + timed beat log
                    return self._json(404, {"error": "GET /bimo/status | /bimo/broll; POST /bimo/chat {message, speak} | /bimo/say {text} | /bimo/act {name} | /bimo/broll"})
                if self.path.startswith("/state"): return self._json(200, deck.view())
                if self.path.startswith("/gps"): return self._json(200, deck.gps_report())            # every receiver + the deck's position (BIMO display)
                if self.path.startswith("/display"): return self._json(200, deck.display.status())    # the BIMO display link
                if self.path.startswith("/nav"): return self._json(200, {"ok": True, **(deck.state.get("nav") or {}), "where": deck.nav.where()})
                if self.path.startswith("/gev/pos"): deck.programs.touch("godseye"); return self._json(200, deck.nav.pos())
                if self.path.startswith("/studio"): return self._json(200, deck.studio.status())       # STUDIO tab: episode, takes, recorder states
                if self.path.startswith("/gev/clipcmd"): return self._json(200, deck.studio.clipcmd_get())  # the globe's follow script: record the map?
                if self.path.startswith("/gev/alerts"): return self._json(200, deck.roadinfo.alerts())      # speed limit + readers + events + detections + reports
                if self.path.startswith("/gev/route"): return self._json(200, deck.nav.route_geo())       # the navigated route, for the globe's progress line
                if self.path.startswith("/gev/view"): deck.programs.touch("godseye"); return self._json(200, deck.nav.view())
                if self.path.startswith("/programs"): return self._json(200, {"ok": True, "programs": deck.programs.snapshot()})
                if self.path.startswith("/sniff"): return self._json(200, {"ok": True, **(deck.state.get("sniff") or {}), "tail": deck.giga.sniff_tail()})
                if self.path.startswith("/update/"):                           # DeckD's dev channel: ~/www/gaugelink-dev/{version.json, DeckD-dev-x.y.apk}
                    name = os.path.basename(self.path.split("?")[0]); p = os.path.join(os.path.expanduser("~/www/gaugelink-dev"), name)
                    if not name or not os.path.isfile(p): return self._json(404, {"error": "no such update file"})
                    body = open(p, "rb").read(); ctype = "application/json" if name.endswith(".json") else "application/vnd.android.package-archive"
                    self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
                if self.path.startswith("/camera.jpg"):                        # the ultrawide's newest frame while the camera program runs
                    deck.programs.touch("camera")
                    try: body = open("/dev/shm/pi-camera/latest.jpg", "rb").read()
                    except OSError: return self._json(503, {"error": "camera in reserve", "hint": "POST /programs/camera/start"})
                    self.send_response(200); self.send_header("Content-Type", "image/jpeg"); self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
                if self.path.startswith("/hmmd"):                              # HMMD mmWave sensor (GIGA Serial2); ?history -> the last ~90 s of frames
                    h = dict(deck.state.get("hmmd") or {})
                    if "history" in self.path: h["history"] = list(getattr(deck.giga, "hm_hist", []))
                    return self._json(200, {"ok": True, **h})
                if self.path.startswith("/screen"): return self._json(200, screen.state())   # the 7" backlight (MAP SET > Screen)
                if self.path.startswith("/gev/settings"): return self._json(200, {"ok": True, "settings": deck.nav.settings})
                if self.path.startswith("/phone_screen"):                     # the second screen's switch and state (phone_screen.py writes the state)
                    st = {}
                    try: st = json.load(open(os.path.expanduser("~/.cache/phone_screen.status.json")))
                    except (OSError, ValueError): st = {"state": "service not running"}
                    try: on = bool(json.load(open(os.path.expanduser("~/.config/cyberdeck/phone_screen.json"))).get("on"))
                    except (OSError, ValueError): on = False
                    return self._json(200, dict(st, ok=True, on=on, age_s=round(time.time() - float(st.get("t") or 0), 1) if st.get("t") else None))
                if self.path.startswith("/gev/layers"):                      # the catalog for the MAP SET tab, with which keys the globe has
                    keys = {}
                    try:
                        for k in (http_json(deck.gev.base + "/api/setup/status", timeout=6).get("keys") or []):
                            for ev in k.get("envVars") or []: keys[ev] = bool(k.get("set"))
                    except Exception: pass
                    return self._json(200, {"ok": True, "layers": [{"id": i, "label": l, "needs": k, "key_set": (keys.get(k) if k else None)} for i, l, k in GEV_LAYERS],
                                            "styles": GEV_STYLES, "maps": GEV_MAPS, "keys": keys})
                if self.path.startswith("/gev/tools"):
                    try: return self._json(200, {"ok": True, "tools": [{"name": t["name"], "title": t.get("title"), "description": str(t.get("description") or "")[:200]} for t in deck.gev.tools()]})
                    except Exception as e: return self._json(503, {"ok": False, "error": str(e)[:100]})
                self._json(404, {"error": "GET / /state /nav /gev/view /gev/tools; POST /action {verb} | /ask {text} | /nav/go {to} | /nav/stop | /gev/tool {name, arguments}"})
            def do_POST(self):
                if self.path.startswith("/studio/upload") or self.path.startswith("/studio/drop"):   # a clip (raw body) -> a take in the hub's episode
                    import urllib.parse as _up
                    qs = {k: v[0] for k, v in _up.parse_qs(_up.urlsplit(self.path).query).items()}
                    if self.path.startswith("/studio/drop") and not self._local_or_token(): return self._json(401, {"error": "drops need the deck token off this Pi (X-Deck-Token)"})
                    try: tmp = receive_body(self)
                    except ValueError as e: return self._json(411, {"error": str(e)})
                    try:
                        if self.path.startswith("/studio/drop"): out = deck.studio.drop(qs.get("name") or "drop.bin", tmp)
                        elif (qs.get("source") or "") == "director": out = deck.studio.drop(qs.get("label") or "director-export.json", tmp)   # the globe director's JSON exports
                        else:
                            out = deck.studio.upload_file(tmp, qs.get("ext") or "webm", dur=qs.get("dur"), source=qs.get("source") or "deck", label=qs.get("label") or "")
                            if (qs.get("source") or "") == "map": deck.studio.map_uploaded(out)
                        deck.toast("take %s saved" % out.get("take", "")); return self._json(200, {"ok": True, **out})
                    except Exception as e:
                        if (qs.get("source") or "") == "map":
                            with deck.studio.lock: deck.studio.map_rec = {"state": "error", "detail": str(e)[:120]}
                        return self._json(502, {"ok": False, "error": str(e)[:160]})
                    finally:
                        try: os.remove(tmp)
                        except OSError: pass
                n = int(self.headers.get("Content-Length") or 0); raw = self.rfile.read(n) if n else b""
                if self.path.startswith("/bimo/listen"):                       # raw S16LE 16 kHz mono PCM from the display's microphone (deck_agent.py)
                    if not self._local_or_token(): return self._json(401, {"error": "BIMO control is local to the deck (or X-Deck-Token)"})
                    surface = "display" if "surface=display" in self.path else "voice"
                    heard = deck.voice.transcribe(raw, 16000)
                    if not heard: return self._json(200, {"ok": False, "heard": "", "error": "I could not make out any words"})
                    r = deck.bimo.converse(heard, speak=True, surface=surface, mind=lambda t: deck.voice.ask(t), say=deck.voice.say)
                    return self._json(200, {"heard": heard, **r})
                try: body = json.loads(raw or b"{}")
                except ValueError: body = {}
                if not isinstance(body, dict): body = {}
                # a destination may also come as ?to=... or as a plain-text body (PowerShell strips the quotes out of JSON)
                import urllib.parse as _up
                qs = _up.parse_qs(_up.urlsplit(self.path).query)
                for k in ("to", "text", "lat", "lon", "label", "verb", "name"):
                    if k in qs and k not in body: body[k] = qs[k][0]
                if raw and not body and self.path.startswith(("/nav/go", "/ask")): body = {"to" if self.path.startswith("/nav/go") else "text": raw.decode("utf-8", "ignore").strip().strip('"')}
                if self.path.startswith("/sniff") and ("tx" in body or "tx_b64" in body):   # {tx: "text"} | {tx_b64: "..."} -> the target's RX via GIGA D14 (a root console: deck only)
                    if not self._local_or_token(): return self._json(401, {"error": "the target console is local to the deck (or X-Deck-Token)"})
                    raw = base64.b64decode(str(body["tx_b64"])) if "tx_b64" in body else str(body["tx"]).encode("utf-8", "replace")
                    for i in range(0, len(raw), 90): deck.giga.send("U,TX," + base64.b64encode(raw[i:i + 90]).decode())
                    return self._json(200, {"ok": True, "bytes": len(raw)})
                if self.path.startswith("/sniff"):                            # {cmd: on|off|stat|clear|pins|pinid|baud=<n>}  or  ?cmd=...
                    cmd = str(body.get("cmd") or (qs.get("cmd") or [""])[0]).strip()
                    if not cmd: return self._json(400, {"error": "cmd required: on|off|stat|clear|pins|pinid|baud=<n>"})
                    deck.action("sniff:" + cmd); return self._json(200, {"ok": True, "sent": "U," + cmd.upper().replace("BAUD=", "BAUD,").replace("TXLOW=", "TXLOW,")})
                if self.path.startswith("/action"):
                    verb = str(body.get("verb") or "").upper()
                    if verb in ("VOLUP", "VOLDN", "MUTE", "TEST", "FALSE", "CLEAR"): return self._json(200, {"ok": True, "message": deck.stats.radar.event(verb)})
                    if verb == "STOP": deck.voice.stop(); return self._json(200, {"ok": True, "message": "stopped"})
                    if verb.startswith("AUDIO:"):                                 # AUDIO:SPEAKER | AUX | BOTH | NEXT (the window's OUT button)
                        arg = verb[6:].lower(); order = ["both", "speaker", "aux"]; cur = str(deck.state.get("voice.output") or "both")
                        mode = order[(order.index(cur) + 1) % 3] if arg == "next" else arg
                        if mode not in order: return self._json(400, {"error": "audio: speaker | aux | both | next"})
                        return self._json(200, {"ok": True, "message": deck.audio_out(mode), "output": mode})
                    return self._json(400, {"error": "unknown verb"})
                if self.path.startswith("/ask"):
                    text = str(body.get("text") or "").strip()
                    if not text: return self._json(400, {"error": "text required"})
                    threading.Thread(target=deck.voice.ask, args=(text,), daemon=True).start(); return self._json(200, {"ok": True})
                if self.path.startswith("/nav/go"):                           # {to: "place or address"} or {lat, lon, label}
                    if body.get("lat") is not None and body.get("lon") is not None: msg = deck.nav.go({"lat": body["lat"], "lon": body["lon"]}, body.get("label"))
                    elif str(body.get("to") or "").strip(): msg = deck.nav.go(str(body["to"]).strip())
                    else: return self._json(400, {"error": "to, or lat and lon, required"})
                    deck.say_nav(msg); return self._json(200, {"ok": deck.state.get("nav.active", False), "message": msg})
                if self.path.startswith("/nav/stop"): m = deck.nav.stop(); deck.toast(m); return self._json(200, {"ok": True, "message": m})
                if self.path.startswith("/hmmd"):                              # HMMD config: {cmd: report|normal|debug|read_fw|read_params} or {hex: "FDFC..."}
                    hx = str(body.get("hex") or "").replace(" ", "").upper() or hmmd_cmd(str(body.get("cmd") or ""))
                    if not hx: return self._json(400, {"error": "{cmd: report|normal|debug|read_fw|read_params} or {hex: FDFC...040302 01}"})
                    deck.giga.send("W," + hx); return self._json(200, {"ok": True, "sent": hx})
                if self.path.startswith("/irpulse"):                           # GIGA D10 IR LED array: {hz, width_us, seconds, burst_hz, burst_on_ms}; hz 0 = off
                    try: v = [int(float(body.get(k) or d)) for k, d in (("hz", 0), ("width_us", 20), ("seconds", 20), ("burst_hz", 0), ("burst_on_ms", 0))]
                    except (TypeError, ValueError): return self._json(400, {"error": "numbers: hz, width_us, seconds, burst_hz, burst_on_ms"})
                    line = "I," + ",".join(str(max(0, x)) for x in v); deck.giga.send(line); return self._json(200, {"ok": True, "sent": line})
                if self.path.startswith("/studio/"):                             # STUDIO tab controls (deck-local or deck token)
                    if not self._local_or_token(): return self._json(401, {"error": "studio control is local to the deck (or X-Deck-Token)"})
                    if self.path.startswith("/studio/record"):                     # {source: map|cam|screen, action: start|stop}
                        src, act = str(body.get("source") or ""), str(body.get("action") or "")
                        r = deck.studio.map_record(act) if src == "map" else deck.studio.cam_record(act) if src == "cam" else deck.studio.screen_record(act) if src == "screen" else {"ok": False, "error": "source: map|cam|screen"}
                        if r.get("ok"): deck.toast("%s: %s" % (src, act))
                        return self._json(200 if r.get("ok") else 400, r)
                    if self.path.startswith("/studio/take"):                       # {name, keep|star|note | action: trash|restore}
                        try: return self._json(200, {"ok": True, **deck.studio.take(str(body.get("name") or ""), body, body.get("action"))})
                        except Exception as e: return self._json(502, {"ok": False, "error": str(e)[:160]})
                    if self.path.startswith("/studio/assemble"):
                        try: return self._json(200, {"ok": True, **deck.studio.assemble(body.get("trim", True))})
                        except Exception as e: return self._json(502, {"ok": False, "error": str(e)[:160]})
                    return self._json(404, {"error": "POST /studio/record | /studio/take | /studio/assemble | /studio/upload?ext= | /studio/drop?name="})
                if self.path.startswith("/gev/clipcmd"): return self._json(200, deck.studio.clipcmd_report(body))   # follow.js: recording / uploading / error
                if self.path.startswith("/report"):                              # the MAP tab's REPORT button: {kind: police|crash|hazard|emergency}
                    if not self._local_or_token(): return self._json(401, {"error": "reports come from the deck (or X-Deck-Token)"})
                    r = deck.roadinfo.report(body.get("kind")); deck.toast(r.get("message") or r.get("error")); return self._json(200, r)
                if self.path.startswith("/bimo/"):                              # BIMO: talk / say / quick controls - local or deck token only
                    if not self._local_or_token(): return self._json(401, {"error": "BIMO control is local to the deck (or X-Deck-Token)"})
                    if self.path.startswith("/bimo/converse"):               # the display's BIMO chat / "Hey BIMO": his brain, else the deck's mind as him; every exchange trains him
                        return self._json(200, deck.bimo.converse(body.get("text") or body.get("message"), speak=bool(body.get("speak")), surface=str(body.get("surface") or "deck"),
                                                                  mind=lambda t: deck.voice.ask(t), say=deck.voice.say))
                    if self.path.startswith("/bimo/chat"): return self._json(200, deck.bimo.chat(body.get("message") or body.get("text"), bool(body.get("speak"))))
                    if self.path.startswith("/bimo/say"): return self._json(200, deck.bimo.say(body.get("text") or ""))
                    if self.path.startswith("/bimo/act"): return self._json(200, deck.bimo.act(str(body.get("name") or "")))
                    if self.path.startswith("/bimo/broll"):                   # the director scripts his b-roll (bimo.py, his tools/broll.py)
                        # {brief, channel?, minutes?, run?} -> a beat list from the mind (run=true sends it) | {script} -> sent as is |
                        # {start: {channel, minutes, power}} = his unscripted show | {stop: true} -> stopped, beat log filed | {file_log: true}
                        if body.get("stop"):
                            r = deck.bimo.broll({"stop": True})
                            st = deck.bimo.broll_status()
                            try: r["filed"] = deck.studio.broll_log(st) if st.get("ok") else None
                            except Exception as e: r["filed"] = {"error": str(e)[:120]}
                            return self._json(200, r)
                        if body.get("file_log"):
                            try: return self._json(200, {"ok": True, "filed": deck.studio.broll_log(deck.bimo.broll_status())})
                            except Exception as e: return self._json(200, {"ok": False, "error": str(e)[:160]})
                        if isinstance(body.get("start"), dict): return self._json(200, deck.bimo.broll({"start": body["start"]}))
                        mins = body.get("minutes") or 10
                        if body.get("brief"):
                            quiet = lambda t: str(http_json(deck.voice.pc("mind") + "/v1/chat/completions", timeout=240,
                                                            body={"messages": [{"role": "user", "content": t}], "max_tokens": 1200})["choices"][0]["message"].get("content") or "")
                            plan = deck.bimo.broll_plan(body["brief"], quiet, str(body.get("channel") or ""), mins)
                            if not body.get("run"): return self._json(200, plan)
                            sc = plan["script"]
                        else:
                            sc = deck.bimo.broll_clean(body.get("script"))
                            if not sc: return self._json(400, {"ok": False, "error": "script.beats: none his side knows (" + ", ".join(deck.bimo.BEATS) + ")"})
                        r = deck.bimo.broll({"script": sc, "minutes": max(0, min(240, float(body.get("show_minutes") or 0)))})
                        r["script"] = sc
                        return self._json(200, r)
                    return self._json(404, {"error": "POST /bimo/converse | /bimo/chat | /bimo/say | /bimo/act | /bimo/broll"})
                if self.path.startswith("/screen"): return self._json(200, screen.update(body))   # {level} | {preset: day|night|auto}
                if self.path.startswith("/gev/settings"): return self._json(200, {"ok": True, "settings": deck.nav.set_settings(body)})
                if self.path.startswith("/phone_screen"):                     # {on: bool}: the DeckD app's "Second screen" switch -> phone_screen.py
                    # the phone itself may switch its own second screen without the deck token: it is the hotspot, i.e. this Pi's
                    # default gateway (the DeckD app often has no token saved; the request was refused and the switch flipped back)
                    peer = self.client_address[0]
                    try: gw = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=3).stdout.split()[2]
                    except Exception: gw = ""
                    import ipaddress as _ip
                    try: own_net = _ip.ip_address(peer) in _ip.ip_network("100.64.0.0/10") or _ip.ip_address(peer).is_private   # Tailscale, home LAN, hotspot
                    except ValueError: own_net = False
                    # the second screen's switch is accepted from the deck's own networks without the token (the DeckD app often
                    # has none saved): it can only show the owner's paired phone on the owner's display
                    if not (self._local_or_token() or peer == gw or own_net):
                        print("phone_screen: refused %s (no deck token, not the hotspot gateway %s)" % (peer, gw), flush=True); return self._json(401, {"error": "X-Deck-Token"})
                    print("phone_screen: %s from %s" % ("on" if body.get("on") else "off", peer), flush=True)
                    pth = os.path.expanduser("~/.config/cyberdeck/phone_screen.json"); os.makedirs(os.path.dirname(pth), exist_ok=True)
                    with open(pth, "w") as f: json.dump({"on": bool(body.get("on"))}, f)
                    return self._json(200, {"ok": True, "on": bool(body.get("on"))})
                if self.path.startswith("/programs/"):                         # /programs/<name>/start | stop
                    parts = self.path.split("?")[0].strip("/").split("/")
                    if len(parts) == 3 and parts[2] in ("start", "stop"):
                        r = deck.programs.start(parts[1]) if parts[2] == "start" else deck.programs.stop(parts[1]); deck.toast(r.get("message") or r.get("error")); return self._json(200 if r.get("ok") else 400, r)
                    return self._json(400, {"error": "POST /programs/<name>/start or /stop"})
                if self.path.startswith("/ui/tab"):                              # {tab: stats|radar|...} and/or {page: next|prev|<n>}: the window follows; {report: <tab>} from the window itself
                    if not self._local_or_token(): return self._json(401, {"error": "the window is driven from the deck (or X-Deck-Token)"})
                    if body.get("report") is not None: deck.state.set("ui.current", str(body.get("report"))[:16]); return self._json(200, {"ok": True})
                    cur = deck.state.get("ui.tab") or {}
                    req = {"tab": str(body.get("tab") or (qs.get("tab") or [""])[0] or "")[:16], "page": body.get("page"), "n": int(cur.get("n") or 0) + 1, "t": time.time()}
                    deck.state.set("ui.tab", req); return self._json(200, {"ok": True, **req})
                if self.path.startswith("/display/"):                            # the BIMO display: /display/link {host?, output?} | /display/unlink
                    if not self._local_or_token(): return self._json(401, {"error": "the display link is driven from the deck (or X-Deck-Token)"})
                    if self.path.startswith("/display/link"): r = deck.display.link(str(body.get("host") or "").strip()[:64], str(body.get("output") or "").strip()[:24])
                    elif self.path.startswith("/display/unlink"): r = deck.display.unlink()
                    else: r = {"ok": False, "error": "POST /display/link or /display/unlink"}
                    deck.toast(r.get("message") or r.get("error")); return self._json(200 if r.get("ok") else 400, r)
                if self.path.startswith("/phone/sensors"):                      # DeckD's Phone sensors service; needs the deck token unless it comes from this Pi
                    ip = self.client_address[0]
                    if deck.token and ip not in ("127.0.0.1", "::1") and self.headers.get("X-Deck-Token", "") != deck.token: return self._json(401, {"error": "X-Deck-Token required"})
                    return self._json(200, deck.phone_sensors(body, ip))
                if self.path.startswith("/gev/tool"):                         # the globe's tools, or the deck's, for scripts and the mind's helpers
                    name = str(body.get("name") or "")
                    if not name: return self._json(400, {"error": "name required"})
                    return self._json(200, deck.run_tool(name, body.get("arguments") or {}))
                self._json(404, {})
        port = int(self.cfg.get("window", {}).get("port") or 8130)
        ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    d = Deck(); d.start()
    print("cyberdeck %s: window on :%s, GIGA on %s" % (VERSION, d.cfg.get("window", {}).get("port", 8130), d.giga.port() or "(not found yet)"), flush=True)
    while True: time.sleep(60)
