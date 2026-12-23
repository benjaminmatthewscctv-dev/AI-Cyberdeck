#!/usr/bin/env python3
"""Tests for the VENTUNO Q's selector (main PC / offline), its page, and the router behind it:  python3 -m unittest test_selector -v"""
import json, os, shutil, sys, tempfile, threading, time, unittest, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..", "deckrouter"), os.path.expanduser("~/deckrouter")]
import deckdispatch as D
import router as R
from test_deckdispatch import FakeTools, native, say


class Rt:
    """the router as the dispatcher sees it"""
    def __init__(self, pc_up=True, loaded=None, refuse=""):
        self.pc_up = pc_up; self.loaded = loaded; self.refuse = refuse; self.asked = []; self.switched = []; self.unloaded = 0; self.reply = lambda b: say("ok")
    def get(self, url, timeout=5):
        return {"backends": {"home": {"alive": self.pc_up, "detail": "on hold"}, "local": {"alive": bool(self.loaded)}}, "local_model": self.loaded, "busy": "", "local_shared": False}
    def post(self, url, body, timeout):
        if url.endswith("/models/switch"):
            if self.refuse: return {"ok": False, "message": self.refuse}
            self.switched.append(body["name"]); self.loaded = body["name"]; return {"ok": True}
        if url.endswith("/models/unload"): self.unloaded += 1; self.loaded = None; return {"ok": True}
        which = body["model"].split(":")[0]; self.asked.append((which, json.loads(json.dumps(body))))
        if which == "home" and not self.pc_up: raise urllib.error.URLError("no route")
        return self.reply(body)


class Base(unittest.TestCase):
    def make(self, rt, **cfg):
        self.dir = getattr(self, "dir", None) or tempfile.mkdtemp(prefix="selector-"); self.addCleanup(shutil.rmtree, self.dir, True)
        c = dict({"selector": True, "machine": "a test board", "data": self.dir, "config_dir": self.dir, "result_max": 12000, "offline_models": {"general": "gen", "code": "coder"},
                  "local_extra": {"*": {"a": 1}, "code": {"a": 2}}, "offload": {"enabled": False}}, **cfg)
        return D.Dispatcher(c, tools=FakeTools(), brains=D.Brains(c, post=rt.post, get=rt.get))
    def wait(self, d, t):
        end = time.time() + 8
        while time.time() < end and d.get(t["id"])["state"] in ("queued", "running"): time.sleep(0.02)
        return d.get(t["id"])
    def until(self, f):
        end = time.time() + 5
        while time.time() < end and not f(): time.sleep(0.02)
        self.assertTrue(f())


class Selector(Base):
    def test_pc_mode_asks_only_the_pc(self):
        rt = Rt(); d = self.make(rt); t = self.wait(d, d.submit("what is the capital of France"))
        self.assertEqual((t["state"], t["brain"]), ("done", "home")); self.assertTrue(rt.asked[0][1]["deck_strict"]); self.assertEqual(rt.switched, [])
    def test_pc_mode_with_no_pc_fails_and_says_what_to_do(self):
        rt = Rt(pc_up=False, loaded="gen"); d = self.make(rt); t = self.wait(d, d.submit("what is the capital of France"))
        self.assertEqual(t["state"], "failed"); self.assertIn("Offline", t["error"]); self.assertEqual({a[0] for a in rt.asked}, {"home"})
    def test_offline_never_asks_the_pc_and_picks_by_kind(self):
        rt = Rt(); d = self.make(rt, default_mode="offline", pc={"url": "http://pc", "token": "x"})
        d._run_pc = lambda t: self.fail("offline went to the PC")
        self.wait(d, d.submit("tell me about Rome")); self.wait(d, d.submit("write a python script that sorts a file")); self.wait(d, d.submit("ask the pc to write a poem"))
        self.assertEqual({a[0] for a in rt.asked}, {"local"}); self.assertEqual(rt.switched[:2], ["gen", "coder"]); self.assertEqual([a[1]["a"] for a in rt.asked[:2]], [1, 2])
    def test_the_choice_survives_a_restart(self):
        rt = Rt(); d = self.make(rt); d.set_mode("offline"); self.until(lambda: rt.loaded == "gen")
        self.assertEqual(self.make(rt).brains.mode, "offline")
        d.set_mode("pc"); self.until(lambda: rt.unloaded == 1); self.assertRaises(ValueError, d.set_mode, "cloud")
    def test_said_out_loud(self):
        rt = Rt(); d = self.make(rt)
        for text, m in (("go offline", "offline"), ("Switch to the main PC.", "pc"), ("use onboard models", "offline"), ("switch to pc mode", "pc")):
            self.assertEqual(d.submit(text)["state"], "done"); self.assertEqual(d.brains.mode, m)
        self.wait(d, d.submit("go offline and then tell me a story")); self.assertEqual(d.brains.mode, "pc")
    def test_a_model_that_does_not_start(self):
        t = (lambda d: self.wait(d, d.submit("hello there")))(self.make(Rt(refuse="no memory"), default_mode="offline"))
        self.assertEqual(t["state"], "failed"); self.assertIn("no memory", t["error"])
    def test_switching_while_a_task_runs_waits_for_it(self):
        rt = Rt(loaded="gen"); gate = threading.Event(); rt.reply = lambda b: (gate.wait(5), say("ok"))[1]
        d = self.make(rt, default_mode="offline"); t = d.submit("tell me about Rome"); self.until(lambda: rt.asked)
        d.set_mode("pc"); time.sleep(0.2); self.assertEqual(rt.unloaded, 0)
        gate.set(); self.assertEqual(self.wait(d, t)["state"], "done"); d.tidy(); self.assertEqual(rt.unloaded, 1)
    def test_follow_up_and_pasted_code(self):
        rt = Rt(); d = self.make(rt); a = d.submit("def f():\n    return 1", "page"); self.wait(d, a); self.assertIn("\n    return", d.get(a["id"])["text"])
        self.wait(d, d.submit("and now?", "page", after=a["id"])); self.assertEqual([m["role"] for m in rt.asked[-1][1]["messages"]], ["system", "user", "assistant", "user"])
    def test_long_tool_results_are_shortened_oldest_first(self):
        m = [{"role": "system", "content": "s"}, {"role": "tool", "content": "a" * 5000}, {"role": "tool", "content": "b" * 5000}]
        f = D.Brains.fit(m, 7000); self.assertLess(len(f[1]["content"]), 500); self.assertEqual(f[2], m[2]); self.assertEqual(len(m[1]["content"]), 5000)
    def test_without_the_selector_nothing_changes(self):
        d = self.make(Rt(pc_up=False, loaded="3b"), selector=False); self.assertIsNone(d.brains.mode); self.assertNotIn("mode", d.state()["dispatch"])
        self.assertRaises(ValueError, d.set_mode, "pc"); self.assertEqual(self.wait(d, d.submit("tell me about Rome"))["brain"], "local")


