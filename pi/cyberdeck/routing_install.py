#!/usr/bin/env python3
"""routing_install.py - wire routing.py (fastest / shortest / covert route choice) into the deck. Run ON THE PI, parked:

    python3 routing_install.py --check        # say what would change, write nothing
    python3 routing_install.py                # patch (each file is backed up first as <file>.bak-routing-1128)
    systemctl --user restart cyberdeck        # nav.py + front.html are part of the cyberdeck app
    (restart ~/bimo/deck_agent.py the usual way for the display's COVERT MODE switch)

It edits three deployed files by exact text; if any anchor is missing or appears twice, NOTHING is written (the deck's
files have moved on: read the anchors below against them). Running it twice is safe: a patched file is left alone.

    ~/cyberdeck/nav.py          settings route_pref + covert, _route() through routing.Planner (the map server's one route
                                stays as the fallback), re-plan when the rule changes while guiding, a sentence about the choice
    ~/cyberdeck/front.html      MAP SET chips: covert mode, shortest route
    ~/bimo/deck_agent.py        the dash display: a COVERT MODE switch in DECK PC > Navigation (no firmware change)
"""
import argparse
import os
import shutil
import sys

TAG = ".bak-routing-1128"

NAV = [
    # 1 import
    ("import json, math, os, re, threading, time, urllib.parse, urllib.request\n",
     "import json, math, os, re, threading, time, urllib.parse, urllib.request\n"
     "try: import routing                                                        # which road to take: fastest / shortest / covert (routing.py, 2026-11-28)\n"
     "except ImportError: routing = None\n"),
    # 2 the two settings
    ('"deck_readers": bool(g.get("deck_readers", True)), ',
     '"deck_readers": bool(g.get("deck_readers", True)), "route_pref": "shortest" if str(g.get("route_pref") or "") == "shortest" else "fastest", "covert": bool(g.get("covert", False)), '),
    # 3 the planner
    ("        self._cams = []; self._cams_at = 0; self._cams_pos = None\n",
     "        self._cams = []; self._cams_at = 0; self._cams_pos = None\n"
     "        # route choice (routing.py): one engine and its alternates, picked by rule - the least time, the least distance, or (covert) the\n"
     "        # fewest plate readers passed. nav.valhalla_url / fence_vertices / fence_outline_m point it at an engine of your own.\n"
     "        self.planner = None; self._replan = False\n"
     "        if routing is not None:\n"
     "            try:\n"
     "                self.planner = routing.Planner(routing.ReaderStore(), base=self.cfg.get(\"valhalla_url\") or None,\n"
     "                                               max_vertices=int(self.cfg.get(\"fence_vertices\") or routing.MAX_FENCE_VERTICES),\n"
     "                                               max_outline_m=float(self.cfg.get(\"fence_outline_m\") or routing.MAX_FENCE_M))\n"
     "            except Exception: self.planner = None\n"
     "        state.update(\"nav\", {\"covert\": bool(self.settings.get(\"covert\")), \"route_pref\": str(self.settings.get(\"route_pref\") or \"fastest\")})\n"),
    # 4 set_settings
    ('        if "deck_readers" in new: s["deck_readers"] = bool(new["deck_readers"])\n',
     '        if "deck_readers" in new: s["deck_readers"] = bool(new["deck_readers"])\n'
     '        # the route rule: a change while guiding plans the trip again from where the deck is (tick)\n'
     '        if new.get("route_pref") in ("fastest", "shortest") and new["route_pref"] != s.get("route_pref"): s["route_pref"] = new["route_pref"]; self._replan = True\n'
     '        if "covert" in new and new["covert"] not in ("", None):\n'
     '            want = (not s.get("covert")) if new["covert"] == "toggle" else (str(new["covert"]).strip().lower() not in ("0", "false", "off", "no"))\n'
     '            if want != bool(s.get("covert")): s["covert"] = want; self._replan = True\n'
     '        self.state.update("nav", {"covert": bool(s.get("covert")), "route_pref": str(s.get("route_pref") or "fastest")})\n'),
    # 5 _route() + its use
    ("    # ---- routing\n",
     "    # ---- routing\n"
     "    def _route(self, pos, dest, provisional=False):\n"
     "        \"\"\"the road to take: routing.py's pick (fastest / shortest, covert = fewest plate readers), or the map server's one route when\n"
     "        that engine cannot answer. The payload carries plan = how it was chosen.\"\"\"\n"
     "        self._replan = False\n"
     "        pref = str(self.settings.get(\"route_pref\") or \"fastest\"); covert = bool(self.settings.get(\"covert\")); why = \"\"\n"
     "        if self.planner is not None and self.profile == \"car\":\n"
     "            moving = (not provisional) and float(pos.get(\"mph\") or 0) >= 10 and pos.get(\"course\") is not None\n"
     "            try:\n"
     "                return self.planner.plan((pos[\"lat\"], pos[\"lon\"]), (dest[\"lat\"], dest[\"lon\"]), pref=pref, covert=covert, heading=float(pos[\"course\"]) if moving else None,\n"
     "                                         radius_m=float(self.cfg.get(\"covert_radius_m\") or 35), max_factor=float(self.cfg.get(\"covert_max_factor\") or 3.0),\n"
     "                                         deadline_s=25.0 if moving else 40.0)\n"
     "            except Exception as e: why = str(e)[:70]                     # no answer from that engine: the map server's route still guides\n"
     "        r = self.gev.route([(pos[\"lat\"], pos[\"lon\"]), (dest[\"lat\"], dest[\"lon\"])], self.profile)\n"
     "        plan = {\"pref\": pref, \"covert\": False, \"engine\": \"map server\", \"readers_on_route\": None, \"note\": (\"route choice was not available (%s)\" % why) if why else \"\"}\n"
     "        try:\n"
     "            if self.planner is not None and self.planner.store is not None:\n"
     "                geo = [(float(p[1]), float(p[0])) for p in r.get(\"geometry\") or [] if len(p) >= 2]\n"
     "                plan[\"readers_on_route\"] = len(self.planner.store.readers().on_route(geo, float(self.cfg.get(\"covert_radius_m\") or 35)))\n"
     "        except Exception: pass\n"
     "        if covert: plan[\"covert_failed\"] = True\n"
     "        r[\"plan\"] = plan\n"
     "        return r\n"
     "\n"
     "    def route_note(self, plan=None):\n"
     "        \"\"\"one sentence about how the route was chosen ('' when there is nothing to say)\"\"\"\n"
     "        plan = plan if plan is not None else ((self.route or {}).get(\"plan\") or {})\n"
     "        if plan.get(\"covert_failed\"):\n"
     "            n = plan.get(\"readers_on_route\")\n"
     "            return \"Covert routing is not available right now, so this is the standard route%s.\" % (\"\" if n is None else \": it passes %d plate reader%s\" % (n, \"\" if n == 1 else \"s\"))\n"
     "        if routing is None or not plan.get(\"covert\"): return \"\"\n"
     "        return routing.summary(plan, self.units)\n"
     "\n"),
    ('            r = self.gev.route([(pos["lat"], pos["lon"]), (dest["lat"], dest["lon"])], self.profile)\n'
     '        except Exception as e:\n',
     '            r = self._route(pos, dest, provisional)\n'
     '        except Exception as e:\n'),
    # 6 keep the plan with the route, and in the state the windows read
    ('                          "provisional": bool(provisional)}\n',
     '                          "provisional": bool(provisional), "plan": r.get("plan") or {}}\n'),
    ('        n = {"status": "guiding", "error": "", "distance_m"',
     '        _pl = route.get("plan") or {}\n'
     '        self.state.update("nav", {"covert": bool(self.settings.get("covert")), "route_engine": _pl.get("engine"), "route_readers": _pl.get("readers_on_route"),\n'
     '                                  "route_avoided": _pl.get("readers_avoided"), "route_extra_s": _pl.get("extra_s"), "route_note": self.route_note(_pl)})\n'
     '        n = {"status": "guiding", "error": "", "distance_m"'),
    # 7 the rule changed while guiding
    ('        along, xtrack, seg = self._along(r["geo"], r["cum"], pos["lat"], pos["lon"])\n',
     '        if self._replan:                                                     # fastest / shortest / covert was switched while guiding: plan again from here\n'
     '            self._replan = False; self.state.set("nav.status", "re-routing")\n'
     '            if not self._plan(pos):\n'
     '                note = self.route_note()\n'
     '                if note and self.settings.get("speak_turns", True): self.say(note)\n'
     '            return\n'
     '        along, xtrack, seg = self._along(r["geo"], r["cum"], pos["lat"], pos["lon"])\n'),
    # 8 say it when the trip starts
    ('        return "Routing to %s: %s, about %d minutes. %s" % (d["label"], fmt_dist(r["distanceM"], self.units), mins, self._step_sentence(0, lead=True) or "")\n',
     '        return ("Routing to %s: %s, about %d minutes. %s %s" % (d["label"], fmt_dist(r["distanceM"], self.units), mins, self.route_note(), self._step_sentence(0, lead=True) or "")).replace("  ", " ").strip()\n'),
    # 9 the map can mark the readers still on the route
    ('                "points": [[round(a, 6), round(b, 6)] for a, b in r["geo"]]}\n',
     '                "points": [[round(a, 6), round(b, 6)] for a, b in r["geo"]],\n'
     '                "covert": bool((r.get("plan") or {}).get("covert")), "readers": (r.get("plan") or {}).get("readers") or [], "note": self.route_note(r.get("plan") or {})}\n'),
]

