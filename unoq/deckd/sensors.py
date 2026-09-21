"""Modulino Thermo + Movement, read through the UNO Q's MCU.

The MCU sketch (mcu_sensors.ino) provides the RPC method "read_sensors" on the Arduino Bridge; the Linux side reaches the MCU through
arduino-router, a MessagePack-RPC hub on a unix socket. A tiny MessagePack codec is included so deckd needs no extra package.
"""
import socket, struct, threading, time, math, subprocess


def pack(o):
    if o is None: return b"\xc0"
    if o is True: return b"\xc3"
    if o is False: return b"\xc2"
    if isinstance(o, int):
        if 0 <= o < 128: return struct.pack("B", o)
        if -32 <= o < 0: return struct.pack("b", o)
        return b"\xd3" + struct.pack(">q", o) if o < 0 else b"\xcf" + struct.pack(">Q", o)
    if isinstance(o, float): return b"\xcb" + struct.pack(">d", o)
    if isinstance(o, str):
        b = o.encode(); n = len(b)
        return (struct.pack("B", 0xa0 | n) if n < 32 else b"\xd9" + struct.pack("B", n) if n < 256 else b"\xda" + struct.pack(">H", n)) + b
    if isinstance(o, (list, tuple)):
        n = len(o); return (struct.pack("B", 0x90 | n) if n < 16 else b"\xdc" + struct.pack(">H", n)) + b"".join(pack(x) for x in o)
    raise TypeError(type(o))


class NeedMore(Exception): pass


def unpack(b, i=0):
    """returns (object, next_index); raises NeedMore when the buffer ends early"""
    def take(n):
        nonlocal i
        if i + n > len(b): raise NeedMore()
        v = b[i:i + n]; i += n; return v
    t = take(1)[0]
    if t < 0x80: return t, i
    if t >= 0xe0: return t - 256, i
    if 0xa0 <= t <= 0xbf: return take(t & 31).decode("utf-8", "replace"), i
    if 0x90 <= t <= 0x9f or t in (0xdc, 0xdd):
        n = t & 15 if t < 0xa0 else struct.unpack(">H" if t == 0xdc else ">I", take(2 if t == 0xdc else 4))[0]
        out = []
        for _ in range(n): v, i = unpack(b, i); out.append(v)
        return out, i
    if 0x80 <= t <= 0x8f or t in (0xde, 0xdf):
        n = t & 15 if t < 0x90 else struct.unpack(">H" if t == 0xde else ">I", take(2 if t == 0xde else 4))[0]
        out = {}
        for _ in range(n): k, i = unpack(b, i); v, i = unpack(b, i); out[str(k)] = v
        return out, i
    if t == 0xc0: return None, i
    if t == 0xc2: return False, i
    if t == 0xc3: return True, i
    fixed = {0xcc: ">B", 0xcd: ">H", 0xce: ">I", 0xcf: ">Q", 0xd0: ">b", 0xd1: ">h", 0xd2: ">i", 0xd3: ">q", 0xca: ">f", 0xcb: ">d"}
    if t in fixed: f = fixed[t]; return struct.unpack(f, take(struct.calcsize(f)))[0], i
    if t in (0xd9, 0xda, 0xdb, 0xc4, 0xc5, 0xc6):
        w = {0xd9: 1, 0xda: 2, 0xdb: 4, 0xc4: 1, 0xc5: 2, 0xc6: 4}[t]; n = int.from_bytes(take(w), "big"); v = take(n)
        return (v.decode("utf-8", "replace") if t >= 0xd9 else bytes(v)), i
    raise ValueError("unsupported msgpack type 0x%02x" % t)


class Router:
    def __init__(self, path): self.path = path; self.sock = None; self.msgid = 0; self.buf = b""
    def call(self, method, *params, timeout=1.0):
        if self.sock is None:
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); self.sock.settimeout(timeout); self.sock.connect(self.path); self.buf = b""
        self.msgid = (self.msgid + 1) & 0x7fffffff
        self.sock.sendall(pack([0, self.msgid, method, list(params)]))
        while True:
            try:
                msg, n = unpack(self.buf); self.buf = self.buf[n:]
                if isinstance(msg, list) and len(msg) == 4 and msg[0] == 1 and msg[1] == self.msgid:
                    if msg[2] is not None: raise RuntimeError(str(msg[2]))
                    return msg[3]
            except NeedMore:
                chunk = self.sock.recv(4096)
                if not chunk: raise ConnectionError("router closed the socket")
                self.buf += chunk
    def close(self):
        try: self.sock and self.sock.close()
        finally: self.sock = None


class Sensors(threading.Thread):
    def __init__(self, cfg, state): super().__init__(daemon=True); self.cfg = cfg; self.state = state

    def run(self):
        if not hasattr(socket, "AF_UNIX"): return
        r = Router(self.cfg["sensors"]["router_socket"]); down_since = None; last_reset = 0
        while True:
            try:
                # "temperature,humidity,ax,ay,az,gx,gy,gz,flags"  flags bit0 = thermo present, bit1 = movement present
                f = [float(x) for x in str(r.call("read_sensors")).split(",")]
                flags = int(f[8])
                if flags & 1: self.state.update("thermo", {"temperature": f[0], "temperature_f": f[0] * 9 / 5 + 32, "humidity": f[1]})
                if flags & 2:
                    ax, ay, az = f[2], f[3], f[4]
                    self.state.update("move", {"ax": ax, "ay": ay, "az": az, "gx": f[5], "gy": f[6], "gz": f[7],
                                               "roll": math.degrees(math.atan2(ay, az)), "pitch": math.degrees(math.atan2(-ax, math.hypot(ay, az))),
                                               "g": math.sqrt(ax * ax + ay * ay + az * az)})
                self.state.set("links.mcu", True); down_since = None
                time.sleep(1.0 / max(1, self.cfg["sensors"].get("poll_hz", 5)))
            except Exception as e:
                self.state.set("links.mcu", False); self.state.set("links.mcu_error", str(e)); r.close(); time.sleep(2.0)
                # After a cold power-up the sketch's registration with the router sometimes never lands; after a reset it always does.
                down_since = down_since or time.time(); cmd = self.cfg["sensors"].get("mcu_reset_cmd")
                if cmd and "not available" in str(e) and time.time() - down_since > 25 and time.time() - last_reset > 90:
                    last_reset = time.time(); self.state.set("links.mcu_resets", (self.state.get("links.mcu_resets") or 0) + 1)
                    try: subprocess.run(cmd, shell=True, timeout=30, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    except Exception: pass