class Web(Base):
    def setUp(self):
        self.rt = Rt(); d = self.make(self.rt); self.d = d
        self.s = ThreadingHTTPServer(("127.0.0.1", 0), D.make_handler(d, "t" * 48)); threading.Thread(target=self.s.serve_forever, daemon=True).start()
        self.addCleanup(self.s.server_close); self.addCleanup(self.s.shutdown); self.port = self.s.server_port
    def req(self, path, body=None, **h):
        r = urllib.request.Request("http://127.0.0.1:%d%s" % (self.port, path), json.dumps(body).encode() if body is not None else None, {k.replace("_", "-"): v for k, v in h.items()})
        try:
            with urllib.request.urlopen(r, timeout=5) as x: return x.status, x.read().decode()
        except urllib.error.HTTPError as e:
            with e: return e.code, e.read().decode()
    def test_page_and_mode(self):
        self.assertIn("Main PC", self.req("/")[1]); self.assertEqual(self.req("/api/dispatch/mode", {"mode": "offline"})[0], 200)
        self.assertEqual(json.loads(self.req("/api/state")[1])["dispatch"]["mode"], "offline"); self.assertEqual(self.req("/api/dispatch/mode", {"mode": "x"})[0], 400)
    def test_the_3d_world_button(self):
        st = lambda: json.loads(self.req("/api/state")[1])["dispatch"]["world"]
        self.assertEqual(st(), {"url": "", "up": False})                             # off unless the config names it
        up = {"window": "open-range"}
        class W(BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s): b = json.dumps(up).encode(); s.send_response(200); s.send_header("Content-Length", str(len(b))); s.end_headers(); s.wfile.write(b)
        w = ThreadingHTTPServer(("127.0.0.1", 0), W); threading.Thread(target=w.serve_forever, daemon=True).start()
        url = "http://127.0.0.1:%d/" % w.server_port; self.d.cfg["world_view"] = url; self.d._world = (0.0, False)
        self.assertEqual(st(), {"url": url, "up": True}); up["window"] = "something else"; self.d._world = (0.0, True); self.assertFalse(st()["up"])
        w.shutdown(); w.server_close(); self.d._world = (0.0, True); self.assertFalse(st()["up"])
        self.d.cfg["world_view"] = "http://evil.example/"; self.assertEqual(st()["url"], "")
    def test_another_web_site_cannot_send_requests(self):
        self.assertEqual(self.req("/api/dispatch", {"text": "hi"}, Origin="http://evil.example")[0], 401)
        self.assertEqual(self.req("/api/state", Host="evil.example:8145")[0], 401); self.assertEqual(self.req("/api/state", Origin="null")[0], 401)
        self.assertEqual(self.req("/api/state", Origin="http://127.0.0.1:%d" % self.port)[0], 200)
    def test_who_is_near(self):
        for a, ok in (("192.168.1.32", 1), ("10.42.0.1", 1), ("100.101.1.1", 1), ("::1", 1), ("::ffff:192.168.1.4", 1), ("8.8.8.8", 0), ("::ffff:8.8.8.8", 0), ("x", 0)): self.assertEqual(D.private(a), bool(ok), a)
    def test_another_machine_needs_the_token(self):
        real = D.private; H = D.make_handler(self.d, "t" * 48)
        class Far(H):
            def _ok(s): s.client_address = ("192.168.1.50", 1); return H._ok(s)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Far); threading.Thread(target=srv.serve_forever, daemon=True).start(); self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown); self.port = srv.server_port
        self.assertEqual(self.req("/api/state")[0], 401); self.assertEqual(self.req("/api/state", X_Deck_Token="t" * 48)[0], 200); self.assertIs(real, D.private)


