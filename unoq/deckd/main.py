#!/usr/bin/env python3
"""deckd - the AI Cyberdeck service on the UNO Q. Run:  python3 main.py   (install.sh sets it up as a systemd service)."""
import os, sys, json, time, threading, subprocess, hmac, urllib.request
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core import load_config, State, SysMon
from links import Gauge, GigaLink
from sensors import Sensors
from stats import StatsFeed
from uinput import UInput
from netserver import NetServer
from dashboard import Renderer
from brain import Brain, Voice
from ota import Ota
from apps import Apps
from avsat import AV
from urllib.parse import urlparse, parse_qs

VERSION = "0.1"


class Deck:
    def __init__(self):
        self.cfg = load_config(); self.state = State()
        self.state.set("ui.page", self.cfg["ui"]["start_page"]); self.state.set("ui.theme", self.cfg["ui"]["theme"]); self.state.set("version", VERSION)
        self.uinput = UInput(); self.state.set("links.input", "uinput" if self.uinput.ok else "usb hid only (%s)" % self.uinput.error)
        self.giga = GigaLink(self.cfg, self.state); self.giga.uinput = self.uinput
        self.net = NetServer(self.cfg, self.state, self.giga, self.uinput)
        self.av = AV(self.cfg, self.state); self.av.on_button = self.on_av_button
        self.voice = Voice(self.cfg, self.state, self.av); self.brain = Brain(self.cfg, self.state, self.on_reply, self.av)
        self.gauge = Gauge(self.cfg, self.state, lambda: self.renderer.render()); self.gauge.net = self.net
        self.ota = Ota(self.cfg, self.state, self.gauge, self.net, self.av); self.renderer = Renderer(self.cfg, self.state, self.ota)
        self.apps = Apps(self.cfg, self.state, self.ota, self.giga, self.av); self.renderer.av = self.av
        self.giga.on_event = self.on_event; self.giga.on_audio = self.on_audio
        self.stats = StatsFeed(self.cfg, self.state, self.giga)

    def start(self):
        SysMon(self.state).start(); Sensors(self.cfg, self.state).start(); self.av.start(); self.giga.start(); self.net.start(); self.gauge.start(); self.stats.start()
        threading.Thread(target=self.housekeeping, daemon=True).start()
        threading.Thread(target=self.brain.set_profile, args=(self.cfg["ai"]["default_profile"],), daemon=True).start()

    def housekeeping(self):
        while True:
            if self.state.get("links.giga") and not self.giga.labels_sent:
                self.giga.labels_sent = True; self.giga.labels(self.cfg.get("buttons", [])); self.apps.push_launcher()
            if self.state.get("links.giga"):
                ai = self.state.get("ai", {}); self.giga.status("%s: %s" % (ai.get("profile") or "ai", ai.get("status", "")))
            time.sleep(2)

    def toast(self, text): self.state.set("ui.toast", (text, time.time()))

    # ---- events from the GIGA
    def on_reply(self, text, final):
        self.giga.reply(text[-560:])
        if final and self.cfg["voice"].get("speak_replies", True): threading.Thread(target=self.voice.say, args=(text,), daemon=True).start()

    def on_audio(self, mode, pcm, rate):
        text = self.voice.transcribe(pcm, rate)
        if not text: self.giga.reply("(nothing heard)"); return
        if mode == "DICTATE": self.giga.reply(text); self.giga.type_text(text + self.cfg["voice"].get("dictate_append", " "))
        else: self.state.set("ui.page", "chat"); self.brain.ask(text)

    def on_av_button(self, kind):
        """the satellite's BOOT button: hold = talk, single tap = look at this, double tap = stop speaking"""
        if kind == "long": self.voice.stop(); return
        if kind == "short": return                                        # a recording too short to be speech
        if kind == "voice":
            self.voice.stop()
            try: pcm, rate = self.av.recording()
            except OSError as e: self.state.chat_add("system", "microphone unreachable: %s" % e); return
            self.state.set("ui.page", "chat"); self.on_audio(self.cfg.get("av", {}).get("button_mode", "ASK"), pcm, rate); return
        self.state.set("ui.page", "chat"); self.brain.snapshot(self.cfg.get("av", {}).get("button_prompt", "Describe what you see."))

    def on_event(self, kind, arg):
        if kind == "BTN":
            try: b = self.cfg["buttons"][int(arg)]
            except (ValueError, IndexError): return
            self.action(b.get("action", ""))
        elif kind == "TTS_STOP": self.voice.stop()
        elif kind == "APP": self.apps.launch(arg)
        elif kind == "TILE":                                                  # a tapped stats tile runs the action from config.yaml, if it has one
            p, _, t = arg.partition(","); act = self.stats.tile_action(p, t)
            if act: self.action(act)
        elif kind == "STATS": self.state.set("ui.stats_page", arg)
        elif kind == "VOL":                                                   # VOL - / VOL + on the VOICE page: the Pi 5's one speaker level
            msg = self.stats.radar.event("VOLUP" if arg.upper().startswith("UP") else "VOLDN")
            if msg: self.toast(msg)
        elif kind == "RADAR":                                                 # the RADAR page buttons: MUTE / TEST / CLEAR
            msg = self.stats.radar.event(arg)
            if msg: self.toast(msg)

    def action(self, act):
        verb, _, arg = act.partition(":")
        if verb == "page":
            pages = self.cfg["ui"]["pages"]; cur = self.state.get("ui.page")
            self.state.set("ui.page", pages[(pages.index(cur) + 1) % len(pages)] if arg == "next" and cur in pages else arg)
        elif verb == "theme":
            names = list(self.cfg["themes"]); cur = self.state.get("ui.theme")
            self.state.set("ui.theme", names[(names.index(cur) + 1) % len(names)] if arg == "next" and cur in names else arg)
        elif verb == "profile": self.toast("loading " + arg); self.brain.set_profile(arg)
        elif verb == "ai":
            sub, _, rest = arg.partition(":")
            if sub == "new_chat": self.brain.new_chat()
            elif sub == "ask": self.state.set("ui.page", "chat"); self.brain.ask(rest)
        elif verb == "vision": self.state.set("ui.page", "chat"); self.brain.snapshot(arg.partition(":")[2])
        elif verb == "tts":
            sub, _, rest = arg.partition(":")
            if sub == "mute": m = not self.state.get("voice.muted"); self.state.set("voice.muted", m); self.voice.stop(); self.toast("voice muted" if m else "voice on")
            elif sub == "say": self.voice.say(rest)
        elif verb == "type": self.giga.type_text(arg)
        elif verb == "key":
            u, _, m = arg.partition(","); self.giga.key(int(u, 16), int(m or "0", 16))
        elif verb == "router":                                            # drive the Pi's request router, e.g. router:model:7b
            sub, _, rest = arg.partition(":")
            base = str(self.cfg.get("router", {}).get("url") or "http://deckhub:8100").rstrip("/")
            if sub == "model":
                self.toast("loading " + rest)
                def switch():
                    try:
                        req = urllib.request.Request(base + "/models/switch", json.dumps({"name": rest}).encode(), {"Content-Type": "application/json"})
                        with urllib.request.urlopen(req, timeout=300) as r: d = json.load(r)
                        self.toast(d.get("message", "switched")); self.state.set("ai.local_model", d.get("current"))
                    except Exception as e: self.toast("switch failed: %s" % str(e)[:40])
                threading.Thread(target=switch, daemon=True).start()
        elif verb == "shell": subprocess.Popen(arg, shell=True)
        elif verb == "service" and arg == "restart_ai": self.toast("restarting the model"); self.brain.set_profile(self.brain.profile or self.cfg["ai"]["default_profile"])
        elif verb == "reload": self.reload()
        else: return False
        return True

    def reload(self):
        new = load_config()
        for k in [k for k in self.cfg if k not in new]: self.cfg.pop(k, None)
        self.cfg.update(new); self.giga.labels_sent = False; self.giga.stats_sent = False                  # keys are replaced one by one, never all missing at once; self.toast("configuration reloaded")