FRONT = [
    ('<span class="chip" id="chip-readers">deck readers (roadwatch)</span>',
     '<span class="chip" id="chip-readers">deck readers (roadwatch)</span>\n'
     '              <span class="chip" id="chip-covert" title="routes that pass the fewest plate readers">covert mode (dodge plate readers)</span>\n'
     '              <span class="chip" id="chip-shortest" title="off = the fastest route">shortest route</span>'),
    ("  $('chip-readers').classList.toggle('on', !!settings.deck_readers);\n",
     "  $('chip-readers').classList.toggle('on', !!settings.deck_readers);\n"
     "  if ($('chip-covert')) $('chip-covert').classList.toggle('on', !!settings.covert);\n"
     "  if ($('chip-shortest')) $('chip-shortest').classList.toggle('on', settings.route_pref === 'shortest');\n"),
    ("$('chip-readers').onclick = () => saveSettings({deck_readers: !settings.deck_readers});\n",
     "$('chip-readers').onclick = () => saveSettings({deck_readers: !settings.deck_readers});\n"
     "if ($('chip-covert')) $('chip-covert').onclick = () => saveSettings({covert: !settings.covert});\n"
     "if ($('chip-shortest')) $('chip-shortest').onclick = () => saveSettings({route_pref: settings.route_pref === 'shortest' ? 'fastest' : 'shortest'});\n"),
]

