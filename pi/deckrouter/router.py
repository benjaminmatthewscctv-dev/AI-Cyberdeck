#!/usr/bin/env python3
"""deckrouter - the request router on the Raspberry Pi 5.

One OpenAI-compatible endpoint that every device on the deck talks to (the ESP32-C5 display, the UNO Q, the GIGA console, deckd itself).
Each request is sized up and sent to the cheapest backend that can do it:

  local   a coding model on the Pi's own CPU - fast to reach, no network, good for short questions and small edits
  home    the home PC over Tailscale - big models, used when the request is too large or too demanding for the Pi
  worker  the UNO Q, for anything that needs the hardware attached to it (sensors, camera, microphone)

Routing is by measurable properties (prompt size, requested output, images, explicit hints), never by guessing what the user "meant".
A caller can always force a backend: model "local:..." / "home:..." , or {"deck_route": "home"} in the request body.
With {"deck_strict": true} as well, that backend answers or nobody does: no quiet failing over to the other machine.

  GET  /health          what is reachable right now
  GET  /models/local    the local models on this box, and which one is loaded
  POST /models/switch   {"name": "7b"} - point the model server at another local model and restart it
  POST /models/unload   stop the local model and free its memory (VENTUNO Q only)
  GET  /v1/models       the union of the models each reachable backend offers, prefixed by backend
  POST /v1/chat/completions   OpenAI-compatible, streaming or not
  POST /route/explain   the routing decision for a request, without running it
"""
import json, os, subprocess, sys, time, threading, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "router.yaml")


class ClientGone(Exception):
    """the caller hung up mid-answer - says nothing about the backend"""


def load_config(path=None):
    import yaml
    path = path or os.environ.get("DECKROUTER_CONFIG") or DEFAULT_CONFIG
    with open(path, encoding="utf-8") as f: cfg = yaml.safe_load(f)
    user = os.path.expanduser("~/.config/deckrouter/router.yaml")
    if os.path.exists(user):
        with open(user, encoding="utf-8") as f:
            over = yaml.safe_load(f) or {}
        def merge(a, b):
            for k, v in b.items():
                if isinstance(v, dict) and isinstance(a.get(k), dict): merge(a[k], v)
                else: a[k] = v
        merge(cfg, over)
    return cfg


def approx_tokens(messages):
    """Cheap and deterministic: about 4 characters per token. Good enough to choose a backend, and it never calls out to anything."""
    n = 0
    for m in messages or []:
        c = m.get("content")
        if isinstance(c, str): n += len(c)
        elif isinstance(c, list):
            for part in c:
                if part.get("type") == "text": n += len(part.get("text", ""))
                else: n += 1200                                    # an image costs far more than its description
    return n // 4


def has_image(messages):
    for m in messages or []:
        c = m.get("content")
        if isinstance(c, list) and any(p.get("type") in ("image_url", "image") for p in c): return True
    return False


