#!/usr/bin/env python3
"""brightness.py - the screen's brightness on a board whose screen has no backlight control Linux can reach (the VENTUNO Q's HDMI port).

The dimming is done by the desktop: the GNOME extension pi/ventuno/deck-brightness@deck darkens the picture and has a slider of its
own in the system menu. The two meet in one small file, {"level": 20..100}; this module reads and writes it for the Dispatcher's
page (GET/POST /api/screen) and for "brightness 40" said or typed. Off unless the config has "screen": {"enabled": true}."""
import json, os, re

LOW, HIGH, STEP = 20, 100, 20            # never darker than LOW: the control must stay readable. The extension has the same limit
FILE = "~/.config/deck-brightness.json"
_W = r"^\s*(?:please\s+)?"
_E = r"(?:\s+please)?\s*[.!]?\s*$"
_THE = r"(?:the\s+|my\s+)?(?:screen(?:'s)?\s+|display\s+)?"
_SET = re.compile(_W + r"(?:(?:set|change|turn|put)\s+)?" + _THE + r"brightness\s+(?:(?:up|down)\s+)?(?:to\s+|at\s+)?(?P<n>\d{1,3})\s*(?:%|percent)?" + _E, re.I)
_FULL = re.compile(_W + r"(?:(?:set\s+)?" + _THE + r"brightness\s+(?:to\s+)?(?:full|max(?:imum)?)|(?:full|max(?:imum)?)\s+brightness)" + _E, re.I)
_UP = re.compile(_W + r"(?:brighter|brighten\s+(?:the\s+|my\s+)?(?:screen|display)|(?:turn|make)\s+(?:the\s+|my\s+)?(?:screen|display)\s+(?:up|brighter)"
                 r"|(?:turn\s+up|raise|increase)\s+" + _THE + r"brightness|(?:turn\s+)?" + _THE + r"brightness\s+up)" + _E, re.I)
_DOWN = re.compile(_W + r"(?:dimmer|darker|dim\s+(?:the\s+|my\s+)?(?:screen|display)|(?:turn|make)\s+(?:the\s+|my\s+)?(?:screen|display)\s+(?:down|dimmer|darker)"
                   r"|(?:turn\s+down|lower|reduce|decrease)\s+" + _THE + r"brightness|(?:turn\s+)?" + _THE + r"brightness\s+down)" + _E, re.I)


class Screen:
    def __init__(self, cfg=None, runtime=None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled")); self.path = os.path.expanduser(cfg.get("file") or FILE)
        self.pidfile = os.path.join(runtime or os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % getattr(os, "getuid", lambda: 0)(), "deck-brightness.pid")

    def level(self):
        try:
            with open(self.path, encoding="utf-8") as f: return max(LOW, min(HIGH, round(float(json.load(f)["level"]))))
        except (OSError, ValueError, KeyError, TypeError, OverflowError): return HIGH

    def active(self):
        """is the desktop part running now (it starts at login)"""
        try:
            with open(self.pidfile, encoding="ascii") as f: pid = int(f.read())
            with open("/proc/%d/comm" % pid, encoding="utf-8") as f: return f.read().startswith("gnome-shell")
        except (OSError, ValueError): return False

    def view(self): return {"enabled": self.enabled, "level": self.level(), "low": LOW, "high": HIGH, "active": self.active()}

    def set(self, level):
        if not self.enabled: raise ValueError("this deck's screen is not set from here")
        if isinstance(level, bool) or not isinstance(level, (int, float)) or level != level: raise ValueError("level is a number from %d to %d" % (LOW, HIGH))
        level = int(round(max(LOW, min(HIGH, level))))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path + ".tmp", "w", encoding="utf-8") as f: json.dump({"level": level}, f)
        os.replace(self.path + ".tmp", self.path)
        return self.view()

    def said(self, text):
        """the level a request asks for, or None when it is not (only) about the brightness"""
        if not self.enabled: return None
        m = _SET.match(text)
        if m: return int(m.group("n"))
        if _FULL.match(text): return HIGH
        if _UP.match(text): return self.level() + STEP
        if _DOWN.match(text): return self.level() - STEP
        return None

    def told(self, level):
        """carry out what was said, and say what happened"""
        v = self.set(level); out = "Screen brightness is %d%%." % v["level"]
        if level < LOW: out += " That is the darkest it goes, so the screen stays readable."
        if not v["active"]: out = "Saved: %d%%. The screen follows once you log out of the desktop and in again; its dimmer is not running yet." % v["level"]
        return out
