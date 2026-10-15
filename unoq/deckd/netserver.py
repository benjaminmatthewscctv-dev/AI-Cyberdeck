"""WiFi side of deckd: announces itself by UDP broadcast and accepts the GIGA's two TCP connections.
  control (port N)    line protocol, the same as over USB serial, plus  I,K / I,M / I,C / I,D  input events -> uinput
  service (port N+1)  deckd -> GIGA:  F<len> + JPEG (forwarded to the gauge),  T (transparent tunnel to the gauge),  O<len>,<crc> + .bin (GIGA OTA)
Both connections must start with  HELLO,<token>,<ctrl|service>. With an empty net.token the listener stays off."""
import socket, threading, time, hmac, zlib, subprocess


def _quickack(sock):
    if hasattr(socket, "TCP_QUICKACK"):
        try: sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
        except OSError: pass


class SockIO:
    """serial-like wrapper (write / read with timeout) around the tunnel socket, for the gauge flasher"""
    def __init__(self, sock): self.sock = sock
    def write(self, data): self.sock.settimeout(60); self.sock.sendall(data)      # the GIGA forwards at USB full speed at best: be patient
    def read(self, n=1, timeout=0.1):
        self.sock.settimeout(timeout)
        try: return self.sock.recv(n)
        except (socket.timeout, BlockingIOError): return b""


class NetServer:
    def __init__(self, cfg, state, giga, uinput):
        self.cfg = cfg; self.state = state; self.giga = giga; self.uinput = uinput
        self.service = None; self.service_lock = threading.Lock()          # held for one frame, or for a whole tunnel / OTA session
        self.ctrl = None

    def start(self):
        net = self.cfg.get("net", {})
        self.token = str(net.get("token") or "")
        if not self.token: self.state.set("links.net", "off (set net.token)"); return
        self.port = int(net.get("port", 47801))
        for port, handler in ((self.port, self._ctrl_conn), (self.port + 1, self._service_conn)):
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((net.get("host", "0.0.0.0"), port)); srv.listen(2)
            threading.Thread(target=self._accept, args=(srv, handler), daemon=True).start()
        threading.Thread(target=self._beacon, daemon=True).start()
        self.state.set("links.net", "listening")

    def _broadcasts(self):
        """255.255.255.255 plus every interface's own broadcast address (a hotspot may drop the limited broadcast)"""
        out = {"255.255.255.255"}
        try:
            for line in subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=3).stdout.splitlines():
                if " brd " in line: out.add(line.split(" brd ")[1].split()[0])
        except Exception: pass
        return out

    def _beacon(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        msg = ("DECKD,%d,%d" % (self.port, self.port + 1)).encode()
        # the GIGA's "DECK?" probe is answered straight back to the sender: unicast gets through access points that swallow broadcasts
        try:
            lst = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); lst.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); lst.bind(("0.0.0.0", 47800)); lst.settimeout(1.0)
        except OSError as e: lst = None; self.state.set("links.probe", "off: %s" % e)
        targets, refreshed = set(), 0
        while True:
            if time.time() - refreshed > 30: targets = self._broadcasts(); refreshed = time.time()
            for t in targets:
                try: s.sendto(msg, (t, 47800))
                except OSError: pass
            t0 = time.time()
            while lst is not None and time.time() - t0 < 1.0:
                try:
                    data, addr = lst.recvfrom(64)
                    if data.startswith(b"DECK?"): lst.sendto(msg, addr); self.state.set("links.probe", "answered %s" % addr[0])
                    elif data.startswith(b"BRIDGE,"):                      # the Pi's radar bridge announcing itself: use it by address
                        try: self.state.set("radar.beacon", "http://%s:%d" % (addr[0], int(data.decode().split(",")[1]))); self.state.set("radar.beacon_at", time.time())
                        except (ValueError, IndexError): pass
                except socket.timeout: break
                except OSError: break
            if lst is None: time.sleep(1.0)

    def _accept(self, srv, handler):
        while True:
            conn, addr = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=self._greet, args=(conn, addr, handler), daemon=True).start()

    def _greet(self, conn, addr, handler):
        try:
            conn.settimeout(5); line = b""
            while not line.endswith(b"\n") and len(line) < 200:
                b = conn.recv(1)
                if not b: break
                line += b
            f = line.decode("ascii", "replace").strip().split(",")
            if len(f) < 3 or f[0] != "HELLO" or not hmac.compare_digest(f[1].encode(), self.token.encode()): conn.close(); return
            handler(conn, addr)
        except OSError: pass

    # ---- control connection
    def _ctrl_conn(self, conn, addr):
        old, self.ctrl = self.ctrl, conn
        if old:
            try: old.close()
            except OSError: pass
        send_lock = threading.Lock()
        def sender(line):
            with send_lock: conn.sendall((line + "\n").encode("ascii", "replace"))
        self.giga.net_sender = sender; self.giga.labels_sent = False; self.giga.stats_sent = False
        self.state.set("links.giga", True); self.state.set("links.giga_via", "wifi " + addr[0])
        conn.settimeout(3.0); buf = b""; last_ping = 0
        try:
            sender("?")
            while self.ctrl is conn:
                if time.time() - last_ping > 2: last_ping = time.time(); sender("P")
                try: data = conn.recv(65536)
                except socket.timeout: continue
                if not data: break
                _quickack(conn)
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1); line = line.decode("ascii", "replace").strip()
                    if line.startswith("I,"): self._input(line)
                    else: self.giga.handle_line(line)
        except OSError: pass
        finally:
            if self.giga.net_sender is sender: self.giga.net_sender = None; self.state.set("links.giga_via", "")
            try: conn.close()
            except OSError: pass

    def _input(self, line):
        f = line.split(",")
        try:
            if f[1] == "K": self.uinput.key(int(f[2]), int(f[3]))
            elif f[1] == "M": self.uinput.move(int(f[2]), int(f[3]), int(f[4]))
            elif f[1] == "C": self.uinput.click(int(f[2]))
            elif f[1] == "D": self.uinput.button(int(f[2]), f[3] == "1")
        except (ValueError, IndexError): pass

    # ---- service connection
    def _service_conn(self, conn, addr):
        with self.service_lock:
            if self.service:
                try: self.service.close()
                except OSError: pass
            self.service = conn
        self.state.set("links.giga_service", True)

    def _drop_service(self):
        try: self.service and self.service.close()
        except OSError: pass
        self.service = None; self.state.set("links.giga_service", False)

    def _reply(self, timeout):
        self.service.settimeout(timeout); line = b""
        while not line.endswith(b"\n"):
            b = self.service.recv(1)
            if not b: raise OSError("closed")
            line += b
        return line.decode("ascii", "replace").strip()

    def send_frame(self, jpeg):
        """-> True when the gauge behind the GIGA acknowledged the frame"""
        if not self.service: return False
        with self.service_lock:
            if not self.service: return False
            try:
                self.service.sendall(b"F%d\n" % len(jpeg) + jpeg)
                r = self._reply(8.0)
                if r != ".": self.state.set("links.gauge_note", r.lstrip("!"))
                return r == "."
            except OSError: self._drop_service(); return False

    def ota_giga(self, data, log):
        if not self.service: raise RuntimeError("the GIGA is not connected over WiFi")
        with self.service_lock:
            try:
                self.service.settimeout(30.0)
                self.service.sendall(b"O%d,%08X\n" % (len(data), zlib.crc32(data) & 0xFFFFFFFF))
                for i in range(0, len(data), 8192):
                    self.service.sendall(data[i:i + 8192])
                    if (i // 8192) % 8 == 0: log("sent %d%%" % (i * 100 // len(data)))
                while True:                                              # progress lines, then "OK ..." or "!..."
                    r = self._reply(300.0); log("GIGA: " + r)
                    if r.startswith("OK") or r.startswith("!"): return r.startswith("OK")
            finally: self._drop_service()                                # the GIGA reboots; it reconnects by itself

    def tunnel(self):
        """context manager: exclusive transparent link to the gauge's serial port through the GIGA"""
        server = self
        class _T:
            def __enter__(s):
                server.service_lock.acquire()
                if not server.service: server.service_lock.release(); raise RuntimeError("the GIGA is not connected over WiFi")
                try: server.service.sendall(b"T\n")
                except OSError: server._drop_service(); server.service_lock.release(); raise
                time.sleep(0.2); return SockIO(server.service)
            def __exit__(s, *a): server._drop_service(); server.service_lock.release()
        return _T()
