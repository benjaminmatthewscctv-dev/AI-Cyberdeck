#!/usr/bin/env python3
"""Tests for the tools the agent builds for itself (toolsmith.py) and what the dispatcher does with them:
    python3 -m unittest test_toolsmith -v"""
import json
import os
import shutil
import tempfile
import time
import unittest

import deckdispatch as D
import toolsmith as S
from test_deckdispatch import Base, FakeTools, Router, native, say

BASH = shutil.which("bash")
WHAT = "Says whether the voice containers are up."


class Shop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="toolsmith-")
        self.shop = S.Workshop({"enabled": True, "max": 3}, self.tmp, reserved={"run_command"}, check=lambda script: "" if "((" not in script else "syntax error")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_tool_is_kept_on_disk_and_is_there_after_a_restart(self):
        r = self.shop.make("Voice-Status", WHAT, "docker ps --filter name=bimo", "")
        self.assertEqual((r["ok"], r["name"]), (True, "voice_status"))
        again = S.Workshop({"enabled": True}, self.tmp)
        self.assertEqual(again.specs(), [("voice_status", WHAT, {})])
        self.assertEqual(again.view()[0]["by"], "agent")

    def test_what_will_not_do_is_refused_with_the_reason(self):
        for args, word in ((("x", WHAT, "true"), "lower_snake_case"),
                           (("run_command", WHAT, "true"), "built-in"),
                           (("voice_status", "short", "true"), "description"),
                           (("voice_status", WHAT, ""), "empty"),
                           (("voice_status", WHAT, "echo hi; sudo true"), "sudo"),
                           (("voice_status", WHAT, "if (( then"), "parse"),
                           (("voice_status", WHAT, "true", "PATH: the path"), "argument name")):
            with self.assertRaises(S.ToolError) as e: self.shop.make(*args)
            self.assertIn(word, str(e.exception))
        self.assertEqual(self.shop.specs(), [])

    def test_arguments_in_the_written_form_or_as_json(self):
        self.assertEqual(S.parse_args("host: the host to check; count: how many times"), {"host": "the host to check", "count": "how many times"})
        self.assertEqual(S.parse_args('{"Host": "the host"}'), {"host": "the host"})
        self.assertEqual(S.parse_args({"unit": ""}), {"unit": "unit"})
        self.assertEqual(S.parse_args(None), {})

    def test_the_list_has_a_limit_and_forgetting_makes_room(self):
        for n in ("aaa", "bbb", "ccc"): self.shop.make(n, "A tool that is kept for the test.", "true")
        with self.assertRaises(S.ToolError): self.shop.make("ddd", "A tool that is kept for the test.", "true")
        self.shop.make("aaa", "The same tool, written again.", "true")                     # replacing one is not adding one
        self.shop.forget("bbb"); self.shop.make("ddd", "A tool that is kept for the test.", "true")
        self.assertEqual(sorted(n for n, _d, _a in self.shop.specs()), ["aaa", "ccc", "ddd"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "tools", "bbb.json")))
        with self.assertRaises(S.ToolError): self.shop.forget("bbb")

    @unittest.skipUnless(BASH and os.name != "nt", "needs bash on a system whose environment keeps lower-case names")
    def test_a_built_tool_runs_with_its_arguments_in_the_environment(self):
        shop = S.Workshop({"enabled": True}, self.tmp)
        shop.make("greet", "Greets someone by name, for the test.", 'echo "hello $who"', "who: the name")
        r = shop.run("greet", {"who": "deck; echo injected", "other": "ignored"})
        self.assertTrue(r["ok"]); self.assertEqual(r["output"].strip(), "hello deck; echo injected")   # a value, never a piece of the script
        shop.make("broken", "Fails every time, for the test.", "exit 3")
        self.assertEqual(shop.run("broken")["exit"], 3)
        v = {t["name"]: t for t in shop.view()}
        self.assertEqual((v["greet"]["uses"], v["broken"]["failed"]), (1, 1))
        with self.assertRaises(S.ToolError): shop.make("nope", "Does not parse, for the test.", "if then fi (")

    def test_the_toolsmiths_reply(self):
        good = 'Here it is:\n```json\n{"name": "voice_up", "description": "Starts the voice containers and says if they are up.", "args": {}, "script": "docker start bimo-tts"}\n```'
        self.assertEqual(self.shop.keep(good, task="t-1"), "voice_up")
        self.assertEqual((self.shop.view()[0]["by"], self.shop.view()[0]["task"]), ("toolsmith", "t-1"))
        self.assertIsNone(self.shop.keep(good))                                                  # never quietly replaces one
        for bad in ('{"skip": true}', "I would not make a tool for this.", '{"name": "x"}', '{"name": "ok_name", "description": "Does a thing for the owner.", "script": "sudo true"}'):
            self.assertIsNone(self.shop.keep(bad))
        self.assertEqual(len(self.shop.specs()), 1)
        msgs = self.shop.brief("a board", "fix the voice", ["docker ps -a", "docker start bimo-tts"], {"voice_up", "run_command"})
        self.assertIn("1. docker ps -a\n2. docker start bimo-tts", msgs[1]["content"]); self.assertIn("run_command, voice_up", msgs[1]["content"])