class Backend:
    def __init__(self, name, spec):
        self.name = name; self.spec = spec or {}
        # "endpoints": several addresses of the same machine, best first (home network, then Tailscale if there is one). The
        # first that answers is used, so no single network is required. "endpoint" alone works as before.
        self.endpoints = [str(e).rstrip("/") for e in (self.spec.get("endpoints") or [self.spec.get("endpoint", "")]) if e]
        self.endpoint = self.endpoints[0] if self.endpoints else ""
        self.model = self.spec.get("model")
        self.api_key = self.spec.get("api_key")
        self.enabled = bool(self.endpoint) and self.spec.get("enabled", True)
        self.alive = False; self.checked = 0; self.detail = "not checked"

    def headers(self, extra=None):
        h = {"Content-Type": "application/json"}
        if self.api_key: h["Authorization"] = "Bearer " + str(self.api_key)
        h.update(extra or {}); return h

    def health(self, timeout=4, max_age=15):
        if not self.enabled: self.detail = "disabled"; return False
        if time.time() - self.checked < max_age: return self.alive
        self.checked = time.time()
        # Away from home (a phone's hotspot) the home-network addresses only time out, so the address that answered last
        # time is asked first: the wait is paid once, not at every check. When it stops answering, the list is tried from
        # the top again. The last address in the list (the spare, e.g. Tailscale through a relay) keeps the full timeout.
        order = ([self.endpoint] if self.alive and self.endpoint in self.endpoints else []) + [e for e in self.endpoints if not (self.alive and e == self.endpoint)]
        said = ""
        for i, ep in enumerate(order):
            try:
                req = urllib.request.Request(ep + "/v1/models", headers=self.headers())
                with urllib.request.urlopen(req, timeout=timeout if i == len(order) - 1 else min(timeout, 2.5)) as r:
                    if r.status == 200:
                        self.endpoint = ep; self.alive = True; self.detail = "ok"; return True
            except urllib.error.HTTPError as e:                       # it is there and says why not: worth more than another address's timeout
                try: said = str((json.loads(e.read(2000) or b"{}") or {}).get("error") or e)[:120]
                except Exception: said = str(e)[:120]
            except Exception as e:
                said = said or str(e)[:120]
        self.alive = False; self.detail = said
        return False

    def models(self, timeout=4):
        try:
            req = urllib.request.Request(self.endpoint + "/v1/models", headers=self.headers())
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return [m.get("id") for m in json.load(r).get("data", []) if m.get("id")]
        except Exception: return []


