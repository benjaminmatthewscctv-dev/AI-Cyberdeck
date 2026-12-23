#!/usr/bin/env python3
"""Tests for the screen's brightness:  python3 -m unittest test_brightness -v"""
import json, os, shutil, tempfile, unittest
import brightness as S
import deckdispatch as D
from test_selector import Rt, Web


class Level(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="bright-"); self.addCleanup(shutil.rmtree, self.dir, True)
        self.f = os.path.join(self.dir, "sub", "b.json"); self.s = S.Screen({"enabled": True, "file": self.f}, runtime=self.dir)
    def test_kept_and_held_between_the_limits(self):
        self.assertEqual(self.s.level(), 100)
        for asked, got in ((55, 55), (0, 20), (-5, 20), (900, 100), (40.4, 40)): self.assertEqual(self.s.set(asked)["level"], got)
        self.assertEqual(S.Screen({"enabled": True, "file": self.f}).level(), 40)
        for bad in ("50", None, True, float("nan"), [50]): self.assertRaises(ValueError, self.s.set, bad)
        self.assertEqual(self.s.level(), 40)
    def test_a_broken_file_is_full_brightness(self):
        os.makedirs(os.path.dirname(self.f))
        for raw in ("", "{", "[]", '{"level": null}', '{"level": "x"}', '{"level": 1e999}'):
            with open(self.f, "w") as h: h.write(raw)
            self.assertEqual(self.s.level(), 100, raw)
    def test_what_is_said(self):
        self.s.set(60)
        for text, n in (("brightness 40", 40), ("Set the brightness to 35%", 35), ("set screen brightness to 70 percent.", 70), ("turn the brightness down to 30", 30), ("full brightness", 100),
                        ("brightness to max", 100), ("brighter", 80), ("turn up the brightness", 80), ("turn the brightness up", 80), ("make the screen brighter", 80),
                        ("dim the screen", 40), ("please lower the brightness", 40), ("turn the brightness down", 40), ("make the screen dimmer please", 40)): self.assertEqual(self.s.said(text), n, text)
        for text in ("add brightness controls to the ventuno q", "why is the brightness 40", "dim the lights", "what is the brightness", "brightness 40 and then tell me a story", "write a dimmer circuit"):
            self.assertIsNone(self.s.said(text), text)
        self.assertIsNone(S.Screen({}).said("brightness 40"))
    def test_it_says_when_the_desktop_part_is_not_running(self):
        self.assertIn("log out", self.s.told(50))
        with open(os.path.join(self.dir, "deck-brightness.pid"), "w") as h: h.write("999999999\n")
        self.assertFalse(self.s.active())                            # left over from a desktop that has gone
        self.s.active = lambda: True
        self.assertEqual(self.s.told(50), "Screen brightness is 50%."); self.assertIn("darkest", self.s.told(5))


class Page(Web):
    def setUp(self):
        super().setUp(); self.f = os.path.join(self.dir, "b.json"); self.d.screen = S.Screen({"enabled": True, "file": self.f}, runtime=self.dir)
    def test_read_and_set(self):
        self.assertEqual(json.loads(self.req("/api/state")[1])["dispatch"]["screen"]["level"], 100)
        code, raw = self.req("/api/screen", {"level": 45}); self.assertEqual((code, json.loads(raw)["level"]), (200, 45)); self.assertEqual(json.loads(self.req("/api/screen")[1])["level"], 45)
        for bad in ({}, {"level": "x"}, {"level": None}): self.assertEqual(self.req("/api/screen", bad)[0], 400)
        self.assertEqual(self.req("/api/screen", {"level": 20}, Origin="http://evil.example")[0], 401); self.assertEqual(self.d.screen.level(), 45)
    def test_said_to_the_dispatcher(self):
        t = self.d.submit("set the brightness to 30%"); self.assertEqual(t["state"], "done"); self.assertEqual(self.d.screen.level(), 30); self.assertEqual(self.rt.asked, [])
    def test_off_unless_the_config_turns_it_on(self):
        d = self.make(Rt()); self.assertFalse(d.screen.enabled); self.assertRaises(ValueError, d.screen.set, 50)


del Web          # its own tests run in test_selector
if __name__ == "__main__": unittest.main()
