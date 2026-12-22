#!/usr/bin/env python3
"""Tests for the sealed pentest / reverse-engineering labs (lab.py) and the dispatcher's lab task path:
    python3 -m unittest test_lab -v
Docker is faked throughout - no container ever runs."""
import os
import shutil
import tempfile
import time
import unittest

import deckdispatch as D
import lab as L
from test_deckdispatch import Router, native, say


class FakeDocker:
    """stands in for `docker ...`: records every call, and answers run / inspect / exec / rm the way a live one would"""

    def __init__(self, exec_out="ELF 64-bit LSB", run_rc=0, running="true"):
        self.calls = []; self.exec_out = exec_out; self.run_rc = run_rc; self.running = running

    def __call__(self, args, timeout=120, stdin=None):
        a = list(args); self.calls.append(a)
        if a[0] == "run": return (self.run_rc, "containerid123")
        if a[0] == "inspect": return (0, self.running)
        if a[0] == "exec": return (0, self.exec_out)
        if a[0] == "rm": return (0, "")
        return (0, "")


def cfg(d):
    return {"enabled": True, "dir": d, "image": "decklab:test"}


def gcfg(d):                                                     # phase 2: a lab sealed behind an egress gateway
    return {"enabled": True, "dir": d, "image": "decklab:test", "egress": "gateway", "gw_image": "deckgw:test"}


def allow_txt(root, eid):
    with open(os.path.join(root, eid, "gw", "allow.txt")) as f: return f.read()


class LabUnit(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="lab-"); self.addCleanup(shutil.rmtree, self.d, True)
        self.dk = FakeDocker(); self.e = L.Engagements(cfg(self.d), run=self.dk)

    def test_open_makes_folder_and_starts_an_airgapped_lab(self):
        e = self.e.open("acme recon")
        self.assertEqual(e["state"], "open")
        self.assertTrue(os.path.isdir(os.path.join(self.d, e["id"], "work")))
        self.assertTrue(os.path.isfile(os.path.join(self.d, e["id"], "scope.json")))
        run = [c for c in self.dk.calls if c[0] == "run"][0]
        self.assertIn("--network", run); self.assertIn("none", run)                 # the seal: no network
        self.assertEqual(run[run.index("--user") + 1], "1000:1000")                 # runs as the deck user, not root

    def test_lab_run_execs_and_is_logged(self):
        e = self.e.open("x"); r = self.e.lab_run(e["id"], "file /work/t")
        self.assertTrue(r["ok"]); self.assertIn("ELF", r["output"])
        self.assertTrue(any(c[0] == "exec" for c in self.dk.calls))
        with open(os.path.join(self.d, e["id"], "log.jsonl")) as f: log = f.read()
        self.assertIn('"run"', log); self.assertIn("file /work/t", log)
        self.assertGreater(os.path.getsize(os.path.join(self.d, e["id"], "timeline.md")), 0)

    def test_put_brings_a_file_in_get_reads_one_out(self):
        e = self.e.open("x")
        src = os.path.join(self.d, "sample.bin")
        with open(src, "wb") as f: f.write(b"\x7fELF\x02\x01\x01\xff\xfe\xc0hello")
        p = self.e.lab_put(e["id"], src)
        self.assertEqual(p["lab_path"], "/work/sample.bin")
        self.assertTrue(os.path.isfile(os.path.join(self.d, e["id"], "work", "sample.bin")))
        with open(os.path.join(self.d, e["id"], "work", "notes.txt"), "w") as f: f.write("found it")
        self.assertEqual(self.e.lab_get(e["id"], "notes.txt")["text"], "found it")
        self.assertFalse(self.e.lab_get(e["id"], "notes.txt")["binary"])
        self.assertTrue(self.e.lab_get(e["id"], "/work/sample.bin")["binary"])

    def test_get_missing_file_is_an_error(self):
        e = self.e.open("x")
        self.assertRaises(L.LabError, self.e.lab_get, e["id"], "nope.txt")

    def test_close_removes_the_container_but_keeps_the_record(self):
        e = self.e.open("x"); self.e.close(e["id"])
        self.assertEqual(self.e.get(e["id"])["state"], "closed")
        self.assertTrue(any(c[0] == "rm" for c in self.dk.calls))
        self.assertTrue(os.path.isfile(os.path.join(self.d, e["id"], "scope.json")))

    def test_run_on_a_dead_container_is_an_error(self):
        self.dk.running = "false"; e = self.e.open("x")
        self.assertRaises(L.LabError, self.e.lab_run, e["id"], "ls")

    def test_disabled_refuses_to_open(self):
        off = L.Engagements({"enabled": False, "dir": self.d})
        self.assertRaises(L.LabError, off.open, "x")

    def test_engagements_survive_a_reload(self):
        e = self.e.open("keep me")
        again = L.Engagements(cfg(self.d), run=FakeDocker())
        self.assertIn(e["id"], again.engs); self.assertEqual(again.get(e["id"])["name"], "keep me")


