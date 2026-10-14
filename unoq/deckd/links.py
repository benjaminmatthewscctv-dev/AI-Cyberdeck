"""USB links: the DiaGauge display (JPEG frames over CDC) and the GIGA input console (line protocol over CDC)."""
import io, time, threading, base64, queue
import serial
from core import find_port

ESC = "\x1b"


class Gauge(threading.Thread):
    """Pushes the newest rendered frame to the gauge. Frames are baseline 4:2:0 JPEG, 800x480: ESC _ J<len> ESC \\ + data, '.' = ack."""
    def __init__(self, cfg, state, render):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state; self.render = render
        self.ser = None; self.last_jpeg = b""; self.frames = 0; self.net = None; self.pause = threading.Event(); self._rate = []; self.fails = 0

    def _open(self):
        port = find_port(0x0483, 0x5740, self.cfg["gauge"].get("port", "auto"))
        if not port: return False
        s = serial.Serial(); s.port = port; s.baudrate = 115200; s.timeout = 0.1; s.write_timeout = 5; s.dtr = True; s.rts = False; s.open()   # never block forever if the display is unplugged mid-frame
        time.sleep(0.2); s.reset_input_buffer(); self.ser = s
        level = self.cfg["gauge"].get("backlight_level")
        if level is not None: self._apc("b%d" % level)
        return True

    def _apc(self, cmd): self.ser.write((ESC + "_" + cmd + ESC + "\\").encode("latin-1"))

    def _ack(self, timeout=3.0):
        t0 = time.time(); msg = b""
        while time.time() - t0 < timeout:
            b = self.ser.read(1)
            if not b: continue
            if b == b"." and not msg: return True
            msg += b
            if msg.endswith(b"\n"): return False
        raise serial.SerialException("gauge did not acknowledge the frame")

    def encode(self, image):
        buf = io.BytesIO()
        image.save(buf, "JPEG", quality=int(self.cfg["gauge"].get("jpeg_quality", 80)), subsampling=2, optimize=False, progressive=False)
        return buf.getvalue()

    def run(self):
        while True:
            period = 1.0 / max(0.2, float(self.cfg["gauge"].get("fps", 4))); t0 = time.time()
            try:
                self.last_jpeg = self.encode(self.render())         # rendered even without a gauge: the web view shows the same frame
                if self.pause.is_set(): time.sleep(0.2); continue                # firmware update in progress
                if self.ser is None and not self._open():
                    via_net = bool(self.net and self.net.send_frame(self.last_jpeg))       # gauge hangs off the GIGA: forward over WiFi
                    self.state.set("links.gauge", via_net); self.state.set("links.gauge_via", "giga wifi" if via_net else "")
                    if via_net: self.frames += 1
                    else: time.sleep(1.0)
                    d = period - (time.time() - t0)
                    if d > 0: time.sleep(d)
                    continue
                t_send = time.time()
                self._apc("J%d" % len(self.last_jpeg)); self.ser.write(self.last_jpeg)
                if not self._ack(): raise serial.SerialException("the display refused the frame")
                self.frames += 1; self.state.set("links.gauge", True); self.state.set("links.gauge_via", "usb"); self.fails = 0; self.state.set("links.gauge_note", "")
                self.state.set("links.gauge_send_ms", int((time.time() - t_send) * 1000))
            except (serial.SerialException, OSError):
                # The display has no reset line: once it stops acknowledging it stays wedged until it is power-cycled. Keep hammering it
                # and it can never settle, so back off and say plainly what it needs.
                self.fails += 1
                self.state.set("links.gauge", False); self.state.set("links.gauge_via", "")
                if self.fails >= 4:
                    self.state.set("links.gauge_note", "display not responding - power-cycle it (unplug its USB-C for a few seconds)")
                    time.sleep(20)
                try: self.ser and self.ser.close()
                except Exception: pass
                self.ser = None; time.sleep(1.0)
            except Exception as e:
                self.state.set("ui.render_error", repr(e)); time.sleep(1.0)
            self._rate.append(time.time()); del self._rate[:-20]
            if len(self._rate) > 1: self.state.set("links.gauge_fps", round((len(self._rate) - 1) / max(0.001, self._rate[-1] - self._rate[0]), 1))
            d = period - (time.time() - t0)
            if d > 0: time.sleep(d)


