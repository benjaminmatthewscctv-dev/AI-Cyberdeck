#!/usr/bin/env python3
"""phone_screen.py - the phone as the Nav display's computer (owner 2026-10-23: "a second screen to my phone").

The phone draws a SEPARATE landscape screen at exactly the display's canvas size (an Android virtual display, created through
the scrcpy server over adb), apps run on it in their landscape layout while the phone itself stays in portrait / locked, and
this Pi only forwards: H.264 from the phone -> MJPEG -> the display's mirror port as a "phone" source (the display then takes
over full screen beside its rail). Taps on the display go back to the phone and land on that screen; the display's key
buttons are back / home / recent / volume.

  phone link  adb over WiFi. Android allows Wireless debugging only while the phone is a Wi-Fi CLIENT; when the phone is the
              hotspot (the car), it is reached through the legacy listener (adb tcpip 5555), which survives until the
              phone reboots. This program switches the phone into that mode whenever it sees it through Wireless debugging
              (home WiFi), and in the car connects to <hotspot gateway>:5555.
  server      scrcpy-server v4.1 (~/phone-screen/scrcpy-server-v4.1, Apache-2.0, checksum-verified), pushed to the phone.
  display     found by its UDP beacon (5832) or phone_screen.display in cyberdeck.yaml.

Runs as the user unit phone-screen.service; log ~/cyberdeck/logs/phone_screen.log. The display's END button stops the
session for STOP_AFTER_END_S; it comes back by itself after that (or at once with `systemctl --user restart phone-screen`).
"""
import json, os, random, re, socket, struct, subprocess, sys, threading, time

HOME = os.path.expanduser("~")
LOG = os.path.join(HOME, "cyberdeck", "logs", "phone_screen.log")
SERVER_JAR = os.path.join(HOME, "phone-screen", "scrcpy-server-v4.1")
SERVER_VERSION = "4.1"
DEVICE_JAR = "/data/local/tmp/bimo-scrcpy-server.jar"
CFG = {}
try:
    import yaml
    with open(os.path.join(HOME, "cyberdeck", "cyberdeck.yaml")) as f: CFG = (yaml.safe_load(f) or {}).get("phone_screen") or {}
except Exception: pass
ENABLED = bool(CFG.get("enabled", True))
TCPIP_PORT = int(CFG.get("tcpip_port") or 5555)
PHONE_HOSTS = list(CFG.get("phone_hosts") or [])          # extra addresses to try (the hotspot gateway is always tried)
DISPLAY_HOST = str(CFG.get("display") or "")
FPS = int(CFG.get("fps") or 30); BITRATE = int(CFG.get("bit_rate") or 4000000)   # 30 fps / 4 Mbps since the display moved to its own link (2 MB/s, 4 ms; was 24 / 2.5 on the hotspot); QSCALE = int(CFG.get("qscale") or 9)
DPI = int(CFG.get("dpi") or 200)                          # the virtual screen's density: lower = more on screen, smaller text
CODEC = str(CFG.get("codec") or "h264")
# extra MediaCodec options for the phone's encoder (scrcpy video_codec_options), e.g. "profile:int=1" for Baseline. Default none:
# Baseline was tried 2026-10-24 and did not change the display decoder's one-frame hold-back, and High compresses better.
CODEC_OPTS = str(CFG.get("codec_options") or "")                  # h264 = the display decodes the phone's own stream (the Pi only forwards); mjpeg = transcode here
SCREEN_OFF = bool(CFG.get("phone_screen_off", True))           # the phone's own panel off while the second screen runs
START_APP = str(CFG.get("start_app") if CFG.get("start_app") is not None else "com.google.android.apps.maps")
STOP_AFTER_END_S = int(CFG.get("stop_after_end_s") or 600)
CONTROL = os.path.join(HOME, ".config", "cyberdeck", "phone_screen.json")   # {"on": true|false}: the DeckD app's switch (deck app /phone_screen)
STATUS = os.path.join(HOME, ".cache", "phone_screen.status.json")           # what the app shows under the switch
AUTO = bool(CFG.get("auto", False))                                         # true = run whenever the phone is reachable, without the switch
MIRROR_PORT, BEACON_PORT = 5833, 5832
MAGIC = b"BMR1"; T_JPEG, T_HELLO, T_PING, T_TOUCH, T_KEY, T_ACK, T_BYE, T_H264 = 1, 2, 3, 4, 5, 6, 8, 9   # 9 both ways: an H.264 unit to the display, a key frame request back