class LabGateway(unittest.TestCase):
    """phase 2: the engagement opens sealed behind an egress gateway, and the owner opens holes one host at a time"""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="labg-"); self.addCleanup(shutil.rmtree, self.d, True)
        self.dk = FakeDocker(); self.e = L.Engagements(gcfg(self.d), run=self.dk)

    def test_open_starts_a_gateway_and_an_internal_lab_that_starts_sealed(self):
        e = self.e.open("acme web")
        self.assertEqual(e["egress"], "gateway"); self.assertTrue(e["gateway"])
        cr = [c for c in self.dk.calls if c[0] == "network" and c[1] == "create"][0]
        self.assertIn("--internal", cr)                                              # the lab net has no route out of its own
        gw = [c for c in self.dk.calls if c[0] == "run" and "deckgw:test" in c][0]
        self.assertIn("--network-alias", gw); self.assertIn("deckgw", gw)
        self.assertTrue(any(c[0] == "network" and c[1] == "connect" for c in self.dk.calls))   # gateway gets its own way out
        lab = [c for c in self.dk.calls if c[0] == "run" and "decklab:test" in c][0]
        self.assertIn(e["network"], lab)                                             # lab is on the internal net, not "none"
        self.assertTrue(any(str(x).startswith("HTTP_PROXY=http://deckgw:") for x in lab))
        self.assertEqual(allow_txt(self.d, e["id"]).strip(), "^$")                    # empty allowlist: deny all

    def test_scope_add_allows_a_host_reloads_the_gateway_and_is_logged(self):
        e = self.e.open("acme web"); self.dk.calls.clear()
        r = self.e.scope_add(e["id"], "https://api.example.com/v1", why="in scope")
        self.assertTrue(r["ok"]); self.assertEqual(r["allowlist"], ["api.example.com"])   # scheme/path/port stripped
        self.assertIn("api\\.example\\.com", allow_txt(self.d, e["id"]))
        self.assertTrue(any(c[0] == "restart" for c in self.dk.calls))             # the gateway was reloaded to pick up allow.txt
        with open(os.path.join(self.d, e["id"], "log.jsonl")) as f: self.assertIn('"scope"', f.read())

    def test_scope_add_wildcard_covers_subdomains(self):
        e = self.e.open("acme web"); self.e.scope_add(e["id"], "*.example.com")
        self.assertIn("(^|\\.)example\\.com$", allow_txt(self.d, e["id"]))

    def test_scope_add_rejects_rubbish(self):
        e = self.e.open("acme web")
        self.assertRaises(L.LabError, self.e.scope_add, e["id"], "not a host!!")

    def test_scope_add_on_an_airgapped_engagement_is_refused(self):
        air = L.Engagements(cfg(self.d), run=FakeDocker()); e = air.open("re only")
        self.assertRaises(L.LabError, air.scope_add, e["id"], "example.com")

    def test_close_tears_down_lab_gateway_and_network(self):
        e = self.e.open("acme web"); self.dk.calls.clear(); self.e.close(e["id"])
        self.assertTrue(any(c == ["rm", "-f", e["container"]] for c in self.dk.calls))
        self.assertTrue(any(c == ["rm", "-f", e["gateway"]] for c in self.dk.calls))
        self.assertTrue(any(c[0] == "network" and c[1] == "rm" for c in self.dk.calls))


