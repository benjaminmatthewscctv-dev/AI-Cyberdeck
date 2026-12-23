"""BIMO on the cyberdeck (owner 2026-10-20: "add the bimo admin dashboard to the cyberdeck tabs to control bimo and talk to him").

BIMO's admin panel lives on his Pi (:8100, control/panel.py in E:\\BiMo) behind his own login guard (control/webguard.py): from
anywhere but his Pi and the workstation a request needs an X-BiMo-Token. The deck holds a token of its own, kind "cyberdeck",
issued on his Pi with webguard.issue and written straight to ~/.config/cyberdeck/bimo.token (0600) - never in the repo or the
config. Changing BIMO's password revokes it.

  Bimo.proxy()   127.0.0.1:8140 -> his whole panel, every method, token added. The BIMO tab frames it. Loopback only: nothing
                 on the deck's networks can reach BIMO through the deck.
  Bimo.chat()    his brain (POST /p/8092/chat {message, speaker}) -> {text}; speak=True also has him say it (/p/8094/say)
  Bimo.act()     the quick controls: drive on / off, e-stop, clear (bimod :8081)
  Bimo.status()  /p/8092/status (his brain's view of himself), short timeout

Addresses come from cyberdeck.yaml `bimo.urls` (Tailscale first, home LAN second); the last one that answered is tried first.
"""
import json
import threading, os, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ACTIONS = {"drive_on": (8081, "/drive/on"), "drive_off": (8081, "/drive/off"), "estop": (8081, "/estop"), "clear": (8081, "/clear")}
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade",
       "set-cookie", "content-length", "x-frame-options", "content-security-policy"}