PAGE = """<!doctype html><meta name=viewport content="width=device-width"><title>AI Cyberdeck</title>
<body style="background:#0a0e14;color:#e8eef4;font-family:sans-serif;max-width:820px;margin:auto;padding:10px">
<img id=f src=/frame.jpg style="width:100%;border-radius:8px"><form onsubmit="ask();return false" style="display:flex;gap:6px;margin-top:8px">
<input id=q placeholder="ask the deck..." style="flex:1;padding:10px;background:#151c26;color:inherit;border:0;border-radius:6px"><input id=t placeholder=token size=8 style="padding:10px;background:#151c26;color:inherit;border:0;border-radius:6px"><button>ask</button></form>
<script>setInterval(()=>{f.src='/frame.jpg?token='+encodeURIComponent(t.value)+'&'+Date.now()},700);function ask(){fetch('/ask',{method:'POST',headers:{'X-Deck-Token':t.value},body:JSON.stringify({text:q.value})});q.value=''}</script>"""


def make_handler(deck):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)): body = json.dumps(body)
            if isinstance(body, str): body = body.encode()
            try: self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError): pass          # the client gave up waiting: nothing to tell it
        def _token_ok(self, given):
            token = str(deck.cfg["api"].get("token") or "")
            return bool(token) and hmac.compare_digest(str(given).encode("utf-8", "replace"), token.encode("utf-8", "replace"))
        def _given(self):
            return self.headers.get("X-Deck-Token") or parse_qs(urlparse(self.path).query).get("token", [""])[0]
        def _local(self):
            if self.client_address[0] not in ("127.0.0.1", "::1"): return False
            # A web page open in the deck's own browser also connects from 127.0.0.1. It cannot send a custom header to another
            # origin without a CORS preflight (which is never answered), and its Origin names the other site - so a local caller
            # must send X-Deck-Token (any value) and must not come from a foreign page.
            origin = self.headers.get("Origin")
            if origin and urlparse(origin).netloc != (self.headers.get("Host") or ""): return False
            return self.headers.get("X-Deck-Token") is not None
        def _allowed(self):
            return self._local() or self._token_ok(self._given())
        def _may_read(self):                                              # pictures and state: local readers, or the token
            if not deck.cfg["api"].get("token") or self.client_address[0] in ("127.0.0.1", "::1"): return True
            return self._token_ok(self._given())
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                try:
                    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web.html"), "rb") as f: self._send(200, f.read(), "text/html; charset=utf-8")
                except OSError: self._send(200, PAGE, "text/html")
            elif path == "/health": self._send(200, {"ok": True, "version": VERSION})
            elif not self._may_read(): self._send(403, {"error": "send api.token as X-Deck-Token or ?token="})
            elif path == "/apps": self._send(200, deck.apps.status())
            elif path == "/camera.jpg":
                try: self._send(200, deck.av.jpeg(max_age=0.5), "image/jpeg")
                except (OSError, ValueError): self._send(503, {"error": "camera offline"})
            elif path == "/frame.jpg": self._send(200, deck.gauge.last_jpeg or b"", "image/jpeg")
            elif path == "/state": self._send(200, deck.state.to_json())
            elif path == "/ota": self._send(200, deck.ota.status())
            else: self._send(404, {"error": "not found"})
        def do_POST(self):
            if not self._allowed(): self._send(403, {"error": "set api.token in config.yaml and send it as X-Deck-Token"}); return
            n = int(self.headers.get("Content-Length") or 0)
            if n > 64 * 1024 * 1024: self._send(413, {"error": "too large"}); return
            raw = self.rfile.read(n); path = self.path.split("?")[0]
            if path == "/listen":                                         # record from the satellite's microphone and run the voice pipeline
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                def listen():
                    try: pcm, rate = deck.av.record(int(q.get("ms", 5000)))
                    except (OSError, ValueError) as e: deck.state.chat_add("system", "microphone unreachable: %s" % e); return
                    deck.state.set("ui.page", "chat"); deck.on_audio(q.get("mode", "ASK").upper(), pcm, rate)
                threading.Thread(target=listen, daemon=True).start(); self._send(200, {"ok": True}); return
            if path == "/voice":                                          # a WAV (16-bit mono) through the same pipeline as the GIGA's microphone: ?mode=ASK|DICTATE
                import io, wave
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                try:
                    with wave.open(io.BytesIO(raw)) as w: pcm, rate = w.readframes(w.getnframes()), w.getframerate()
                except (wave.Error, EOFError): self._send(400, {"error": "16-bit mono WAV expected"}); return
                threading.Thread(target=deck.on_audio, args=(q.get("mode", "ASK").upper(), pcm, rate), daemon=True).start(); self._send(200, {"ok": True}); return
            if path == "/apps/upload":
                q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                try: self._send(200, {"ok": True, "app": deck.apps.save(q.get("name", "app"), q.get("target", "linux"), q.get("filename", "app.bin"), raw, q.get("offset") or None)})
                except ValueError as e: self._send(400, {"error": str(e)})
                return
            if path.startswith("/ota/"):
                ok, msg = deck.ota.start(path[5:], raw)
                if ok and path[5:] in ("giga", "gauge", "mcu"): deck.apps.save("Stock " + path[5:] + " firmware", path[5:], "stock-" + path[5:] + (".tar.gz" if path[5:] == "mcu" else ".bin"), raw, stock=True)
                ok, msg = ok, msg; self._send(200 if ok else 409, {"ok": ok, "message": msg}); return
            try: body = json.loads(raw or b"{}")
            except ValueError: self._send(400, {"error": "bad json"}); return
            if path == "/ask": threading.Thread(target=deck.brain.ask, args=(str(body.get("text", "")),), daemon=True).start(); self._send(200, {"ok": True})
            elif path == "/action": self._send(200, {"ok": bool(deck.action(str(body.get("action", ""))))})
            elif path == "/say": threading.Thread(target=deck.voice.say, args=(str(body.get("text", "")),), daemon=True).start(); self._send(200, {"ok": True})
            elif path == "/type": deck.giga.type_text(str(body.get("text", ""))); self._send(200, {"ok": True})
            elif path == "/apps/launch": ok, msg = deck.apps.launch(str(body.get("id", ""))); self._send(200, {"ok": ok, "message": msg})
            elif path == "/apps/stop": deck.apps.stop(); self._send(200, {"ok": True})
            elif path == "/apps/delete": deck.apps.delete(str(body.get("id", ""))); self._send(200, {"ok": True})
            elif path == "/reload": deck.reload(); self._send(200, {"ok": True})
            else: self._send(404, {"error": "not found"})
    return Handler


def main():
    deck = Deck(); deck.start()
    api = deck.cfg["api"]; srv = ThreadingHTTPServer((api.get("host", "0.0.0.0"), int(api.get("port", 8080))), make_handler(deck))
    print("deckd %s  http://%s:%s/" % (VERSION, api.get("host"), api.get("port")), flush=True)
    try: srv.serve_forever()
    except KeyboardInterrupt: pass
    finally: deck.brain.stop_server()


if __name__ == "__main__": main()