class GigaLink(threading.Thread):
    """Line protocol with the GIGA console (see deck_input.ino). Handlers: on_event(kind, arg), on_audio(mode, pcm_bytes, rate)."""
    def __init__(self, cfg, state):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state; self.ser = None
        self.tx = queue.Queue(); self.on_event = lambda kind, arg: None; self.on_audio = lambda mode, pcm, rate: None
        self._rec_mode = None; self._rec = bytearray(); self._rate = 16000; self.labels_sent = False
        self.net_sender = None; self.uinput = None; self.stats_sent = False

    # ---- sending
    @staticmethod
    def _esc(text): return text.replace("\\", "\\\\").replace("\n", "\\n").replace("\t", "\\t")
    def send(self, line):
        ns = self.net_sender
        if ns:
            try: ns(line); return
            except OSError: pass
        self.tx.put(line)
    def type_text(self, text):
        if self.uinput is not None and self.uinput.ok: self.uinput.type_text(text); return      # typed locally, no round trip through the GIGA
        text = "".join(c for c in text if c in "\n\t" or 32 <= ord(c) < 127)
        for i in range(0, len(text), 120): self.send("T," + self._esc(text[i:i + 120]))      # short lines: escapes must not be split
    def key(self, usage, mods=0):
        if self.uinput is not None and self.uinput.ok: self.uinput.key(usage, mods); return
        self.send("K,%02X,%02X" % (usage, mods))
    def status(self, text): self.send("S," + text[:60])
    def reply(self, text): self.send("R," + self._esc(text[:560]))
    def labels(self, buttons):
        for i, b in enumerate(buttons[:12]): self.send("B,%d,%s" % (i, str(b.get("label", ""))[:19]))

    # ---- receiving
    def handle_line(self, line):
        try: self._handle_line(line)
        except (ValueError, IndexError) as e: self.state.set("links.giga_note", "bad line from the GIGA: %s" % str(e)[:60])

    def _handle_line(self, line):
        if not line: return
        kind, _, rest = line.partition(",")
        if kind == "A":
            if self._rec_mode:
                try: self._rec += base64.b64decode(rest)
                except Exception: pass
        elif kind == "G":                                                   # the receiver on the GIGA's own RX pin (the Road Scout board)
            f = rest.split(",")
            if len(f) >= 9:
                try:
                    g = {"fix": int(f[0]), "lat": float(f[1]), "lon": float(f[2]), "alt": float(f[3]), "sats": int(f[4]),
                         "knots": float(f[5]), "course": float(f[6]), "utc": f[7], "date": f[8],
                         "mph": float(f[5]) * 1.15078, "kmh": float(f[5]) * 1.852, "alt_ft": float(f[3]) * 3.28084, "source": "giga"}
                    if len(f) >= 11: g["visible"] = int(f[9]); g["hdop"] = float(f[10])           # deck_input 0.16+: satellites in view, HDOP
                    self.state.update("gps_giga", g)
                    if self.state.get("gps.source") != "uno-q": self.state.update("gps", g)       # no UNO Q receiver: the GIGA's is the deck's GPS
                except ValueError: pass
        elif kind == "V":
            f = rest.split(",")
            if f[0] == "START":
                self._rec_mode = f[1] if len(f) > 1 else "ASK"; self._rate = int(f[2]) if len(f) > 2 else 16000; self._rec = bytearray()
                self.state.set("voice.status", "listening")
            elif f[0] == "STOP" and self._rec_mode:
                mode, pcm = self._rec_mode, bytes(self._rec); self._rec_mode = None; self._rec = bytearray()
                threading.Thread(target=self.on_audio, args=(mode, pcm, self._rate), daemon=True).start()
        elif kind == "E":
            k, _, arg = rest.partition(",")
            threading.Thread(target=self.on_event, args=(k, arg), daemon=True).start()
        elif kind == "D":
            f = rest.split(",", 5)
            if len(f) >= 6 and f[0] == "usb": self.state.update("giga_usb", {"gauge": f[1] == "1", "frames": int(f[2]), "frame_ms": int(f[3]), "frame_bytes": int(f[4]), "devices": f[5].strip()})
            elif f[0] == "gpspins": self.state.set("giga_gps_pins", ",".join(f[1:]))
            elif len(f) >= 6 and f[0] == "gps": self.state.update("giga_gps", {"locked": f[1] == "1", "port": f[2], "baud": int(f[3]), "sentences": int(f[4]), "raw_bytes": int(f[5])})
        elif kind == "H": self.state.set("links.giga_version", rest); self.labels_sent = False; self.stats_sent = False

    def run(self):
        buf = b""; last_ping = 0
        while True:
            try:
                if self.ser is None:
                    port = find_port(0x2341, None, self.cfg["giga"].get("port", "auto"))
                    if not port:
                        if not self.net_sender: self.state.set("links.giga", False)
                        time.sleep(1.0); continue
                    self.ser = serial.Serial(port, 115200, timeout=0.02); self.ser.dtr = True
                    self.state.set("links.giga", True); self.labels_sent = False; self.send("?")
                data = self.ser.read(4096)
                if data:
                    buf += data
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1); self.handle_line(line.decode("ascii", "replace").strip())
                while not self.tx.empty():
                    out = self.tx.get(); self.ser.write((out + "\n").encode("ascii", "replace"))
                    if out.startswith("T,"): time.sleep(len(out) * 0.005)             # the GIGA types at HID speed; do not overrun it
                if time.time() - last_ping > 2: last_ping = time.time(); self.ser.write(b"P\n")
            except (serial.SerialException, OSError):
                if not self.net_sender: self.state.set("links.giga", False)
                try: self.ser and self.ser.close()
                except Exception: pass
                self.ser = None; buf = b""; time.sleep(1.0)