AGENT = [
    ('        {"id": "voice_alerts", "label": "VOICE: ALERTS ONLY", "kind": "button", "group": "Navigation"},\n',
     '        {"id": "voice_alerts", "label": "VOICE: ALERTS ONLY", "kind": "button", "group": "Navigation"},\n'
     '        {"id": "covert", "label": "COVERT MODE", "kind": "toggle", "group": "Navigation", "color": "alert"},\n'),
    ('        elif cid.startswith("tab_") or cid == "page_next":\n',
     '        elif cid == "covert":                                   # COVERT MODE: routes that pass the fewest plate readers (routing.py on the deck)\n'
     '            try:\n'
     '                r = http_json(args.hub + "/gev/settings", {"covert": bool(v)}, timeout=6)\n'
     '                on = bool((r.get("settings") or {}).get("covert")); hub.state("covert", 1 if on else 0); hub.log("covert mode %s" % ("on" if on else "off"))\n'
     '            except Exception as e: hub.log("covert: %s" % e, "warn")  # noqa\n'
     '        elif cid.startswith("tab_") or cid == "page_next":\n'),
    ('            n = http_json(args.hub + "/nav", timeout=2); m = nav_message(n)\n'
     '            if m != last_nav',
     '            n = http_json(args.hub + "/nav", timeout=2); m = nav_message(n)\n'
     '            _cv = 1 if n.get("covert") else 0                          # the switch follows the deck (set from the deck window, a voice, a restart)\n'
     '            if _cv != getattr(nav_message, "_cv", None): nav_message._cv = _cv; hub.state("covert", _cv)\n'
     '            if m != last_nav'),
]

FILES = [("nav.py", "~/cyberdeck/nav.py", NAV, "routing.Planner("),
         ("front.html", "~/cyberdeck/front.html", FRONT, 'id="chip-covert"'),
         ("deck_agent.py", "~/bimo/deck_agent.py", AGENT, '"id": "covert"')]


def patch(text, edits, name):
    problems = []
    for i, (old, _new) in enumerate(edits, 1):
        n = text.count(old)
        if n != 1: problems.append("%s: anchor %d found %d times: %r" % (name, i, n, old[:70]))
    if problems: return None, problems
    for old, new in edits: text = text.replace(old, new, 1)
    return text, []


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="write nothing")
    for name, default, _e, _m in FILES: ap.add_argument("--" + name.split(".")[0].replace("_", "-"), default=default, help="path of " + name)
    a = ap.parse_args()
    paths = {"nav.py": a.nav, "front.html": a.front, "deck_agent.py": a.deck_agent}
    todo, bad = [], []
    for name, _default, edits, marker in FILES:
        p = os.path.expanduser(paths[name])
        try: text = open(p, encoding="utf-8").read()
        except OSError as e: bad.append("%s: %s" % (p, e)); continue
        if marker in text: print("%-14s already patched: %s" % (name, p)); continue
        new, problems = patch(text, edits, name)
        if problems: bad.extend(problems); continue
        todo.append((name, p, new, len(edits)))
    if bad:
        print("NOTHING WRITTEN:"); [print("  " + b) for b in bad]; return 2
    if "nav.py" in [t[0] for t in todo] and not os.path.exists(os.path.join(os.path.dirname(os.path.expanduser(paths["nav.py"])), "routing.py")):
        print("NOTHING WRITTEN: routing.py is not next to nav.py yet (copy it there first)"); return 2
    for name, p, new, n in todo:
        if a.check: print("%-14s would apply %d edits: %s" % (name, n, p)); continue
        if not os.path.exists(p + TAG): shutil.copy2(p, p + TAG)
        tmp = p + ".tmp-routing"
        with open(tmp, "w", encoding="utf-8", newline="") as f: f.write(new)
        shutil.copymode(p, tmp); os.replace(tmp, p)
        print("%-14s patched (%d edits), backup %s" % (name, n, p + TAG))
    return 0


if __name__ == "__main__":
    sys.exit(main())
