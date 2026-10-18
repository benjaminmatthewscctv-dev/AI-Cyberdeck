#!/usr/bin/env python3
"""screen.py - the Pi 7" backlight for the deck window: a day/night toggle and a manual slider (MAP SET > Screen).

The brightness control in the deck window calls GET/POST /screen in cyberdeck.py, which is this module. Every change does
two things, so brightness is both instant and sticky:
  - the backlight is written now (/sys/class/backlight/*/brightness) for an immediate response;
  - the choice is saved to ~/ledmatrix/screen.json, the file the screendim service owns. screendim re-applies it every
    few seconds (so it survives a power-dip revive by screen-keeper) and, in "auto" mode, carries the screen back to the
    day/night schedule at the next sunrise or sunset.

screen.json = {"day": 1.0, "night": 0.05, "mode": "auto"|"manual", "manual": 0.5}
  mode "manual" - the screen holds `manual` until it is changed by hand (the slider, or the day/night buttons).
  mode "auto"   - screendim runs the day/night schedule it shares with the LED matrix; `day`/`night` are its two levels.
A deck with no screendim service still gets working brightness here (the direct sysfs write); it just won't auto-switch.
"""
from __future__ import annotations
import glob, json, os
from pathlib import Path

SCREEN = Path.home() / "ledmatrix" / "screen.json"
DEFAULTS = {"day": 1.0, "night": 0.05, "mode": "auto", "manual": 0.5}
MIN, MAX = 0.03, 1.0


def _clamp(v):
    try: v = float(v)
    except (TypeError, ValueError): return None
    return max(MIN, min(MAX, v))


def backlight():
    """the sysfs backlight dir: the official 7" panel controller (*-0045) if present, else the first one."""
    found = sorted(glob.glob("/sys/class/backlight/*"))
    if not found: return None
    for d in found:
        if os.path.basename(d).endswith("-0045"): return d
    return found[0]


def read_level():
    """(level 0..1, raw value, max) from the backlight, or (None, None, None) when there is no screen."""
    bl = backlight()
    if not bl: return None, None, None
    try:
        top = int(open(os.path.join(bl, "max_brightness")).read())
        val = int(open(os.path.join(bl, "brightness")).read())
        return (round(val / top, 3) if top else None), val, top
    except (OSError, ValueError): return None, None, None


def apply(level):
    """write the backlight now; True if it took (screendim, as root, also writes it, so a permission error here is fine)."""
    lv = _clamp(level); bl = backlight()
    if lv is None or not bl: return False
    try:
        top = int(open(os.path.join(bl, "max_brightness")).read())
        val = max(1, round(top * lv))                         # never 0: screen-keeper reads 0 as "screen off"
        with open(os.path.join(bl, "brightness"), "w") as f: f.write(str(val))
        return True
    except (OSError, ValueError): return False


def levels():
    try: return {**DEFAULTS, **json.loads(SCREEN.read_text())}
    except (OSError, ValueError): return dict(DEFAULTS)


def _write_levels(lv):
    try:
        SCREEN.parent.mkdir(parents=True, exist_ok=True)
        SCREEN.write_text(json.dumps(lv, indent=2))
        return True
    except OSError: return False


def state():
    lv = levels(); level, val, top = read_level()
    return {"ok": True, "has_screen": top is not None, "level": level, "value": val, "max": top,
            "mode": lv.get("mode", "auto"), "manual": lv["manual"], "day": lv["day"], "night": lv["night"]}


def update(body):
    """{level: 0..1} - a manual brightness, now (the slider); {preset: "day"|"night"} - that level, held;
       {preset: "auto"} or {mode: "auto"} - back to the day/night schedule; {day|night: 0..1} - edit a preset level."""
    lv = levels(); applied = None
    if "mode" in body and str(body["mode"]) in ("auto", "manual"): lv["mode"] = str(body["mode"])
    for k in ("day", "night", "manual"):
        if k in body:
            c = _clamp(body[k])
            if c is not None: lv[k] = c
    if "level" in body:                                       # the slider: a manual level, applied now and held
        c = _clamp(body["level"])
        if c is not None: lv["manual"] = c; lv["mode"] = "manual"; applied = c
    preset = str(body.get("preset") or "")
    if preset in ("day", "night"):                            # one tap to the day or night level, held until changed
        lv["mode"] = "manual"; lv["manual"] = _clamp(lv[preset]); applied = lv["manual"]
    elif preset == "auto": lv["mode"] = "auto"                # let screendim take it (day/night by the sun)
    if lv["mode"] == "manual" and applied is None: applied = _clamp(lv["manual"])
    _write_levels(lv)
    took = apply(applied) if applied is not None else False   # auto: leave the level to screendim's next tick
    return {**state(), "applied": applied, "wrote_backlight": took}