class Bimo:
    def __init__(self, cfg):
        c = cfg.get("bimo") or {}
        self.urls = [u.rstrip("/") for u in (c.get("urls") or ["http://100.81.177.23:8100", "http://192.168.1.175:8100"])]
        self.token_file = os.path.expanduser(c.get("token_file") or "~/.config/cyberdeck/bimo.token")
        self.proxy_port = int(c.get("proxy_port") or 8140)
        self.speaker = str(c.get("speaker") or "deck")
        self.good = 0; self.last_err = ""; self.last_ok = 0.0
        self.brain_url = str(c.get("brain_url") or "http://100.101.188.108:8121").rstrip("/")   # his mind's /deck/exchange (the dataset feed)
        self.log_path = os.path.expanduser(c.get("exchanges") or "~/.config/cyberdeck/bimo_exchanges.jsonl")
        self.queue = []; self.qlock = threading.Lock(); self.fed = 0
        threading.Thread(target=self._flush_timer, daemon=True).start()

    def _flush_timer(self):
        while True:
            time.sleep(60)
            if self.queue: self.flush()

    def token(self):
        try: return open(self.token_file).read().strip()
        except OSError: return ""

    def _open(self, path, data=None, method=None, headers=None, timeout=8):
        """One request to his panel at `path` (e.g. /p/8092/chat), trying the last good address first."""
        tok = self.token()
        if not tok: raise RuntimeError("no BIMO token on this Pi (%s)" % self.token_file)
        order = [self.good] + [i for i in range(len(self.urls)) if i != self.good]
        err = None
        for i in order:
            h = dict(headers or {}); h["X-BiMo-Token"] = tok
            req = urllib.request.Request(self.urls[i] + path, data=data, method=method, headers=h)
            try:
                r = urllib.request.urlopen(req, timeout=timeout)
                self.good = i; self.last_ok = time.time(); self.last_err = ""
                return r
            except urllib.error.HTTPError as e:
                self.good = i; self.last_ok = time.time(); return e            # he answered: an HTTP error is his answer
            except Exception as e:
                err = e
        self.last_err = str(err)[:120]
        raise RuntimeError("BIMO unreachable: %s" % self.last_err)

    def _json(self, port, path, body=None, timeout=8):
        data = None if body is None else json.dumps(body).encode()
        r = self._open("/p/%d%s" % (port, path), data=data, method="POST" if body is not None else "GET",
                       headers={"Content-Type": "application/json"} if body is not None else None, timeout=timeout)
        raw = r.read().decode(errors="replace")
        try: return json.loads(raw or "{}")
        except ValueError: return {"raw": raw[:300], "status": getattr(r, "status", None)}

    def status(self):
        try: return {"ok": True, "status": self._json(8092, "/status", timeout=4), "via": self.urls[self.good]}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

    def chat(self, message, speak=False):
        message = str(message or "").strip()[:2000]
        if not message: return {"ok": False, "error": "message required"}
        try: r = self._json(8092, "/chat", {"message": message, "speaker": self.speaker}, timeout=90)
        except Exception as e: return {"ok": False, "error": str(e)[:160]}
        text = r.get("text")
        if speak and text:
            try: self._json(8094, "/say", {"text": text}, timeout=10)
            except Exception as e: r["say_error"] = str(e)[:120]
        return {"ok": bool(text), "text": text, "route": r.get("route"), "error": r.get("error")}

    # ---- conversation that trains him: the display's BIMO chat, "Hey BIMO" on the phone ----
    def converse(self, text, speak=False, surface="deck", mind=None, say=None):
        """One turn with BIMO as the owner: his brain (his Pi, speaker "owner") when it answers, else the deck's mind wearing his
        personality (mind(text) -> reply). Either way the exchange is appended to ~/.config/cyberdeck/bimo_exchanges.jsonl and
        POSTed to his mind's /deck/exchange (bimo.brain_url, the dataset his model is built from); failed posts are retried."""
        text = str(text or "").strip()[:2000]
        if not text: return {"ok": False, "error": "text required"}
        reply, via = "", ""
        try:
            r = self._json(8092, "/chat", {"message": text, "speaker": "owner", "surface": surface}, timeout=90)
            reply = str(r.get("text") or "").strip(); via = "brain" if reply else ""
        except Exception as e: self.last_err = str(e)[:120]
        if not reply and mind:
            try: reply = str(mind(text) or "").strip(); via = "mind"
            except Exception as e: return {"ok": False, "error": "no brain, no mind: %s" % str(e)[:120]}
        if not reply: return {"ok": False, "error": "BIMO did not answer (%s)" % (self.last_err or "no reply")}
        if speak and say and via == "brain": threading.Thread(target=say, args=(reply,), daemon=True).start()   # the mind path already speaks
        self.record(text, reply, surface)
        return {"ok": True, "text": reply, "via": via}

    def record(self, user, assistant, where="deck"):
        row = {"t": time.time(), "where": where, "speaker": "owner", "user": user, "assistant": assistant}
        try:
            os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as f: f.write(json.dumps(row, ensure_ascii=False) + chr(10))
        except OSError: pass
        with self.qlock: self.queue.append(row)
        threading.Thread(target=self.flush, daemon=True).start()

    def flush(self):
        """POST queued exchanges to his mind's /deck/exchange; what fails stays queued (retried on the next exchange or by the timer)"""
        if not self.brain_url or not self.qlock.acquire(timeout=0.5): return
        try:
            while self.queue:
                row = self.queue[0]
                hdr = {"Content-Type": "application/json"}
                tok = self.token()
                if tok: hdr["X-BiMo-Token"] = tok
                req = urllib.request.Request(self.brain_url + "/deck/exchange", data=json.dumps(row).encode(), headers=hdr, method="POST")
                try: urllib.request.urlopen(req, timeout=8).read(); self.queue.pop(0); self.fed += 1
                except Exception as e: self.last_err = "exchange: %s" % str(e)[:100]; break
            if len(self.queue) > 500: del self.queue[:-500]
        finally: self.qlock.release()

    def say(self, text):
        try: return {"ok": True, **self._json(8094, "/say", {"text": str(text)[:500]}, timeout=10)}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

    # ---- b-roll: the STUDIO director scripts BIMO when filming in public (owner 2026-10-25) ----
    # His side is tools/broll.py behind his panel's /broll: {"script": {beats}} | {"start": {...}} | {"stop": true}, GET = state +
    # the beat log (each beat's start/end time and id). The beats: say {text, face} | roam {s} | auto {s} | spin {deg} | turn {deg}
    # | wiggle | pose | promo | joke | face {expr, s} | wait {s} | shoutout | wrap; any beat may carry "id" and "say".
    BEATS = ("say", "roam", "auto", "spin", "turn", "wiggle", "pose", "promo", "joke", "face", "wait", "shoutout", "wrap")

    def _panel(self, path, body=None, timeout=30):
        data = None if body is None else json.dumps(body).encode()
        r = self._open(path, data=data, method="POST" if body is not None else "GET",
                       headers={"Content-Type": "application/json"} if body is not None else None, timeout=timeout)
        raw = r.read().decode(errors="replace")
        try: return json.loads(raw or "{}")
        except ValueError: return {"raw": raw[:300], "status": getattr(r, "status", None)}

    def broll_status(self):
        try: return {"ok": True, **self._panel("/broll?n=40", timeout=6)}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

    def broll(self, body):
        try: return {"ok": True, **self._panel("/broll", body)}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

    def broll_clean(self, script):
        """keep only beats his side knows, with sane numbers; None when nothing usable is left"""
        if not isinstance(script, dict): return None
        out = []
        for b in (script.get("beats") or [])[:60]:
            if not isinstance(b, dict) or str(b.get("do", "")).lower() not in self.BEATS: continue
            b = {k: v for k, v in b.items() if k in ("do", "id", "text", "say", "face", "s", "deg", "expr", "else")}
            b["do"] = b["do"].lower()
            for k, lo, hi in (("s", 1, 600), ("deg", -720, 720)):
                if k in b:
                    try: b[k] = max(lo, min(hi, float(b[k])))
                    except (TypeError, ValueError): b.pop(k)
            for k in ("text", "say"):
                if k in b: b[k] = str(b[k])[:300]
            out.append(b)
        if not out: return None
        sc = {"beats": out, "loop": bool(script.get("loop"))}
        for k in ("channel", "power", "gap", "shoutouts"):
            if k in script: sc[k] = script[k]
        return sc

    def broll_plan(self, brief, ask, channel="", minutes=10):
        """the director's brief ("park b-roll, plug the channel, a few tricks, wave at people") -> a beat list, written by the
        deck's mind (`ask(prompt) -> text`); a fixed plan when the model's answer is not usable"""
        prompt = ("Write a b-roll script for BIMO, a small rebuilt robot filmed in public for the YouTube channel %s (cool teardowns and "
                  "unique transformations). Brief: %s\nAbout %d minutes. Answer with JSON only: {\"beats\": [...]} where each beat is one of "
                  "{\"do\":\"say\",\"text\":\"...\",\"face\":\"excited|happy|cool|wink|laughing|proud\"}, {\"do\":\"roam\",\"s\":20}, "
                  "{\"do\":\"spin\",\"deg\":360}, {\"do\":\"turn\",\"deg\":90}, {\"do\":\"wiggle\"}, {\"do\":\"pose\"}, {\"do\":\"promo\"}, "
                  "{\"do\":\"joke\"}, {\"do\":\"shoutout\"}, {\"do\":\"wait\",\"s\":3}, {\"do\":\"wrap\"}. Give every beat a short \"id\" "
                  "(shot name). Mix driving (roam) between the tricks and lines, open with a hello, end with wrap. Lines are short and playful."
                  % (channel or "the channel", str(brief)[:600], max(1, int(minutes))))
        sc = None
        try:
            txt = str(ask(prompt) or "")
            a, b = txt.find("{"), txt.rfind("}")
            if a >= 0 and b > a: sc = self.broll_clean(json.loads(txt[a:b + 1]))
        except Exception as e: self.last_err = "broll plan: %s" % str(e)[:100]
        how = "mind"
        if not sc:
            how = "fixed"
            sc = {"beats": [{"id": "hello", "do": "say", "text": "Hey everyone! Follow me for cool teardowns and unique transformations!", "face": "excited"},
                            {"id": "roam1", "do": "roam", "s": 25}, {"id": "spin", "do": "spin", "deg": 360}, {"id": "roam2", "do": "roam", "s": 25},
                            {"id": "people", "do": "shoutout"}, {"id": "dance", "do": "wiggle"}, {"id": "roam3", "do": "roam", "s": 30},
                            {"id": "plug", "do": "promo"}, {"id": "pose", "do": "pose"}, {"id": "wrap", "do": "wrap"}]}
        if channel: sc["channel"] = channel
        return {"ok": True, "script": sc, "how": how}

    def act(self, name):
        if name not in ACTIONS: return {"ok": False, "error": "unknown action; one of " + ", ".join(ACTIONS)}
        port, path = ACTIONS[name]
        try: return {"ok": True, "action": name, "answer": self._json(port, path, timeout=6)}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

    def proxy(self):
        """His whole panel on 127.0.0.1:<proxy_port>, token added; runs in a thread."""
        bimo = self

        class P(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _pass(self):
                n = int(self.headers.get("Content-Length") or 0); data = self.rfile.read(n) if n else None
                fwd = {k: v for k, v in self.headers.items() if k.lower() in ("content-type", "accept", "range", "cache-control")}
                try:
                    r = bimo._open(self.path, data=data, method=self.command, headers=fwd, timeout=120)
                except Exception as e:
                    b = ("<html><body style='background:#000;color:#ccc;font:16px sans-serif;padding:20px'>BIMO is not reachable "
                         "from the deck: %s</body></html>" % str(e)[:200]).encode()
                    self.send_response(502); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(b)))
                    self.end_headers(); self.wfile.write(b); return
                self.send_response(getattr(r, "status", None) or r.getcode())
                for k, v in r.headers.items():
                    if k.lower() not in HOP: self.send_header(k, v)
                self.send_header("Connection", "close"); self.end_headers()
                try:
                    while True:
                        chunk = r.read(16384)
                        if not chunk: break
                        self.wfile.write(chunk); self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError): pass
                finally:
                    try: r.close()
                    except Exception: pass

            do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = _pass

        srv = ThreadingHTTPServer(("127.0.0.1", self.proxy_port), P); srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv
