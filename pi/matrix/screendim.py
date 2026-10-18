#!/usr/bin/env python3
"""screendim - day/night backlight for the Pi's 7" touchscreen, on the same schedule as the LED matrix.

The schedule (sunrise/sunset at home, set times, or manual) comes from the matrix settings in ~/ledmatrix/config.json;
the screen's own levels live in ~/ledmatrix/screen.json: {"day": 1.0, "night": 0.05, "mode": "auto", "manual": 0.5}.
"mode": "manual" (set by the deck window's brightness control, cyberdeck screen.py) holds the "manual" level until it is
changed by hand; "auto" runs the day/night schedule. The level is written only when it changes, so a hand change sticks.
screen-keeper restores whatever level is set here after a power dip.
"""
from __future__ import annotations

import glob
import json
import logging
import time
from pathlib import Path

import dimming

HOME = Path.home() / "ledmatrix"
SCREEN = HOME / "screen.json"
# day/night are the two auto levels; mode "manual" + manual is the deck window's override (cyberdeck screen.py writes this file)
DEFAULTS = {"day": 1.0, "night": 0.05, "mode": "auto", "manual": 0.5}
log = logging.getLogger("screendim")


def levels() -> dict:
    try:
        return {**DEFAULTS, **json.loads(SCREEN.read_text())}
    except (OSError, ValueError):
        SCREEN.write_text(json.dumps(DEFAULTS, indent=2))
        return dict(DEFAULTS)


def matrix_cfg() -> dict:
    try:
        return json.loads((HOME / "config.json").read_text())
    except (OSError, ValueError):
        return {}


def backlight() -> Path | None:
    found = sorted(glob.glob("/sys/class/backlight/*"))
    return Path(found[0]) if found else None


def apply(level: float) -> int:
    bl = backlight()
    if bl is None:
        return -1
    top = int((bl / "max_brightness").read_text())
    value = max(1, round(top * max(0.0, min(1.0, level))))     # never 0: screen-keeper reads 0 as "screen off"
    (bl / "brightness").write_text(str(value))
    return value


def target() -> tuple[str, float]:
    cfg, lv = matrix_cfg(), levels()
    if lv.get("mode") == "manual":                             # the deck window set a brightness by hand: hold it
        return "manual", max(0.0, min(1.0, float(lv.get("manual", lv["day"]))))
    s = dimming.settings(cfg)
    if s["mode"] == "manual":
        return "day", float(lv["day"])
    # reuse the matrix's schedule with the screen's own levels
    _, info = dimming.effective({**cfg, "dimming": {**s, "day": 1.0, "night": 0.5}})
    period = info["period"]
    return period, float(lv[period])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    last = None
    while True:
        try:
            period, level = target()
            if (period, level) != last:
                value = apply(level)
                log.info("%s: screen backlight %d%% (%d)", period, round(level * 100), value)
                last = (period, level)
        except Exception as exc:
            log.warning("screendim: %s", exc)
        time.sleep(3)                                          # short, so a hand change from the deck window lands quickly


if __name__ == "__main__":
    main()