class ShopTools(FakeTools):
    """the pretend deck, with a workshop whose scripts are recorded, not run"""

    def __init__(self, data, **cfg):
        super().__init__()
        self.shop = S.Workshop(dict({"enabled": True}, **cfg), data, reserved=set(D.Tools.SPEC) | set(D.Tools.LAB_SPEC) | set(D.Tools.SHOP_SPEC), check=lambda script: "")
        self.built_runs = []
        self.shop.run = lambda name, args=None: (self.built_runs.append((name, args)), {"ok": True, "exit": 0, "output": "bimo-tts Up"})[1]


def names(body): return [t["function"]["name"] for t in body.get("tools") or []]


class Building(Base):
    def test_off_by_default_nothing_about_building_is_shown(self):
        r = Router(home=[say("Hello.")]); d = self.make(r)
        self.wait(d, d.submit("hello")["id"])
        self.assertNotIn("make_tool", names(r.seen[0][1])); self.assertIn("list_services", names(r.seen[0][1]))
        self.assertNotIn("built on this deck", r.seen[0][1]["messages"][0]["content"])
        self.assertEqual(d.tools.call("make_tool", {"name": "abc", "description": "x", "script": "true"})["error"], "no such tool: make_tool")

    def test_the_agent_builds_a_tool_and_calls_it_in_the_same_task(self):
        def use_it(body):
            self.assertIn("voice_up", names(body)); return native("voice_up", {}, "c2")
        make = native("make_tool", {"name": "voice_up", "description": "Starts the voice containers and says if they are up.", "script": "docker start bimo-tts bimo-stt"})
        r = Router(home=[make, use_it, say("The voice containers are up.")]); tools = ShopTools(self.tmp); d = self.make(r, tools)
        t = self.wait(d, d.submit("check on voice tts and fix the service")["id"], states=("done", "failed"))
        self.assertEqual((t["state"], t["scope"]), ("done", "full")); self.assertEqual(tools.built_runs, [("voice_up", {})])
        self.assertIn("make_tool", names(r.seen[0][1])); self.assertIn("built on this deck", r.seen[0][1]["messages"][0]["content"])
        spec = [x for x in r.seen[1][1]["tools"] if x["function"]["name"] == "voice_up"][0]["function"]
        self.assertIn("(built on this deck) [full]", spec["description"])
        time.sleep(0.1); self.assertEqual(len(r.seen), 3)                                        # it built the tool itself: no toolsmith pass after

    def test_a_built_tool_needs_the_same_approval_as_a_command(self):
        tools = ShopTools(self.tmp); tools.shop.make("voice_up", "Starts the voice containers and says if they are up.", "docker start bimo-tts")
        r = Router(home=[native("voice_up", {}), say("Up.")]); d = self.make(r, tools, auto="act")
        t = self.wait(d, d.submit("start the voice")["id"])
        self.assertEqual((t["state"], t["ask"]["tool"], t["ask"]["scope"]), ("needs_approval", "voice_up", "full")); self.assertEqual(tools.built_runs, [])
        d.decide(t["id"], True); self.wait(d, t["id"], states=("done",)); self.assertEqual(tools.built_runs, [("voice_up", {})])

    def test_the_toolsmith_turns_the_commands_that_worked_into_a_tool(self):
        def smith(body):
            self.assertNotIn("tools", body); self.assertIn("You build reusable tools", body["messages"][0]["content"])
            self.assertIn("1. docker ps -a\n2. docker start bimo-tts", body["messages"][1]["content"])
            return say(json.dumps({"name": "voice_up", "description": "Starts the voice containers and says if they are up.", "args": {}, "script": "docker start bimo-tts"}))
        r = Router(home=[native("run_command", {"command": "docker ps -a"}), native("run_command", {"command": "docker start bimo-tts"}), say("Started the TTS container."), smith])
        tools = ShopTools(self.tmp); d = self.make(r, tools)
        t = self.wait(d, d.submit("check on voice tts and fix the service")["id"], states=("done", "failed"))
        self.assertEqual((t["state"], t["result"]), ("done", "Started the TTS container."))
        end = time.time() + 5
        while time.time() < end and "built" not in [e["kind"] for e in d.get(t["id"])["events"]]: time.sleep(0.01)
        self.assertEqual([(x["name"], x["by"], x["task"]) for x in tools.shop.view()], [("voice_up", "toolsmith", t["id"])])
        t = d.get(t["id"]); self.assertEqual(t["events"][-1]["text"], "built a tool for next time: voice_up"); self.assertEqual(t["status"], "done")

    def test_the_toolsmith_stays_out_of_a_one_command_job_and_may_decline(self):
        tools = ShopTools(self.tmp)
        r = Router(home=[native("run_command", {"command": "uptime"}), say("Up two days.")]); d = self.make(r, tools)
        self.wait(d, d.submit("how long has it been up")["id"], states=("done", "failed"))
        r2 = Router(home=[native("run_command", {"command": "ls"}), native("run_command", {"command": "ls -la"}), say("Listed."), say('{"skip": true}')]); d2 = self.make(r2, tools)
        self.wait(d2, d2.submit("list my files")["id"], states=("done", "failed"))
        end = time.time() + 3
        while time.time() < end and len(r2.seen) < 4: time.sleep(0.01)
        time.sleep(0.05); self.assertEqual((len(r.seen), len(r2.seen)), (2, 4)); self.assertEqual(tools.shop.specs(), [])

    def test_out_of_steps_the_owner_still_hears_what_was_done(self):
        def closing(body):
            self.assertNotIn("tools", body); self.assertIn("out of steps", body["messages"][-1]["content"])
            return say("I started the TTS container. The STT check is still left.")
        r = Router(home=[native("run_command", {"command": "docker start bimo-tts"}), native("run_command", {"command": "docker ps"}, "c2"), closing])
        d = self.make(r, max_steps=2)
        t = self.wait(d, d.submit("check on voice tts and fix the service")["id"], states=("done", "failed"))
        self.assertEqual((t["state"], t["result"]), ("done", "I started the TTS container. The STT check is still left."))
        self.assertIn("out of steps: reporting what was done", [e["text"] for e in t["events"]])

    def test_list_services_filters_by_name(self):
        tools = FakeTools()
        tools._sh = lambda cmd, timeout=8: ("bimo-tts  Exited (0) 2 hours ago\ndispatch-llm  Up 3 hours  0.0.0.0:9998" if "docker" in cmd
                                            else "" if "failed" in cmd else "deckdispatch.service active running\nvoice-feed.service failed failed")
        r = tools.call("list_services", {"match": "TTS"})
        self.assertEqual((r["containers"], r["user_services"]), (["bimo-tts  Exited (0) 2 hours ago"], []))
        self.assertEqual(len(tools.call("list_services", {})["user_services"]), 2)
        self.assertIn("nothing is named like 'zzz'", tools.call("list_services", {"match": "zzz"})["note"])


if __name__ == "__main__":
    unittest.main()
