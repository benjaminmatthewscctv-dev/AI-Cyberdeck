"""The ESP32-S3 audio/video satellite (esp32_av/deck_av): speaker for text-to-speech, camera for the vision model and the camera page.
It announces itself on UDP 47803 ("DECKAV,<token>,<port>,<fw>"; "DECKAV_BTN" / "DECKAV_LONG" for its button); everything else is one
TCP request per connection to its service port - see the protocol at the top of deck_av.ino."""
import socket, threading, time, wave, json, hmac

ANNOUNCE_PORT = 47803


class AV(threading.Thread):
    def __init__(self, cfg, state):
        super().__init__(daemon=True); self.cfg = cfg; self.state = state
        self.addr = None; self.port = 47810; self.seen = 0; self.on_button = lambda kind: None
        self.cam_lock = threading.Lock(); self.last_jpeg = b""; self.last_jpeg_t = 0

    @property
    def token(self): return str(self.cfg.get("net", {}).get("token") or "")
    @property
    def online(self): return bool(self.addr) and time.time() - self.seen < 20

    def run(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("", ANNOUNCE_PORT)); s.settimeout(2)
        while True:
            try: data, addr = s.recvfrom(128)
            except socket.timeout: self.state.set("links.av", self.online); continue
            f = data.decode("ascii", "replace").split(",")
            if len(f) < 3 or not self.token or not hmac.compare_digest(f[1].encode(), self.token.encode()): continue
            self.addr = addr[0]; self.port = int(f[2]) if f[2].isdigit() else 47810; self.seen = time.time()
            self.state.update("av", {"ip": self.addr, "fw": f[3] if len(f) > 3 else "?"}); self.state.set("links.av", True)
            kind = {"DECKAV_BTN": "snapshot", "DECKAV_LONG": "long", "DECKAV_VOICE": "voice", "DECKAV_SHORT": "short"}.get(f[0])
            if kind: threading.Thread(target=self.on_button, args=(kind,), daemon=True).start()

    def _request(self, line, payload=b"", timeout=10):
        if not self.online: raise OSError("AV satellite offline")
        s = socket.create_connection((self.addr, self.port), timeout=timeout); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.sendall(line.encode() + b"\n"); return s

    def _simple(self, cmd, args="", timeout=10):
        s = self._request("%s %s %s" % (cmd, self.token, args), timeout=timeout)
        try: return s.makefile("rb").readline().decode().strip()
        finally: s.close()

    def info(self): return json.loads(self._simple("INFO"))
    def stop(self):
        try: self._simple("STOP", timeout=3)
        except OSError: pass
    def volume(self, pct): return self._simple("VOL", str(int(pct)))
    def mic_gain(self, quarters): return self._simple("GAIN", str(int(quarters)))

    def jpeg(self, max_age=0.0):
        with self.cam_lock:
            if self.last_jpeg and time.time() - self.last_jpeg_t <= max_age: return self.last_jpeg
            s = self._request("JPG %s" % self.token)
            try:
                f = s.makefile("rb"); n = int(f.readline() or 0); data = f.read(n) if n else b""
            finally: s.close()
            if data[:2] == b"\xff\xd8": self.last_jpeg = data; self.last_jpeg_t = time.time()
            return data

    def record(self, ms=5000):
        """record now for ms milliseconds (dashboard "talk" button, scripted capture) -> (pcm, rate)"""
        s = self._request("REC %s %d" % (self.token, int(ms)), timeout=ms / 1000.0 + 20)
        try:
            f = s.makefile("rb"); head = (f.readline() or b"0 0").split()
            n, rate = int(head[0]), int(head[1] if len(head) > 1 else 16000)
            return f.read(n) if n else b"", rate
        finally: s.close()

    def recording(self):
        """the last push-to-talk recording from the satellite's microphone -> (pcm s16le mono, sample rate)"""
        s = self._request("MIC %s" % self.token, timeout=20)
        try:
            f = s.makefile("rb"); head = (f.readline() or b"0 0").split()
            n, rate = int(head[0]), int(head[1] if len(head) > 1 else 16000)
            return f.read(n) if n else b"", rate
        finally: s.close()

    def play_wav(self, path):
        """streams a WAV (any rate, 16-bit; stereo is folded to mono) and returns when it has been played"""
        with wave.open(path, "rb") as w:
            rate, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth(); pcm = w.readframes(w.getnframes())
        if width != 2: raise ValueError("16-bit WAV expected")
        if ch == 2:
            import array
            a = array.array("h", pcm); pcm = array.array("h", [(a[i] + a[i + 1]) // 2 for i in range(0, len(a) - 1, 2)]).tobytes()
        s = self._request("PLAY %s %d %d" % (self.token, rate, len(pcm)), timeout=15)
        try:
            for i in range(0, len(pcm), 4096): s.sendall(pcm[i:i + 4096])           # the board plays while it receives; TCP flow control paces us
            s.settimeout(len(pcm) / 2 / rate + 15); return s.makefile("rb").readline().decode().strip() == "OK"
        finally: s.close()

    def update(self, data, log):
        s = self._request("UPDATE %s %d" % (self.token, len(data)), timeout=30)
        try:
            for i in range(0, len(data), 4096):
                s.sendall(data[i:i + 4096])
                if (i // 4096) % 32 == 0: log("sent %d%%" % (i * 100 // len(data)))
            s.settimeout(60); r = s.makefile("rb").readline().decode().strip(); log("AV: " + (r or "no reply")); return r == "OK"
        finally: s.close()
