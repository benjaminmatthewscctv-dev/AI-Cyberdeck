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

The window (chromium, :8130) and the GIGA render the same state: `stats.pages` and `radar_view`, built here by the very same
stats.py / radar.py that deckd uses. Actions are the same verbs everywhere (RADAR buttons, VOL, macro buttons).
Run:  python3 cyberdeck.py        config: cyberdeck.yaml beside it (local overrides in ~/.config/cyberdeck/config.yaml)
"""
import base64, glob, json, os, queue, re, subprocess, sys, tempfile, threading, time, urllib.request, urllib.error, wave
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import yaml
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from core import State
from stats import StatsFeed
try: import serial
except ImportError: serial = None

VERSION = "0.1"
NAMES = {"pi": "cyberdeck", "giga": "cyberbuff", "unoq": "deck hub", "nano": "Rad"}


def load_config():
    cfg = yaml.safe_load(open(os.path.join(HERE, "cyberdeck.yaml"), encoding="utf-8")) or {}
    p = os.path.expanduser("~/.config/cyberdeck/config.yaml")
    if os.path.exists(p):
        for k, v in (yaml.safe_load(open(p, encoding="utf-8")) or {}).items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict): cfg[k].update(v)
            else: cfg[k] = v
    return cfg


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

    def port(self):
        pat = str(self.cfg.get("giga", {}).get("port") or "/dev/serial/by-id/usb-Arduino_Giga_*-if01")
        hits = sorted(glob.glob(pat)); return os.path.realpath(hits[0]) if hits else ""

    def handle(self, line):
        kind, _, rest = line.partition(",")
        try:
            if kind == "A":
                if self._rec_mode: self._rec += base64.b64decode(rest)
            elif kind == "G":
                f = rest.split(",")
                if len(f) >= 9:
                    g = {"fix": int(f[0]), "lat": float(f[1]), "lon": float(f[2]), "alt": float(f[3]), "sats": int(f[4]), "knots": float(f[5]), "course": float(f[6]),
                         "utc": f[7], "date": f[8], "mph": float(f[5]) * 1.15078, "kmh": float(f[5]) * 1.852, "alt_ft": float(f[3]) * 3.28084, "source": "giga"}
                    if len(f) >= 11: g["visible"] = int(f[9]); g["hdop"] = float(f[10])
                    self.state.update("gps_giga", g)
                    if self.state.get("gps.source") != "uno-q": self.state.update("gps", g)
            elif kind == "V":
                f = rest.split(",")
                if f[0] == "START": self._rec_mode = f[1] if len(f) > 1 else "ASK"; self._rate = int(f[2]) if len(f) > 2 else 16000; self._rec = bytearray(); self.state.set("voice.status", "listening")
                elif f[0] == "STOP" and self._rec_mode:
                    mode, pcm = self._rec_mode, bytes(self._rec); self._rec_mode = None; self._rec = bytearray()
                    threading.Thread(target=self.on_audio, args=(mode, pcm, self._rate), daemon=True).start()
            elif kind == "E":
                k, _, arg = rest.partition(","); threading.Thread(target=self.on_event, args=(k, arg), daemon=True).start()
            elif kind == "D":
                f = rest.split(",", 5)
                if len(f) >= 6 and f[0] == "gps": self.state.update("giga_gps", {"locked": f[1] == "1", "port": f[2], "baud": int(f[3]), "sentences": int(f[4]), "raw_bytes": int(f[5])})
            elif kind == "H": self.state.set("links.giga_version", rest); self.labels_sent = False; self.stats_sent = False
        except (ValueError, IndexError) as e: self.state.set("links.giga_note", "bad line: %s" % str(e)[:60])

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
        for k in ("thermo", "move", "gps"):
            if isinstance(d.get(k), dict):
                self.state.update(k, d[k])
                if k == "gps": self.state.set("gps.source", "uno-q")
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

    def run(self):
        while True:
            try: self.worker()
            except Exception as e: self.state.set("links.worker", False); self.state.set("links.mcu_error", str(e)[:60])
            try: self.pi()
            except Exception: pass
            time.sleep(1.0)


# ---------------------------------------------------------------- voice: the PC's ears, BIMO's mind, BIMO's voice, this Pi's speaker
class Voice:
    def __init__(self, cfg, state, giga): self.cfg = cfg; self.state = state; self.giga = giga; self.player = None; self.lock = threading.Lock()
    def pc(self, key): return str(self.cfg.get("pc", {}).get(key) or "").rstrip("/")

    def transcribe(self, pcm, rate):
        if len(pcm) < rate // 2: return ""
        self.state.set("voice.status", "transcribing")
        try: return str(http_json(self.pc("stt"), body=pcm, timeout=60).get("text") or "").strip()
        except Exception as e: self.state.set("voice.error", "stt: %s" % str(e)[:60]); return ""

    def ask(self, text):
        self.state.chat_add("user", text); self.state.set("ai.status", "thinking"); self.state.set("ui.page", "chat")
        body = {"messages": [{"role": "user", "content": text}], "max_tokens": 320, "user": str(self.cfg.get("speaker") or "")}
        try:
            d = http_json(self.pc("mind") + "/v1/chat/completions", body=body, headers={"X-BiMo-Surface": "deck", "X-BiMo-Speaker": str(self.cfg.get("speaker") or "")}, timeout=240)
            reply = str(d["choices"][0]["message"]["content"]).strip()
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


# ---------------------------------------------------------------- the app
class Deck:
    def __init__(self):
        self.cfg = load_config(); self.state = State(); self.state.set("names", NAMES); self.state.set("version", VERSION)
        self.giga = Giga(self.cfg, self.state, self.on_event, self.on_audio)
        self.voice = Voice(self.cfg, self.state, self.giga)
        self.stats = StatsFeed(self.cfg, self.state, self.giga)
        self.sources = Sources(self.cfg, self.state)

    def start(self):
        self.giga.start(); self.sources.start(); self.stats.start()
        threading.Thread(target=self.housekeeping, daemon=True).start()
        threading.Thread(target=self.serve, daemon=True).start()

    def housekeeping(self):
        while True:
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
        if verb == "tts" and arg == "mute": m = not self.state.get("voice.muted"); self.state.set("voice.muted", m); self.voice.stop(); return self.toast("voice muted" if m else "voice on")
        if verb == "sh":
            out = subprocess.run(arg, shell=True, capture_output=True, text=True, timeout=60).stdout.strip()[-300:]; return self.toast(out or "done")

    def toast(self, text):
        if text: self.state.set("ui.toast", (text, time.time())); self.giga.status(str(text)[:60])

    # ---- the window
    def view(self):
        s = self.state.snapshot() if hasattr(self.state, "snapshot") else {}
        return {"ok": True, "names": NAMES, "version": VERSION, "pages": (s.get("stats") or {}).get("pages") or [], "radar": s.get("radar_view") or {},
                "links": s.get("links") or {}, "ai": s.get("ai") or {}, "voice": {k: (s.get("voice") or {}).get(k) for k in ("status", "muted", "error")},
                "chat": (s.get("chat") or [])[-6:], "toast": (s.get("ui") or {}).get("toast"), "deck_net": self.deck_net(), "t": time.time()}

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
            def do_GET(self):
                if self.path in ("/", "/index.html"):
                    try: body = open(os.path.join(HERE, "front.html"), "rb").read()
                    except OSError: return self._json(404, {"error": "front.html missing"})
                    self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
                if self.path.startswith("/state"): return self._json(200, deck.view())
                self._json(404, {"error": "GET / or /state; POST /action {verb} or /ask {text}"})
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                try: body = json.loads(self.rfile.read(n) or b"{}")
                except ValueError: body = {}
                if self.path.startswith("/action"):
                    verb = str(body.get("verb") or "").upper()
                    if verb in ("VOLUP", "VOLDN", "MUTE", "TEST", "FALSE", "CLEAR"): return self._json(200, {"ok": True, "message": deck.stats.radar.event(verb)})
                    if verb == "STOP": deck.voice.stop(); return self._json(200, {"ok": True, "message": "stopped"})
                    return self._json(400, {"error": "unknown verb"})
                if self.path.startswith("/ask"):
                    text = str(body.get("text") or "").strip()
                    if not text: return self._json(400, {"error": "text required"})
                    threading.Thread(target=deck.voice.ask, args=(text,), daemon=True).start(); return self._json(200, {"ok": True})
                self._json(404, {})
        port = int(self.cfg.get("window", {}).get("port") or 8130)
        ThreadingHTTPServer(("0.0.0.0", port), H).serve_forever()


if __name__ == "__main__":
    d = Deck(); d.start()
    print("cyberdeck %s: window on :%s, GIGA on %s" % (VERSION, d.cfg.get("window", {}).get("port", 8130), d.giga.port() or "(not found yet)"), flush=True)
    while True: time.sleep(60)
