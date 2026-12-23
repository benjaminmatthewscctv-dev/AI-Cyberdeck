#!/usr/bin/env python3
"""gauge-reviver - brings the DiaGauge display back when it drops off the Pi's USB.

Why it drops: on a supply that does not negotiate 5 A, the Pi 5 limits its four USB ports to 600 mA together. The display plus the
link board inside it (a Nano ESP32 with WiFi) can go past that - plugging something in, or a WiFi transmit burst - and the Pi cuts
USB power. The display goes dark and does not come back by itself.

What it does, every couple of seconds:
  - is the display on USB (/dev/serial/by-id/*DiaGauge*)?
  - every 30 s, when no other program has its port open, does it answer (`m`, vitals)? DTR stays low for the check, so the
    link board does not take it for an app and switch its WiFi off.
  - gone for 8 s, or twice silent: power-cycle the USB ports with uhubctl (the Pi 5 feeds them from one switch, so this is a real
    power cycle for everything on USB - the link board restarts with it).
  - never more than once a minute; after 4 cycles in a row that did not help, it stops and leaves USB alone until the display
    is back and working by itself (replugged or powered again, then in use or answering). It used to try again every 10 minutes
    for ever: with the gauge unplugged or dead that reset the 7" screen and dropped every USB device all day long.
  - only a display that was running and then went away is revived. One that is simply not plugged in (not seen since the service
    started) is left alone: every power cycle surges the 5 V rail, which resets the 7" screen's controller (screen-keeper then
    brings it back, but there is no reason to do that every minute for a gauge that is not there).
  Every action goes to the journal and to /run/gauge-reviver.json.

  journalctl -u gauge-reviver -f            watch it
  GAUGE_REVIVER_HUBS="1 2 3 4"              which uhubctl hub locations to cycle (default: all four root hubs)
"""
import glob, json, os, subprocess, sys, time

try:
    import serial
except ImportError:
    sys.exit("gauge-reviver needs pyserial (sudo apt install python3-serial)")

BY_ID = "/dev/serial/by-id/*DiaGauge*"
HUBS = os.environ.get("GAUGE_REVIVER_HUBS", "1 2 3 4").split()
POLL_S, CHECK_EVERY_S, ABSENT_S = 2.0, 30.0, 8.0
MIN_GAP_S, GIVE_UP_AFTER = 60.0, 4
STATE = "/run/gauge-reviver.json"

state = {"display": "unknown", "last_ok": None, "last_cycle": None, "cycles": 0, "note": "starting"}


def log(msg):
    print(msg, flush=True)                       # systemd puts it in the journal
    state["note"] = msg


def save():
    try:
        with open(STATE + ".tmp", "w") as f: json.dump(state, f)
        os.replace(STATE + ".tmp", STATE)
    except OSError:
        pass


def display_port():
    ports = glob.glob(BY_ID)
    return ports[0] if ports else None


def in_use(port):
    """another program (deckd, the app bridge, deck.py) has the port open: leave it alone"""
    return subprocess.run(["fuser", "-s", os.path.realpath(port)]).returncode == 0


def answers(port):
    try:
        s = serial.Serial()
        s.port = port; s.baudrate = 115200; s.timeout = 0.2; s.write_timeout = 1.0
        s.dtr = False; s.rts = False                  # not an app: the display must not report a USB host to the link board
        s.open()
        try:
            s.reset_input_buffer()
            s.write(b"\x1b_m\x1b\\")
            got, t0 = b"", time.time()
            while time.time() - t0 < 1.5 and b"vitals" not in got:
                got += s.read(512)
            return b"vitals" in got
        finally:
            s.close()
    except (OSError, serial.SerialException):
        return False


def power_cycle(reason):
    log("reviving the display (%s): power-cycling USB" % reason)
    for hub in HUBS: subprocess.run(["uhubctl", "-l", hub, "-a", "off"], capture_output=True)
    time.sleep(3.0)                                   # long enough for the display's supply to really drop
    for hub in HUBS: subprocess.run(["uhubctl", "-l", hub, "-a", "on"], capture_output=True)
    state["last_cycle"] = time.time(); state["cycles"] += 1


def main():
    absent_since, silent, failed_cycles, last_check, last_cycle = None, 0, 0, 0.0, 0.0
    seen, said_not_seen, gave_up = False, False, False
    log("watching for the DiaGauge display")
    while True:
        now = time.time()
        port = display_port()
        trouble = None
        if port is None:
            if not seen:
                state["display"] = "not connected"
                if not said_not_seen: log("no DiaGauge on USB - nothing to revive until it has been seen"); said_not_seen = True
                save(); time.sleep(POLL_S); continue
            if absent_since is None: absent_since = now; log("display left USB")
            state["display"] = "absent"
            if now - absent_since >= ABSENT_S: trouble = "not on USB for %d s" % (now - absent_since)
        else:
            if not seen: log("display on USB"); seen = True
            if absent_since is not None: log("display is back on USB")
            absent_since = None
            if now - last_check >= CHECK_EVERY_S:
                last_check = now
                if in_use(port):
                    state["display"] = "in use"; silent = 0
                    if gave_up: log("display is in use again - reviving is back on"); gave_up = False; failed_cycles = 0
                elif answers(port):
                    if state["display"] != "ok": log("display answers")
                    state["display"] = "ok"; state["last_ok"] = now; silent = 0; failed_cycles = 0; gave_up = False
                else:
                    silent += 1; state["display"] = "silent"
                    if not gave_up: log("display on USB but not answering (%d)" % silent)
                    if silent >= 2: trouble = "on USB but not answering"
        if trouble:
            if gave_up:
                state["display"] = "given up"             # no more cycles until it is in use or answers again
            elif failed_cycles >= GIVE_UP_AFTER:
                gave_up = True; state["display"] = "given up"
                log("%d power cycles did not bring it back - leaving USB alone until the display is back and working "
                    "(check its power and cable)" % GIVE_UP_AFTER)
            elif now - last_cycle >= MIN_GAP_S:
                power_cycle(trouble); last_cycle = time.time(); failed_cycles += 1
                absent_since = None; silent = 0; last_check = time.time() - CHECK_EVERY_S + 10   # check it ~10 s after power returns
        save()
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
