#!/usr/bin/env python3
"""screen-keeper - keeps the Pi's 7" touchscreen alive through power dips.

The official 7" display is run by a small controller on its own board (I2C bus 11, address 0x45; this unit reports ID 0xc3) and a
touch chip (0x38). A dip on the 5 V rail - plugging in a USB device, the DiaGauge and its WiFi link board powering up - resets that
controller: panel power off (register 0x85 = 0) and backlight off (0x86 = 0). Nothing in the kernel notices, and the current
rpi-panel-attiny-regulator driver never sets 0x85 again (it only clears it when it starts), so the screen stays dark - or white,
once the backlight is back on over an unpowered panel.

What brings it back on this controller (found on deckhub 2026-09-22): 0x85 = 1 (panel power), then the backlight level, then the
touch driver re-attached. Things that do NOT: switching the output off/on in the compositor (backlight only -> white screen), and
re-binding the DSI driver with the desktop stopped.

Every 2 s: when the screen should be on (output enabled, DPMS on, bl_power 0, brightness above 0) but the controller reads panel
power 0 or backlight 0 twice in a row, it restores both and re-attaches touch. No desktop restart; the screen is back in a few
seconds. It also re-attaches touch whenever the driver is found unbound and the chip answers.
Journal: journalctl -u screen-keeper -f
"""
import glob, os, re, subprocess, time

POLL_S, REVIVE_GAP_S = 2.0, 5.0
REG_PORTA, REG_POWERON, REG_PWM = 0x81, 0x85, 0x86
# Panel scan direction (PORTA: LR = 0x04, UD = 0x08). It changes when the controller is reset, which turned the picture upside
# down (and later mirrored) after reboots. The lines act live; 0x08 (up/down only) was picked on the screen 2026-09-23 and gives the
# right picture with the DSI output at transform normal (kanshi); touch is then flipped on both axes (99-dsi-touch-rotate.rules).
# Confirmed on the screen 2026-09-23.
SCAN = 0x08
TOUCH_ADDR = "0038"


def log(msg): print(msg, flush=True)


def read_file(p, default=""):
    try:
        with open(p) as f: return f.read().strip()
    except OSError: return default


def write_file(p, value):
    try:
        with open(p, "w") as f: f.write(value)
        return True
    except OSError as e:
        log("%s: %s" % (p, e)); return False


def backlight_dir():
    for d in glob.glob("/sys/class/backlight/*"):
        if re.match(r"\d+-0045$", os.path.basename(d)): return d
    return None


def dsi_connector():
    c = glob.glob("/sys/class/drm/card*-DSI-*")
    return c[0] if c else None


def i2c_read(bus, reg, addr=0x45):
    r = subprocess.run(["i2cget", "-y", "-f", str(bus), hex(addr), hex(reg)], capture_output=True, text=True)
    return int(r.stdout.strip(), 16) if r.returncode == 0 and r.stdout.strip() else None


def i2c_write(bus, reg, value, addr=0x45):
    return subprocess.run(["i2cset", "-y", "-f", str(bus), hex(addr), hex(reg), hex(value)], capture_output=True).returncode == 0


def i2c_answers(bus, addr):
    return subprocess.run(["i2cget", "-y", "-f", str(bus), hex(addr)], capture_output=True).returncode == 0


def touch_node(bus): return "%d-%s" % (bus, TOUCH_ADDR)
def touch_bound(bus): return os.path.exists("/sys/bus/i2c/drivers/edt_ft5x06/" + touch_node(bus))


def attach_touch(bus, fresh=False):
    """(re)binds the touch driver; fresh=True unbinds first (the chip was reset under it)"""
    if fresh and touch_bound(bus): write_file("/sys/bus/i2c/drivers/edt_ft5x06/unbind", touch_node(bus)); time.sleep(0.3)
    if touch_bound(bus) or not i2c_answers(bus, 0x38): return False
    ok = write_file("/sys/bus/i2c/drivers/edt_ft5x06/bind", touch_node(bus))
    if ok: log("touch re-attached")
    return ok


def revive(bus, bl):
    level = int(read_file(bl + "/brightness", "255") or 255)
    i2c_write(bus, REG_POWERON, 1); time.sleep(0.15)             # panel power first: backlight over an unpowered panel = white
    i2c_write(bus, REG_PORTA, SCAN)                              # and the scan direction the desktop orientation assumes
    i2c_write(bus, REG_PWM, level)
    time.sleep(0.5)                                             # the touch chip comes out of reset with the panel
    attach_touch(bus, fresh=True)
    log("7-inch screen restored: panel power %s, backlight %s" % (i2c_read(bus, REG_POWERON), i2c_read(bus, REG_PWM)))


def main():
    log("keeping the 7-inch screen alive")
    bad, last_revive, last_touch_try, last_scan_logged = 0, 0.0, 0.0, None
    while True:
        bl, conn = backlight_dir(), dsi_connector()
        if bl and conn:
            bus = int(os.path.basename(bl).split("-")[0])
            wanted = (read_file(conn + "/enabled") == "enabled" and read_file(conn + "/dpms") == "On"
                      and read_file(bl + "/bl_power") == "0" and int(read_file(bl + "/brightness", "0") or 0) > 0)
            power, pwm = i2c_read(bus, REG_POWERON), i2c_read(bus, REG_PWM)
            if wanted and power is not None and pwm is not None and (power == 0 or pwm == 0):
                bad += 1
                if bad >= 2 and time.time() - last_revive >= REVIVE_GAP_S:
                    log("screen should be on but the controller reads panel power %d, backlight %d (reset by a power dip?)" % (power, pwm))
                    revive(bus, bl); last_revive = time.time(); bad = 0
            else:
                bad = 0
            scan = i2c_read(bus, REG_PORTA)
            if wanted and scan is not None and scan != SCAN:
                if scan != last_scan_logged:
                    log("panel scan direction was 0x%02x - setting 0x%02x (keeps the picture the right way up)" % (scan, SCAN))
                    last_scan_logged = scan
                i2c_write(bus, REG_PORTA, SCAN)
            if time.time() - last_touch_try > 30:
                last_touch_try = time.time(); attach_touch(bus)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