class LabTask(unittest.TestCase):
    def make(self, rt, dk, **extra):
        self.d = tempfile.mkdtemp(prefix="labt-"); self.addCleanup(shutil.rmtree, self.d, True)
        labs = dict({"enabled": True, "image": "decklab:test"}, **(extra.pop("labs", None) or {}))
        labs["dir"] = os.path.join(self.d, "eng")
        c = dict({"data": self.d, "config_dir": self.d, "machine": "a test board", "offload": {"enabled": False}, "labs": labs}, **extra)
        return D.Dispatcher(c, brains=D.Brains(c, post=rt.post, get=rt.get), labs=L.Engagements(labs, run=dk))

    def wait(self, d, t):
        end = time.time() + 8
        while time.time() < end and d.get(t["id"])["state"] in ("queued", "running"): time.sleep(0.02)
        return d.get(t["id"])

    def test_pentest_task_runs_in_the_lab_with_lab_tools_and_is_logged(self):
        dk = FakeDocker(exec_out="/work/t: ELF 64-bit LSB pie executable, dynamically linked")
        rt = Router(local=[native("lab_run", {"command": "file /work/t"}), say("It is a 64-bit ELF PIE. Detail in /work.")], home_up=False, loaded="gen")
        d = self.make(rt, dk); e = d.open_engagement("target one")
        t = self.wait(d, d.submit("what kind of binary is /work/t", engagement=e["id"]))
        self.assertEqual(t["state"], "done"); self.assertIn("ELF", t["result"])
        self.assertTrue(any(c[0] == "exec" for c in dk.calls))
        with open(os.path.join(self.d, "eng", e["id"], "log.jsonl")) as f: self.assertIn("file /work/t", f.read())
        body = rt.seen[0][1]
        self.assertIn("SEALED LAB", body["messages"][0]["content"])                 # the lab system prompt, not the deck one
        self.assertEqual({f["function"]["name"] for f in body["tools"]}, {"lab_run", "lab_put", "lab_get", "lab_note", "scope_add"})

    def test_scope_add_needs_owner_approval_then_opens_the_allowlist(self):
        dk = FakeDocker()
        rt = Router(local=[native("scope_add", {"host": "api.example.com"}), say("api.example.com is now in scope.")], home_up=False, loaded="gen")
        d = self.make(rt, dk, labs={"egress": "gateway", "gw_image": "deckgw:test"})
        e = d.open_engagement("acme web")
        t = d.submit("probe api.example.com", engagement=e["id"])
        end = time.time() + 8                                                        # let it reach the approval gate, then approve
        while time.time() < end and d.get(t["id"])["state"] != "needs_approval":
            if d.get(t["id"])["state"] == "done": break
            time.sleep(0.02)
        self.assertEqual(d.get(t["id"])["state"], "needs_approval")
        self.assertEqual(d.get(t["id"])["ask"]["host"], "api.example.com")
        d.decide(t["id"], True)
        end = time.time() + 8
        while time.time() < end and d.get(t["id"])["state"] != "done": time.sleep(0.02)
        t = d.get(t["id"])
        self.assertEqual(t["state"], "done")
        self.assertIn("api.example.com", d.labs.get(e["id"])["hosts"])
        self.assertIn("api\\.example\\.com", allow_txt(os.path.join(self.d, "eng"), e["id"]))

    def test_an_unknown_engagement_is_refused(self):
        d = self.make(Router(local=[say("x")], home_up=False, loaded="gen"), FakeDocker())
        self.assertRaises(ValueError, d.submit, "do stuff", engagement="nope")

    def test_an_ordinary_task_keeps_the_deck_tools(self):
        rt = Router(local=[say("Canberra.")], home_up=False, loaded="gen")
        d = self.make(rt, FakeDocker())
        t = self.wait(d, d.submit("capital of australia"))
        self.assertEqual(t["state"], "done")
        names = {f["function"]["name"] for f in rt.seen[0][1]["tools"]}
        self.assertIn("run_command", names); self.assertNotIn("lab_run", names)

    def test_a_lab_task_never_goes_to_the_pc(self):
        rt = Router(local=[say("done")], home_up=True, loaded="gen")
        d = self.make(rt, FakeDocker(), pc={"url": "http://pc", "token": "t"})
        d._run_pc = lambda t: self.fail("a lab task was handed to the PC")
        e = d.open_engagement("x")
        self.wait(d, d.submit("ask the pc to look at /work/t", engagement=e["id"]))


if __name__ == "__main__":
    unittest.main()