def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    with open(LOG, "a") as f: f.write(line + "\n")

def wanted():
    try:
        with open(CONTROL) as f: return bool(json.load(f).get("on"))
    except (OSError, ValueError): return AUTO

def status(state, **kw):
    try:
        os.makedirs(os.path.dirname(STATUS), exist_ok=True)
        with open(STATUS + ".tmp", "w") as f: json.dump(dict(kw, state=state, t=time.time()), f)
        os.replace(STATUS + ".tmp", STATUS)
    except OSError: pass

def adb(*args, serial=None, timeout=20):
    cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
    try: r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout); return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired: return 124, "timeout"

# ---------------------------------------------------------------- the phone
def gateway():
    """the default route's gateway: on the car's hotspot that is the phone itself"""
    try:
        out = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", out); return m.group(1) if m else ""
    except Exception: return ""

def adb_devices():
    _, out = adb("devices")
    return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]

def is_usb(serial): return not re.match(r"^[\d.]+:\d+$", serial) and "adb-" not in serial and "_adb-tls" not in serial

def enable_tcpip():
    """a phone seen through Wireless debugging (adb-tls mDNS name or ip:port other than TCPIP_PORT): switch it to the legacy
    listener so it stays reachable when it becomes the hotspot"""
    ips = []
    for s in adb_devices():
        if is_usb(s): continue
        if s.endswith(":%d" % TCPIP_PORT): continue
        _, a = adb("shell", "ip -4 addr show wlan0", serial=s, timeout=10)
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", a)
        rc, out = adb("tcpip", str(TCPIP_PORT), serial=s, timeout=15)
        log("phone %s (%s): adb tcpip %d -> %s" % (s, m.group(1) if m else "?", TCPIP_PORT, out[:80] or rc))
        if m: ips.append(m.group(1)); time.sleep(3)
    return ips

def find_phone():
    """an adb serial for the phone (never the UNO Q on USB): an existing tcp connection, else connect to the hotspot gateway
    or a configured address on TCPIP_PORT"""
    for s in adb_devices():
        if re.match(r"^[\d.]+:%d$" % TCPIP_PORT, s):
            # a listed connection can be dead: the phone moved networks (car hotspot -> home WiFi) and kept adb's old address,
            # and every push then timed out once a minute. Keep it only if it answers.
            rc, _ = adb("shell", "true", serial=s, timeout=6)
            if rc == 0: remember_phone(s.split(":")[0]); return s
            log("phone at %s does not answer: dropping that connection" % s); adb("disconnect", s, timeout=6)
    ips = enable_tcpip()
    for h in ips + [gateway()] + PHONE_HOSTS + known_phones():
        if not h: continue
        target = h if ":" in h else "%s:%d" % (h, TCPIP_PORT)
        rc, out = adb("connect", target, timeout=10)
        if "connected to" in out and "unable" not in out and "failed" not in out:
            time.sleep(1)
            if target in adb_devices(): remember_phone(h.split(":")[0]); return target
    return None

KNOWN_PHONES = os.path.join(HOME, ".cache", "phone_screen.hosts.json")   # every address the phone answered on (hotspot, home WiFi, ...)
def known_phones():
    try: return [str(h) for h in json.load(open(KNOWN_PHONES))][:6]
    except (OSError, ValueError): return []
def remember_phone(ip):
    hs = [ip] + [h for h in known_phones() if h != ip]
    try:
        with open(KNOWN_PHONES, "w") as f: json.dump(hs[:6], f)
    except OSError: pass

# ---------------------------------------------------------------- the display
def find_display():
    if DISPLAY_HOST: return DISPLAY_HOST
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("", BEACON_PORT)); s.settimeout(6)
        d, a = s.recvfrom(512); j = json.loads(d.decode(errors="replace"))
        return j.get("ip") or a[0]
    except Exception: return ""
    finally: s.close()

class Display:
    def __init__(self, host):
        self.s = socket.create_connection((host, MIRROR_PORT), timeout=6); self.s.settimeout(None)
        self.lock = threading.Lock(); self.ack = None; self.closed = False; self.ended = False
    def send(self, t, payload=b""):
        with self.lock: self.s.sendall(MAGIC + struct.pack("<BBHI", t, 0, 0, len(payload)) + payload)
    def recv_loop(self, on_touch, on_key, on_ack, on_keyframe=lambda: None):
        buf = b""
        try:
            while True:
                c = self.s.recv(65536)
                if not c: break
                buf += c
                while len(buf) >= 12:
                    if buf[:4] != MAGIC: buf = b""; break
                    t = buf[4]; n = struct.unpack("<I", buf[8:12])[0]
                    if len(buf) < 12 + n: break
                    p = buf[12:12 + n]; buf = buf[12 + n:]
                    try: j = json.loads(p.decode(errors="replace") or "{}")
                    except ValueError: j = {}
                    if t == T_TOUCH: on_touch(j)
                    elif t == T_KEY: on_key(j.get("k", ""))
                    elif t == T_ACK: self.ack = (int(j.get("w") or 0), int(j.get("h") or 0)); on_ack(self.ack)
                    elif t == T_H264: on_keyframe()
                    elif t == T_BYE: self.ended = True; break
        except OSError: pass
        self.closed = True
    def close(self):
        try: self.s.close()
        except OSError: pass