class LocalModels:
    """The Pi has 8 GB, so exactly one local model is loaded at a time. Switching means pointing a symlink at another file and
    restarting the model server - the service runs whatever `current` points at, so nothing else needs to know the file names."""
    def __init__(self, cfg):
        self.cfg = cfg.get("local_models") or {}
        self.link = os.path.expanduser(str(cfg.get("local_model_link") or "~/models/current.gguf"))
        self.service = str(cfg.get("local_model_service") or "llama.service")
        self.busy = ""

    def available(self):
        out = {}
        for name, spec in self.cfg.items():
            path = os.path.expanduser(str(spec.get("path", "")))
            out[name] = {"path": path, "present": os.path.exists(path), "label": spec.get("label", name),
                         "size_mb": (os.path.getsize(path) // 1048576) if os.path.exists(path) else 0}
        return out

    def current(self):
        try: target = os.path.realpath(self.link)
        except OSError: return None
        for name, spec in self.cfg.items():
            if os.path.realpath(os.path.expanduser(str(spec.get("path", "")))) == target: return name
        return None

    def label(self):
        """the loaded model's name for people"""
        c = self.current(); return str((self.cfg.get(c) or {}).get("label") or c or "")

    def switch(self, name, wait=240):
        spec = self.cfg.get(name)
        if not spec: return False, "no local model called %s" % name
        path = os.path.expanduser(str(spec.get("path", "")))
        if not os.path.exists(path): return False, "%s is not downloaded yet" % name
        if self.current() == name: return True, "%s is already loaded" % name
        self.busy = "loading " + name
        try:
            tmp = self.link + ".new"
            if os.path.lexists(tmp): os.remove(tmp)
            os.symlink(path, tmp); os.replace(tmp, self.link)
            subprocess.run(["systemctl", "--user", "restart", self.service], timeout=60, check=False)
            # a 7B takes a while to page in from the SD card; report only once it actually answers
            deadline = time.time() + wait
            while time.time() < deadline:
                try:
                    with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=3) as r:
                        if r.status == 200: return True, "%s loaded" % name
                except Exception: pass
                time.sleep(2)
            return False, "%s did not come up within %ds" % (name, wait)
        finally: self.busy = ""


class NpuModels(LocalModels):
    """The VENTUNO Q: one model at a time on the NPU, as a container started by ~/bimo/serve.sh (config `local_npu`).

    It answers on the same port BiMo's own brain uses (9998), so whoever asks that port gets the loaded model. When BiMo's
    node is up its model is shared and never stopped from here. An NPU server is only ever stopped with SIGTERM and a minute's
    grace: killing one leaves its memory pinned until the board restarts."""
    def __init__(self, cfg, run=None):
        super().__init__(cfg)
        self.o = dict({"script": "~/bimo/serve.sh", "container": "dispatch-llm", "shared": "bimo-llama", "port": 9998, "ctx": 16384, "cpumask": "0xf0"}, **(cfg.get("local_npu") or {}))
        self.run = run or subprocess.run; self.lock = threading.Lock(); self._seen = (0.0, (None, None))

    def _file(self, container):
        """the model file a running container serves, or None"""
        try: p = self.run(["docker", "inspect", "-f", "{{.State.Running}} {{json .Config.Cmd}}", container], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError): return None
        up, _, cmd = (p.stdout or "").strip().partition(" ")
        if p.returncode != 0 or up != "true": return None
        try: a = json.loads(cmd); return os.path.basename(a[a.index("-m") + 1])
        except (ValueError, IndexError, TypeError): return None

    def running(self, fresh=False):
        """-> (container, model file) of what is on the NPU port now, (None, None) when nothing is"""
        if not fresh and time.time() - self._seen[0] < 3: return self._seen[1]
        got = (None, None)
        for c in (self.o["shared"], self.o["container"]):
            f = self._file(c)
            if f: got = (c, f); break
        self._seen = (time.time(), got); return got

    def shared(self): return self.running()[0] == self.o["shared"]

    def current(self):
        c, f = self.running()
        if not f: return None
        for name, spec in self.cfg.items():
            if os.path.basename(str(spec.get("path", ""))) == f: return name
        return f

    def switch(self, name, wait=240):
        spec = self.cfg.get(name)
        if not spec: return False, "no local model called %s" % name
        path = os.path.expanduser(str(spec.get("path", "")))
        if not os.path.exists(path): return False, "%s is not on the board" % name
        with self.lock:
            c, f = self.running(fresh=True)
            if f == os.path.basename(path): return True, "%s is already loaded" % name
            if c == self.o["shared"]: return True, "BiMo's own model (%s) is on the NPU and is shared" % f
            self.busy = "loading " + name
            try:
                self._stop()
                script = os.path.expanduser(str(self.o["script"]))
                cmd = ["bash", script, self.o["container"], path, str(self.o["port"]), str(spec.get("ctx") or self.o["ctx"]), str(spec.get("ndev") or "auto"), "-"]
                if spec.get("args"): cmd += ["--"] + [str(a) for a in spec["args"]]
                try: p = self.run(cmd, capture_output=True, text=True, timeout=wait, cwd=os.path.dirname(script), env=dict(os.environ, CPUMASK=str(self.o["cpumask"])))
                except subprocess.TimeoutExpired: self._stop(); return False, "%s did not come up within %ds" % (name, wait)
                if p.returncode != 0: self._stop(); return False, "%s did not start: %s" % (name, " ".join((p.stdout or p.stderr or "").split())[-200:])
                return True, "%s loaded" % name
            finally: self.busy = ""; self._seen = (0.0, (None, None))

    def _stop(self):
        for args, t in ((["docker", "stop", "-t", "60", self.o["container"]], 90), (["docker", "rm", self.o["container"]], 20)):
            try: self.run(args, capture_output=True, text=True, timeout=t)
            except (OSError, subprocess.SubprocessError): pass

    def unload(self):
        """free the board's memory (BiMo's own model is left alone)"""
        with self.lock:
            self.busy = "unloading"
            try: self._stop()
            finally: self.busy = ""; self._seen = (0.0, (None, None))
        return True, "unloaded"


class Router:
    def __init__(self, cfg):
        self.local_models = NpuModels(cfg) if cfg.get("local_npu") else LocalModels(cfg)
        self.cfg = cfg
        self.backends = {n: Backend(n, s) for n, s in (cfg.get("backends") or {}).items()}
        self.stats = {"requests": 0, "by_backend": {}, "failovers": 0}

    def get(self, name): return self.backends.get(name)

    def decide(self, body):
        """-> (backend name, reason). Explicit choices win; otherwise size decides; a dead backend is never chosen."""
        rules = self.cfg.get("routing", {})
        order = rules.get("order", ["local", "home"])
        messages = body.get("messages") or []
        tokens = approx_tokens(messages)
        want_out = int(body.get("max_tokens") or 0)
        image = has_image(messages)

        forced = body.get("deck_route")
        model = str(body.get("model") or "")
        if not forced and ":" in model and model.split(":", 1)[0] in self.backends: forced = model.split(":", 1)[0]
        if forced:
            b = self.get(forced)
            if b and b.health(): return forced, "caller asked for %s" % forced
            if body.get("deck_strict"): return None, "%s is not answering (%s)" % (forced, b.detail if b else "not configured")
            return self._fallback(order, forced), "%s was asked for but is unreachable" % forced

        if image:
            for name in rules.get("image_order", ["home", "local"]):
                if self.get(name) and self.get(name).health(): return name, "the request contains an image"
        if tokens >= int(rules.get("large_prompt_tokens", 1500)):
            for name in rules.get("large_order", ["home", "local"]):
                if self.get(name) and self.get(name).health(): return name, "prompt is about %d tokens" % tokens
        if want_out >= int(rules.get("large_output_tokens", 1200)):
            for name in rules.get("large_order", ["home", "local"]):
                if self.get(name) and self.get(name).health(): return name, "caller asked for %d output tokens" % want_out
        for name in order:
            b = self.get(name)
            if b and b.health(): return name, "prompt is about %d tokens: small enough for %s" % (tokens, name)
        return None, "no backend is reachable"

    def _fallback(self, order, skip):
        for name in order:
            if name != skip and self.get(name) and self.get(name).health(): return name
        return None

    def forward(self, name, body, wfile, send_head, progress):
        """Streams the backend's answer straight through. progress["sent"] turns True once the reply has started: from then on
        there is no failing over (the client already has half an answer) and no error page. Raises ClientGone when the caller left."""
        b = self.get(name)
        out = dict(body); out.pop("deck_route", None); out.pop("deck_strict", None)
        model = str(out.get("model") or "")
        if ":" in model and model.split(":", 1)[0] in self.backends: out["model"] = model.split(":", 1)[1]
        if not out.get("model") or out["model"] in ("auto", ""): out["model"] = b.model
        if b.spec.get("no_think") and out.get("messages"):        # qwen3 spends its whole budget on hidden reasoning without this
            msgs = [dict(m) for m in out["messages"]]
            if msgs and msgs[0].get("role") == "system": msgs[0]["content"] = str(msgs[0].get("content", "")) + " /no_think"
            else: msgs.insert(0, {"role": "system", "content": "/no_think"})
            out["messages"] = msgs
        req = urllib.request.Request(b.endpoint + "/v1/chat/completions", json.dumps(out).encode(), b.headers())
        timeout = int(b.spec.get("timeout", 600))
        with urllib.request.urlopen(req, timeout=timeout) as r:
            try: send_head(200, r.headers.get("Content-Type", "application/json"))
            except OSError as e: raise ClientGone(e)
            progress["sent"] = True
            while True:
                chunk = r.read(8192)                                   # a backend failure here propagates as itself
                if not chunk: break
                try: wfile.write(chunk); wfile.flush()
                except OSError as e: raise ClientGone(e)
        return True, "ok"


def make_handler(router):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *a): pass

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)): body = json.dumps(body, indent=1)
            if isinstance(body, str): body = body.encode()
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def _head(self, code, ctype):
            self.send_response(code); self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store"); self.send_header("Connection", "close"); self.end_headers()

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            try: return json.loads(self.rfile.read(n) or b"{}")
            except ValueError: return None

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/health", "/"):
                self._send(200, {"backends": {n: {"alive": b.health(), "endpoint": b.endpoint, "model": b.model, "detail": b.detail}
                                              for n, b in router.backends.items()}, "stats": router.stats,
                                 "local_model": router.local_models.current(), "busy": router.local_models.busy, "local_label": router.local_models.label(), "local_shared": bool(getattr(router.local_models, "shared", lambda: False)())})
            elif path == "/models/local":
                self._send(200, {"current": router.local_models.current(), "busy": router.local_models.busy,
                                 "available": router.local_models.available()})
            elif path == "/v1/models":
                data = []
                for n, b in router.backends.items():
                    if b.health():
                        data += [{"id": "%s:%s" % (n, m), "object": "model", "owned_by": n} for m in b.models()]
                self._send(200, {"object": "list", "data": data})
            else: self._send(404, {"error": "not found"})

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self._body()
            if body is None: self._send(400, {"error": "bad json"}); return
            if path == "/models/switch":
                ok, msg = router.local_models.switch(str(body.get("name", "")))
                if router.get("local"): router.get("local").checked = 0      # ask again now, not in 15 s
                self._send(200 if ok else 409, {"ok": ok, "message": msg, "current": router.local_models.current()})
                return
            if path == "/models/unload":
                fn = getattr(router.local_models, "unload", None)
                ok, msg = fn() if fn else (False, "this box keeps its model loaded")
                if router.get("local"): router.get("local").checked = 0
                self._send(200 if ok else 409, {"ok": ok, "message": msg}); return
            if path == "/route/explain":
                name, why = router.decide(body)
                self._send(200, {"backend": name, "reason": why, "approx_prompt_tokens": approx_tokens(body.get("messages")),
                                 "has_image": has_image(body.get("messages"))})
                return
            if path != "/v1/chat/completions": self._send(404, {"error": "not found"}); return
            name, why = router.decide(body)
            if not name: self._send(503, {"error": "no backend reachable", "reason": why}); return
            router.stats["requests"] += 1
            router.stats["by_backend"][name] = router.stats["by_backend"].get(name, 0) + 1
            tried = []
            # deck_strict: the owner chose where this runs, so it never moves to another machine by itself
            spare = None if body.get("deck_strict") else router._fallback(router.cfg.get("routing", {}).get("order", ["local", "home"]), name)
            for attempt in (name, spare):
                if not attempt or attempt in tried: continue
                tried.append(attempt)
                progress = {"sent": False}
                try:
                    router.forward(attempt, body, self.wfile, self._head, progress); return
                except ClientGone: self.close_connection = True; return
                except urllib.error.HTTPError as e:
                    if e.code < 500:                                  # the backend is fine and refused this request: pass that on
                        try: detail = e.read()[:4000]
                        except Exception: detail = b""
                        self._send(e.code, detail or {"error": str(e)}, e.headers.get("Content-Type") or "application/json"); return
                    err = e
                except Exception as e: err = e
                if progress["sent"]:                                  # half an answer is out: cut it off, never append a second one
                    sys.stderr.write("deckrouter: %s failed mid-answer (%s)\n" % (attempt, str(err)[:100])); self.close_connection = True; return
                router.get(attempt).alive = False; router.get(attempt).checked = 0
                if attempt != tried[0]: break
                router.stats["failovers"] += 1
                sys.stderr.write("deckrouter: %s failed (%s), trying the next backend\n" % (attempt, str(err)[:100]))
            self._send(502, {"error": "every backend failed", "tried": tried, "first_choice_reason": why})
    return H


def main():
    cfg = load_config(sys.argv[1] if len(sys.argv) > 1 else None)
    router = Router(cfg)
    host = cfg.get("listen", {}).get("host", "0.0.0.0"); port = int(cfg.get("listen", {}).get("port", 8100))
    for n, b in router.backends.items():
        print("backend %-7s %-38s %s" % (n, b.endpoint or "(none)", "ok" if b.health() else b.detail), flush=True)
    print("deckrouter listening on %s:%d" % (host, port), flush=True)
    ThreadingHTTPServer((host, port), make_handler(router)).serve_forever()


if __name__ == "__main__": main()