class RouterSide(unittest.TestCase):
    def srv(self, code, name):
        class H(BaseHTTPRequestHandler):
            def log_message(s, *a): pass
            def do_GET(s): s.out({"data": []} if code == 200 else {"error": "on hold"})
            def do_POST(s): s.rfile.read(int(s.headers["Content-Length"])); s.out({"who": name})
            def out(s, o): b = json.dumps(o).encode(); s.send_response(code); s.send_header("Content-Length", str(len(b))); s.end_headers(); s.wfile.write(b)
        x = ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=x.serve_forever, daemon=True).start(); self.addCleanup(x.server_close); self.addCleanup(x.shutdown)
        return "http://127.0.0.1:%d" % x.server_port
    def test_the_next_address_is_tried(self):
        good = self.srv(200, "pc"); b = R.Backend("home", {"endpoints": ["http://127.0.0.1:9", good]}); self.assertTrue(b.health()); self.assertEqual(b.endpoint, good)
        b = R.Backend("home", {"endpoints": [self.srv(503, "x"), "http://127.0.0.1:9"]}); self.assertFalse(b.health()); self.assertEqual(b.detail, "on hold")
    def test_the_address_that_answered_is_asked_first_next_time(self):
        seen = []; good = self.srv(200, "pc"); b = R.Backend("home", {"endpoints": ["http://127.0.0.1:9", good]})
        real = R.urllib.request.urlopen
        def spy(req, timeout=None): seen.append(req.full_url); return real(req, timeout=timeout)
        R.urllib.request.urlopen = spy; self.addCleanup(setattr, R.urllib.request, "urlopen", real)
        self.assertTrue(b.health()); b.checked = 0; del seen[:]
        self.assertTrue(b.health()); self.assertEqual(seen, [good + "/v1/models"])       # away from home: no second wait on the home address
    def test_strict_never_moves_to_the_other_machine(self):
        rt = R.Router({"backends": {"local": {"endpoint": self.srv(200, "board")}, "home": {"endpoint": self.srv(503, "pc")}}})
        s = ThreadingHTTPServer(("127.0.0.1", 0), R.make_handler(rt)); threading.Thread(target=s.serve_forever, daemon=True).start(); self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        def ask(**k):
            r = urllib.request.Request("http://127.0.0.1:%d/v1/chat/completions" % s.server_port, json.dumps(dict({"model": "home:x", "messages": []}, **k)).encode())
            try:
                with urllib.request.urlopen(r, timeout=9) as x: return json.loads(x.read())
            except urllib.error.HTTPError as e:
                with e: return e.code
        self.assertEqual(ask(deck_strict=True), 503); self.assertEqual(ask(), {"who": "board"})
    def test_npu_models(self):
        d = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, d, True); [open(os.path.join(d, f), "w").close() for f in ("a.gguf", "b.gguf", "serve.sh")]
        up, calls = {}, []
        class P: returncode = 0; stdout = stderr = ""
        def run(cmd, **k):
            p = P(); calls.append(cmd)
            if cmd[:2] == ["docker", "inspect"]:
                f = up.get(cmd[-1]); p.stdout = "true " + json.dumps(["srv", "-m", "/models/" + f]) if f else ""; p.returncode = 0 if f else 1
            elif cmd[:2] == ["docker", "stop"]: up.pop(cmd[-1], None)
            elif cmd[0] == "bash": up[cmd[2]] = os.path.basename(cmd[3])
            return p
        m = R.NpuModels({"local_npu": {"script": d + "/serve.sh"}, "local_models": {"a": {"path": d + "/a.gguf"}, "b": {"path": d + "/b.gguf"}, "c": {"path": d + "/c.gguf"}}}, run=run)
        self.assertIsNone(m.current()); self.assertTrue(m.switch("a")[0]); self.assertEqual(m.current(), "a"); self.assertTrue(m.switch("b")[0]); self.assertEqual(m.current(), "b"); self.assertFalse(m.switch("c")[0])
        self.assertFalse(any("kill" in c for c in calls)); m.unload(); self.assertIsNone(m.current())
        up["bimo-llama"] = "a.gguf"; m._seen = (0, None); self.assertTrue(m.switch("b")[0]); self.assertEqual(m.current(), "a"); self.assertTrue(m.shared()); m.unload(); self.assertIn("bimo-llama", up)


if __name__ == "__main__": unittest.main()
