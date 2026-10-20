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
import json, os, threading, time, urllib.error, urllib.request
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

    def say(self, text):
        try: return {"ok": True, **self._json(8094, "/say", {"text": str(text)[:500]}, timeout=10)}
        except Exception as e: return {"ok": False, "error": str(e)[:160]}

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
