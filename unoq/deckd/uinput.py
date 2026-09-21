"""Virtual keyboard + mouse on the UNO Q through /dev/uinput. The GIGA sends HID usages; they are mapped to Linux key codes here.
Needs write access to /dev/uinput (install.sh adds a udev rule for the "input" group)."""
import os, struct, time, threading

EV_SYN, EV_KEY, EV_REL = 0, 1, 2
REL_X, REL_Y, REL_WHEEL = 0, 1, 8
BTN = {1: 0x110, 2: 0x111, 4: 0x112}                               # GIGA button bits -> BTN_LEFT / RIGHT / MIDDLE
MODS = {0x01: 29, 0x02: 42, 0x04: 56, 0x08: 125}                   # ctrl shift alt super
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT, UI_DEV_CREATE = 0x40045564, 0x40045565, 0x40045566, 0x5501

USAGE = {0x28: 28, 0x29: 1, 0x2a: 14, 0x2b: 15, 0x2c: 57, 0x2d: 12, 0x2e: 13, 0x2f: 26, 0x30: 27, 0x31: 43, 0x33: 39, 0x34: 40, 0x35: 41,
         0x36: 51, 0x37: 52, 0x38: 53, 0x39: 58, 0x44: 87, 0x45: 88, 0x49: 110, 0x4a: 102, 0x4b: 104, 0x4c: 111, 0x4d: 107, 0x4e: 109,
         0x4f: 106, 0x50: 105, 0x51: 108, 0x52: 103}
for i, k in enumerate([30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44]): USAGE[4 + i] = k
for i in range(10): USAGE[0x1e + i] = 2 + i                        # 1..9, 0
for i in range(10): USAGE[0x3a + i] = 59 + i                       # F1..F10

_PAIRS = {"-": "_", "=": "+", "[": "{", "]": "}", "\\": "|", ";": ":", "'": '"', "`": "~", ",": "<", ".": ">", "/": "?"}
_PUSE = {"-": 0x2d, "=": 0x2e, "[": 0x2f, "]": 0x30, "\\": 0x31, ";": 0x33, "'": 0x34, "`": 0x35, ",": 0x36, ".": 0x37, "/": 0x38}


def ascii_usage(c):
    """-> (hid usage, needs shift) or None"""
    if "a" <= c <= "z": return 4 + ord(c) - 97, False
    if "A" <= c <= "Z": return 4 + ord(c) - 65, True
    if "1" <= c <= "9": return 0x1e + ord(c) - 49, False
    if c == "0": return 0x27, False
    if c in "!@#$%^&*()": return 0x1e + "!@#$%^&*()".index(c), True
    if c in _PUSE: return _PUSE[c], False
    for plain, shifted in _PAIRS.items():
        if c == shifted: return _PUSE[plain], True
    return {" ": (0x2c, False), "\n": (0x28, False), "\t": (0x2b, False)}.get(c)


class UInput:
    def __init__(self):
        self.fd = None; self.lock = threading.Lock(); self.error = ""
        try:
            import fcntl
            fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
            for ev in (EV_KEY, EV_REL, EV_SYN): fcntl.ioctl(fd, UI_SET_EVBIT, ev)
            for code in list(USAGE.values()) + list(MODS.values()) + list(BTN.values()): fcntl.ioctl(fd, UI_SET_KEYBIT, code)
            for rel in (REL_X, REL_Y, REL_WHEEL): fcntl.ioctl(fd, UI_SET_RELBIT, rel)
            os.write(fd, struct.pack("80sHHHHI", b"AI Cyberdeck GIGA console", 0x03, 0x2341, 0x0266, 1, 0) + b"\0" * (4 * 64 * 4))
            fcntl.ioctl(fd, UI_DEV_CREATE); time.sleep(0.3); self.fd = fd
        except Exception as e: self.error = str(e)

    @property
    def ok(self): return self.fd is not None

    def _emit(self, events):
        now = time.time(); sec = int(now); usec = int((now - sec) * 1e6)
        data = b"".join(struct.pack("llHHi", sec, usec, t, c, v) for t, c, v in events + [(EV_SYN, 0, 0)])
        with self.lock: os.write(self.fd, data)

    def key(self, usage, mods=0):
        code = USAGE.get(usage)
        if code is None or not self.ok: return
        held = [k for bit, k in MODS.items() if mods & bit]
        if held: self._emit([(EV_KEY, k, 1) for k in held])
        self._emit([(EV_KEY, code, 1)]); self._emit([(EV_KEY, code, 0)])
        if held: self._emit([(EV_KEY, k, 0) for k in reversed(held)])

    def move(self, dx, dy, wheel=0):
        ev = [(EV_REL, REL_X, dx)] * bool(dx) + [(EV_REL, REL_Y, dy)] * bool(dy) + [(EV_REL, REL_WHEEL, wheel)] * bool(wheel)
        if ev and self.ok: self._emit(ev)

    def button(self, b, down):
        if b in BTN and self.ok: self._emit([(EV_KEY, BTN[b], 1 if down else 0)])

    def click(self, b): self.button(b, True); self.button(b, False)

    def type_text(self, text):
        for c in text:
            u = ascii_usage(c)
            if u: self.key(u[0], 0x02 if u[1] else 0); time.sleep(0.004)