# ---------------------------------------------------------------- one session
class Session:
    def __init__(self, serial, disp):
        self.serial, self.disp = serial, disp; self.procs = []; self.ctl = None; self.ctl_lock = threading.Lock()
        self.w, self.h = 1448, 720;                         # the display's full-screen mirror canvas (1600 - rail); a later ACK resizes it
        self.port = 27183 + random.randint(0, 900); self.scid = random.randint(1, 0x7fffffff)

    def ctl_send(self, b):
        with self.ctl_lock:
            if self.ctl:
                try: self.ctl.sendall(b)
                except OSError: pass

    def touch(self, j):
        st = int(j.get("s", -1)); action = {1: 0, 0: 1, 2: 2}.get(st)
        if action is None: return
        x = max(0, min(self.w - 1, int(float(j.get("x", 0)) * self.w))); y = max(0, min(self.h - 1, int(float(j.get("y", 0)) * self.h)))
        pressure = 0 if action == 1 else 0xFFFF
        # TYPE_INJECT_TOUCH_EVENT: action u8, pointer id i64 (-2 = generic finger), x i32, y i32, w u16, h u16, pressure u16, action button i32, buttons i32
        self.ctl_send(struct.pack(">BBqiiHHHii", 2, action, -2, x, y, self.w, self.h, pressure, 0, 0))

    def key(self, k):
        if k == "back":
            for a in (0, 1): self.ctl_send(struct.pack(">BB", 4, a))           # TYPE_BACK_OR_SCREEN_ON
            return
        code = {"home": 3, "recent": 187, "volup": 24, "voldown": 25}.get(k)
        if code is None: return
        for a in (0, 1): self.ctl_send(struct.pack(">BBiii", 0, a, code, 0, 0))   # TYPE_INJECT_KEYCODE: action, keycode, repeat, meta

    def resize(self, ack):
        w, h = ack
        # the virtual screen keeps its size: the display scales to its canvas (resizing it while the encoder starts crashed the
        # server: VideoConstraints null), and the canvas flips between views as the takeover runs
        if (w, h) != (self.w, self.h): log("display canvas %dx%d (virtual screen stays %dx%d)" % (w, h, self.w, self.h))

    def run(self):
        s = self.serial
        # Android stops drawing its extra screens while the phone sleeps (seen: 0 bytes with the screen off, 5 MB / 10 s awake):
        # wake it, and the server's keep_active keeps it from sleeping again; its own panel is switched off below
        adb("shell", "input keyevent KEYCODE_WAKEUP", serial=s, timeout=10)
        rc, out = adb("push", SERVER_JAR, DEVICE_JAR, serial=s, timeout=60)
        if rc != 0: log("push failed: %s" % out[:120]); return
        name = "localabstract:scrcpy_%08x" % self.scid
        adb("forward", "tcp:%d" % self.port, name, serial=s)
        args = ["CLASSPATH=" + DEVICE_JAR, "app_process", "/", "com.genymobile.scrcpy.Server", SERVER_VERSION,
                "scid=%08x" % self.scid, "log_level=info", "tunnel_forward=true", "audio=false", "control=true",
                "video_codec=h264", "max_fps=%d" % FPS, "video_bit_rate=%d" % BITRATE] + (["video_codec_options=%s" % CODEC_OPTS] if CODEC_OPTS else []) + [
                "new_display=%dx%d/%d" % (self.w, self.h, DPI), "vd_system_decorations=true", "flex_display=true", "display_ime_policy=local",   # the keyboard opens on the second screen, not the phone's (switched-off) panel   # flex: the display may ask for another size (RESIZE_DISPLAY); a fixed one crashed the server
                "raw_stream=true", "send_dummy_byte=true", "keep_active=true", "screen_off_timeout=86400000", "cleanup=true"] + (["send_frame_meta=true"] if CODEC == "h264" else [])   # screen_off_timeout: the phone's own timeout (it dozed after a few minutes) is lifted for the session and restored after
        srv = subprocess.Popen(["adb", "-s", s, "shell", " ".join(args)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.procs.append(srv)
        threading.Thread(target=lambda: [log("phone: " + l.rstrip()[:160]) for l in srv.stdout if l.strip()], daemon=True).start()
        vid = None
        for _ in range(40):                                   # the forward accepts at once; the dummy byte says the server is there
            time.sleep(0.25)
            try:
                v = socket.create_connection(("127.0.0.1", self.port), timeout=3)
                if v.recv(1) == b"\x00": vid = v; break
                v.close()
            except OSError: pass
        if not vid: log("the phone's screen server never answered"); return
        try: self.ctl = socket.create_connection(("127.0.0.1", self.port), timeout=5); self.ctl.settimeout(None)
        except OSError as e: log("control socket: %s" % e)
        vid.settimeout(None)
        log("second screen %dx%d @%d dpi on %s" % (self.w, self.h, DPI, s))
        if START_APP:
            n = START_APP.encode()[:255]; self.ctl_send(struct.pack(">BB", 16, len(n)) + n)          # TYPE_START_APP
        if SCREEN_OFF:
            def panel_off():
                time.sleep(3); self.ctl_send(struct.pack(">BB", 10, 0)); log("phone panel off (the second screen keeps running)")   # TYPE_SET_DISPLAY_POWER
            threading.Thread(target=panel_off, daemon=True).start()
        if CODEC == "h264": return self.forward_h264(vid)
        ff = subprocess.Popen(["ffmpeg", "-hide_banner", "-loglevel", "warning", "-probesize", "32768", "-f", "h264", "-i", "pipe:0", "-an", "-c:v", "mjpeg", "-q:v", str(QSCALE), "-pix_fmt", "yuvj420p",
                               "-f", "mjpeg", "pipe:1"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.procs.append(ff)
        def pump():
            tot = 0; t = time.time(); first = True
            try:
                while True:
                    b = vid.recv(65536)
                    if not b: break
                    if first: log("video: first %d bytes from the phone: %s" % (len(b), b[:8].hex())); first = False
                    tot += len(b)
                    if time.time() - t >= 10: log("video: %d KB in 10 s from the phone" % (tot // 1024)); tot = 0; t = time.time()
                    ff.stdin.write(b); ff.stdin.flush()
            except (OSError, ValueError): pass
            try: ff.stdin.close()
            except OSError: pass
        threading.Thread(target=pump, daemon=True).start()
        threading.Thread(target=self.disp.recv_loop, args=(self.touch, self.key, self.resize), daemon=True).start()
        buf = bytearray(); n = 0; t0 = time.time()
        while not self.disp.closed:
            c = ff.stdout.read1(65536) if hasattr(ff.stdout, "read1") else os.read(ff.stdout.fileno(), 65536)
            if not c: break
            buf += c
            while True:
                a = buf.find(b"\xff\xd8"); e = buf.find(b"\xff\xd9", a + 2) if a >= 0 else -1
                if a < 0 or e < 0: break
                frame = bytes(buf[a:e + 2]); del buf[:e + 2]
                try: self.disp.send(T_JPEG, frame); n += 1
                except OSError: self.disp.closed = True; break
            if time.time() - t0 >= 30: log("sent %d frames in 30 s (%.1f/s), %.0f KB/frame" % (n, n / 30.0, len(frame) / 1024.0 if n else 0)); n = 0; t0 = time.time()
        log("session over (%s)" % ("ended on the display" if self.disp.ended else "link closed"))

    def keyframe(self):
        now = time.time()
        if now - getattr(self, "_kf_t", 0) > 3.0:              # each one restarts the phone's encoder: a stall, then blocky frames
            self._kf_t = now
            cfg = getattr(self, "_config", None)
            log("display asked for a key frame (config cached: %s)" % (len(cfg) if cfg else 'none'))
            if cfg:                                            # the display gets the stream config at once, the key frame follows
                try: self.disp.send(T_H264, bytes([1]) + cfg)
                except OSError: pass
            self.ctl_send(struct.pack(">B", 17))               # TYPE_RESET_VIDEO: config + key frame again

    def watch_switch(self, vid):
        t0 = time.time()
        while True:
            time.sleep(1)
            stalled = not getattr(self, "_got_video", False) and time.time() - t0 > 12
            if self.disp.closed or stalled:                  # the display gave up (it drops a source that sends nothing for 15 s), or no video at all
                if stalled: log("no video from the phone in 12 s: restarting the session")
                self.disp.closed = True
                for so in (vid, self.disp.s):
                    try: so.shutdown(socket.SHUT_RDWR)
                    except OSError: pass
                return
            if not wanted():
                log("switched off in the app: ending the second screen")
                self.disp.closed = True
                for so in (vid, self.disp.s):
                    try: so.shutdown(socket.SHUT_RDWR)
                    except OSError: pass
                return

    def forward_h264(self, vid):
        threading.Thread(target=self.watch_switch, args=(vid,), daemon=True).start()
        status("running", phone=self.serial, size="%dx%d" % (self.w, self.h))
        """the phone's packets as they are: 12-byte frame meta (pts with bit63 = config, bit62 = key frame; size) + data ->
        BMR1 type 9 (flag byte: bit0 config, bit1 key frame); scrcpy's own bits: 63 session, 62 config, 61 key frame to the display, which decodes them with its video engine"""
        threading.Thread(target=self.disp.recv_loop, args=(self.touch, self.key, self.resize, self.keyframe), daemon=True).start()
        def rd(n):
            b = bytearray()
            while len(b) < n:
                c = vid.recv(n - len(b))
                if not c: raise EOFError
                b += c
            return bytes(b)
        n = kb = 0; t0 = time.time(); dropped = 0; skip_to_key = False; tst = 0.0
        import fcntl, termios
        try: self.disp.s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 320 * 1024)   # the kernel doubles it: room for the 450 KB limit below
        except OSError: pass
        def outq():
            try: return struct.unpack("i", fcntl.ioctl(self.disp.s.fileno(), termios.TIOCOUTQ, bytes(4)))[0]
            except OSError: return 0
        try:
            while not self.disp.closed:
                ptsf, size = struct.unpack(">QI", rd(12))
                if not getattr(self, "_got_video", False): self._got_video = True; log("video: first packet from the phone (%d bytes)" % size)
                if ptsf >> 63 & 1: continue                 # session header (bit 63, 12 bytes, no payload): only with stream meta on
                data = rd(size)
                flags = (1 if ptsf >> 62 & 1 else 0) | (2 if ptsf >> 61 & 1 else 0)   # scrcpy 4.1: bit 62 config, bit 61 key frame
                if flags & 1: self._config = data; log("stream config %d bytes: %s" % (len(data), data[:12].hex()))
                # never let video queue up on a slow link (a tap was answered by minute-old frames): when more than ~450 KB is
                # still unsent (~0.4 s on the UNO Q link), drop frames up to the next key frame and ask the phone for one. The
                # limit was 150-200 KB: a 150 ms radio hiccup tripped it, and every trip restarts the phone's encoder (blocky)
                if flags & 2: skip_to_key = False
                if not (flags & 1) and (skip_to_key or outq() > 450 * 1024):
                    if not skip_to_key: skip_to_key = True; self.keyframe()
                    dropped += 1; continue
                self.disp.send(T_H264, bytes([flags]) + data); n += 1; kb += size
                if time.time() - tst > 10: tst = time.time(); status("running", phone=self.serial, size="%dx%d" % (self.w, self.h), fps=round(n / max(1.0, time.time() - t0), 1))
                if time.time() - t0 >= 30: status("running", phone=self.serial, size="%dx%d" % (self.w, self.h), fps=round(n / 30.0, 1))
                if time.time() - t0 >= 30: log("forwarded %d H.264 frames in 30 s (%.1f/s), %.0f KB/frame, %d dropped (link backed up)" % (n, n / 30.0, kb / 1024.0 / max(n, 1), dropped)); n = kb = dropped = 0; t0 = time.time()
        except (EOFError, OSError) as e:
            log("h264 forward stopped: %s" % (e or "phone closed the stream"))
        log("session over (%s)" % ("ended on the display" if self.disp.ended else "link closed"))

    def stop(self):
        for p in self.procs:
            try: p.terminate()
            except Exception: pass
        try: adb("forward", "--remove", "tcp:%d" % self.port, serial=self.serial)
        except Exception: pass
        if self.ctl:
            try: self.ctl.close()
            except OSError: pass

def main():
    if not ENABLED: log("phone_screen disabled in cyberdeck.yaml"); return
    if not os.path.exists(SERVER_JAR): log("missing %s" % SERVER_JAR); return
    log("phone_screen starting (%s)" % ("auto" if AUTO else "waits for the DeckD app's switch"))
    pause_until = 0.0; last_note = ""
    while True:
        if not wanted():
            if last_note != "off": status("off"); last_note = "off"
            pause_until = 0.0; time.sleep(2); continue
        if time.time() < pause_until: status("paused", note="ended on the display; back in %d s" % (pause_until - time.time())); time.sleep(5); continue
        serial = find_phone()
        if not serial:
            note = "no phone on adb (home: Wireless debugging on; car: phone restarted? needs adb tcpip once at home)"
            status("waiting for the phone", note="phone not reachable over debugging: after a phone restart open Wireless debugging once on home WiFi")
            if note != last_note: log(note); last_note = note
            time.sleep(15); continue
        host = find_display()
        if not host:
            if last_note != "no display": log("no display beacon"); last_note = "no display"
            status("waiting for the display", note="no display beacon on this network")
            time.sleep(10); continue
        last_note = ""
        try:
            disp = Display(host)
            disp.send(T_HELLO, json.dumps({"name": "phone screen", "role": "phone", "w": 1448, "h": 720, "touch": True}).encode())
            for _ in range(20):                               # the display answers the hello with its canvas size
                if disp.ack: break
                try:
                    disp.s.settimeout(0.3); h = disp.s.recv(12)
                    if h[:4] == MAGIC and h[4] == T_ACK:
                        n = struct.unpack("<I", h[8:12])[0]; p = b""
                        while len(p) < n: p += disp.s.recv(n - len(p))
                        j = json.loads(p.decode() or "{}"); disp.ack = (int(j.get("w") or 1448), int(j.get("h") or 720))
                except (OSError, ValueError): pass
            disp.s.settimeout(None)
        except OSError as e:
            log("display %s: %s" % (host, e)); time.sleep(10); continue
        sess = Session(serial, disp)
        try: sess.run()
        except Exception as e: log("session error: %s" % e)
        finally: sess.stop(); disp.close()
        if disp.ended: pause_until = time.time() + STOP_AFTER_END_S; log("ended on the display: paused %d s" % STOP_AFTER_END_S)
        else: time.sleep(5)

if __name__ == "__main__":
    main()
