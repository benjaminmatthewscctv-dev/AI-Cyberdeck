#!/usr/bin/env python3
"""gauge-display - the DiaGauge as the Pi's second screen, which the Gauge Link app can take over.

Desktop (the normal state): a virtual output GAUGE-1 (800x480) sits to the right of the 7" screen; windows dragged onto it show on
the gauge. It is captured with grim, JPEG-encoded (baseline 4:2:0, what the gauge decodes in hardware) and sent over USB, one frame in
flight, at most 8 per second (the gauge's limit), and only when the picture changed (plus one every few seconds as a keepalive).

Takeover: the Gauge Link app (or anything else) connects to TCP 47830 and the gauge is its until it lets go:
    HELLO,<deck token>\\n             -> OK gauge-display <version>\\n   (or !token / !busy)
    F<len>\\n + <len> bytes of JPEG   -> .\\n when it is on the gauge, or !<reason>\\n
    C<command>\\n                     -> the gauge's reply to that console command, one line, e.g. Cb3 (backlight)
    R\\n                              -> releases the gauge (so does closing the connection); the desktop comes back
While a client holds it the desktop capture pauses.

The labwc key bindings that create/remove GAUGE-1 are in labwc-keybinds.xml (installed into ~/.config/labwc/rc.xml).
Runs in the desktop session as a user service; journalctl --user -u gauge-display -f
"""
import glob, hashlib, io, json, os, re, socket, subprocess, sys, threading, time

import serial
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sensing_panel, deck_panel

# What the gauge shows when no app has taken it: "dashboard" (= "auto", the default since 0.3) = the deck dashboard (system, GPS, CSI,
# both cameras - deck_panel.py); "sensing" = the room-sensing page alone; "desktop" = the virtual second screen GAUGE-1.
# Set with:  gauge_display.py mode dashboard|sensing|desktop|auto
MODE_FILE = os.path.expanduser("~/.config/gauge-display/mode")
SENSING_URL = os.environ.get("GAUGE_SENSING_URL", "http://100.100.233.56:8000/api/status")
SENSING_PERIOD_S = 0.5

VERSION = "0.3"
PORT = int(os.environ.get("GAUGE_DISPLAY_PORT", "47830"))
OUTPUT = "GAUGE-1"
MAX_FPS, KEEPALIVE_S, QUALITY = 8.0, 5.0, int(os.environ.get("GAUGE_DISPLAY_QUALITY", "70"))
BY_ID = "/dev/serial/by-id/*DiaGauge*"
STATE_FILE = os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "gauge-display.json")


def log(msg): print(msg, flush=True)


def deck_token():
    """GAUGE_TOKEN, else ~/.config/gauge-display/token (mode 600), else net.token from a deckd config on this machine"""
    t = os.environ.get("GAUGE_TOKEN")
    if t: return t
    try:
        with open(os.path.expanduser("~/.config/gauge-display/token"), encoding="utf-8") as f:
            t = f.read().strip()
            if t: return t
    except OSError:
        pass
    for path in ("~/.config/deckd/config.yaml", "~/deckd/config.yaml"):
        try:
            text = open(os.path.expanduser(path), encoding="utf-8").read()
            m = re.search(r"^net:\s*\n(?:[ \t]+.*\n)*?[ \t]+token:\s*[\"']?([^\"'\n#]+)", text, re.M)
            if m and m.group(1).strip(): return m.group(1).strip()
        except OSError:
            pass
    return ""


TOKEN = deck_token()


# ---------------------------------------------------------------- the gauge on USB
class Gauge:
    def __init__(self):
        self.s = None; self.lock = threading.Lock(); self.frames = 0; self.errors = 0

    def ensure(self):
        if self.s: return True
        ports = glob.glob(BY_ID)
        if not ports: return False
        try:
            self.s = serial.Serial(ports[0], 115200, timeout=0.05, write_timeout=3)
            time.sleep(0.2); self.s.reset_input_buffer()
            log("gauge connected on %s" % os.path.realpath(ports[0]))
            return True
        except (OSError, serial.SerialException) as e:
            log("gauge not openable yet: %s" % e); self.s = None; return False

    def drop(self, why):
        if self.s:
            log("gauge link lost (%s)" % why)
            try: self.s.close()
            except Exception: pass
        self.s = None

    def frame(self, jpeg):
        """-> None when shown, else the reason"""
        with self.lock:
            if not self.ensure(): return "gauge not on USB"
            try:
                self.s.reset_input_buffer()
                self.s.write(b"\x1b_J%d\x1b\\" % len(jpeg) + jpeg)
                t0, msg = time.time(), b""
                while time.time() - t0 < 3:
                    b = self.s.read(1)
                    if not b: continue
                    if b == b"." and not msg: self.frames += 1; return None
                    msg += b
                    if b == b"\n": self.errors += 1; return msg.decode("latin-1").strip().lstrip("!") or "refused"
                self.drop("no acknowledgement"); return "no acknowledgement"
            except (OSError, serial.SerialException) as e:
                self.drop(str(e)); return "USB error"

    def command(self, cmd):
        with self.lock:
            if not self.ensure(): return "!gauge not on USB"
            try:
                self.s.reset_input_buffer(); self.s.write(b"\x1b_" + cmd.encode("latin-1") + b"\x1b\\")
                t0, out, last = time.time(), b"", time.time()
                while time.time() - t0 < 1.5:
                    b = self.s.read(256)
                    if b: out += b; last = time.time()
                    elif out and time.time() - last > 0.2: break
                return out.decode("latin-1").strip().replace("\r", "").replace("\n", " | ") or "ok"
            except (OSError, serial.SerialException) as e:
                self.drop(str(e)); return "!USB error"


gauge = Gauge()


# ---------------------------------------------------------------- the virtual output on the desktop
def wl_env():
    rt = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
    socks = sorted(glob.glob(os.path.join(rt, "wayland-[0-9]")))
    if not socks: return None
    env = dict(os.environ, XDG_RUNTIME_DIR=rt, WAYLAND_DISPLAY=os.path.basename(socks[0]))
    return env


def outputs(env):
    r = subprocess.run(["wlr-randr"], env=env, capture_output=True, text=True, timeout=10)
    res, cur = {}, None
    for line in r.stdout.splitlines():
        m = re.match(r"^(\S+)\s", line)
        if m: cur = m.group(1); res[cur] = {"enabled": False, "width": 0}; continue
        if cur and "Enabled: yes" in line: res[cur]["enabled"] = True
        m = re.match(r"^\s+(\d+)x(\d+) px.*current", line)
        if cur and m: res[cur]["width"] = int(m.group(1))
    return res


def ensure_output(env):
    outs = outputs(env)
    if OUTPUT not in outs:
        log("creating the virtual output %s" % OUTPUT)
        subprocess.run(["wtype", "-M", "logo", "-M", "ctrl", "-M", "alt", "-M", "shift", "-k", "F11",
                        "-m", "shift", "-m", "alt", "-m", "ctrl", "-m", "logo"], env=env, timeout=10)
        time.sleep(1.0); outs = outputs(env)
        if OUTPUT not in outs: log("labwc did not create %s (key bindings missing from rc.xml?)" % OUTPUT); return False
    right = max([o["width"] for n, o in outs.items() if n != OUTPUT and o["enabled"]] or [800])
    if not outs[OUTPUT]["enabled"] or outs[OUTPUT]["width"] != 800:
        subprocess.run(["wlr-randr", "--output", OUTPUT, "--custom-mode", "800x480", "--pos", "%d,0" % right], env=env, timeout=10)
    return True


def capture(env):
    r = subprocess.run(["grim", "-o", OUTPUT, "-t", "ppm", "-"], env=env, capture_output=True, timeout=5)
    if r.returncode != 0 or not r.stdout: return None
    img = Image.open(io.BytesIO(r.stdout)).convert("RGB")
    if img.size != (800, 480): img = img.resize((800, 480))
    b = io.BytesIO(); img.save(b, "JPEG", quality=QUALITY, subsampling=2, optimize=False, progressive=False)
    return b.getvalue()


# ---------------------------------------------------------------- takeover clients
remote = {"client": None, "addr": None, "since": None, "frames": 0}
remote_lock = threading.Lock()


def read_line(f, limit=200):
    line = f.readline(limit)
    return line.decode("latin-1").strip() if line else None


def serve_client(conn, addr):
    conn.settimeout(10)
    f = conn.makefile("rb")
    hello = read_line(f)
    if not TOKEN or hello != "HELLO," + TOKEN:
        conn.sendall(b"!token\n"); conn.close(); return
    with remote_lock:
        old = remote["client"]
        remote.update(client=conn, addr=addr[0], since=time.time(), frames=0)
    if old:
        try: old.sendall(b"!link: another device took the gauge\n"); old.close()
        except OSError: pass
    log("%s took the gauge" % addr[0])
    conn.sendall(("OK gauge-display %s\n" % VERSION).encode())
    conn.settimeout(120)                                # a client that goes quiet for 2 minutes lets go
    try:
        while True:
            line = read_line(f)
            if line is None or line == "R": break
            if line.startswith("F"):
                n = int(line[1:] or 0)
                if not 0 < n <= 512 * 1024: conn.sendall(b"!bad frame length\n"); break
                data = f.read(n)
                if len(data) != n: break
                err = gauge.frame(data)
                remote["frames"] += 0 if err else 1
                conn.sendall(b".\n" if err is None else ("!" + err + "\n").encode())
            elif line.startswith("C"):
                conn.sendall((gauge.command(line[1:]) + "\n").encode("latin-1", "replace"))
            else:
                conn.sendall(b"!unknown\n")
    except (OSError, ValueError):
        pass
    finally:
        with remote_lock:
            if remote["client"] is conn:
                remote.update(client=None, addr=None, since=None)
                log("%s released the gauge; back to the desktop" % addr[0])
        try: conn.close()
        except OSError: pass


def server():
    srv = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    srv.bind(("::", PORT)); srv.listen(4)
    log("takeover service on TCP %d%s" % (PORT, "" if TOKEN else " (NO TOKEN FOUND - every client will be refused)"))
    while True:
        conn, addr = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        threading.Thread(target=serve_client, args=(conn, addr), daemon=True).start()


# ---------------------------------------------------------------- main loop: the desktop, when nobody has taken the gauge
def write_state(mode, showing, desktop_frames, sensing_frames):
    try:
        with open(STATE_FILE + ".tmp", "w") as f:
            json.dump({"version": VERSION, "mode": mode, "showing": showing, "remote": remote["addr"], "remote_frames": remote["frames"],
                       "desktop_frames": desktop_frames, "sensing_frames": sensing_frames, "gauge_connected": gauge.s is not None,
                       "gauge_frames": gauge.frames, "gauge_errors": gauge.errors}, f)
        os.replace(STATE_FILE + ".tmp", STATE_FILE)
    except OSError:
        pass


def read_mode():
    try:
        with open(MODE_FILE) as f:
            m = f.read().strip()
        return m if m in ("auto", "dashboard", "sensing", "desktop") else "auto"
    except OSError:
        return "auto"


def main():
    threading.Thread(target=server, daemon=True).start()
    last_hash, last_sent, last_output_check, desktop_frames, errors = None, 0.0, 0.0, 0, 0
    sensing_frames, last_fetch, status, showing = 0, 0.0, None, None
    col = deck_panel.Collector(deck_token); col.start()
    env = None
    while True:
        t0 = time.time()
        mode = read_mode()
        if remote["client"] is None and mode != "desktop" and time.time() - last_fetch >= SENSING_PERIOD_S:
            last_fetch = time.time(); status = sensing_panel.fetch(SENSING_URL)
        use_dash = remote["client"] is None and mode in ("auto", "dashboard")
        use_sensing = remote["client"] is None and (mode == "sensing" or use_dash)
        now_showing = "remote" if remote["client"] else ("dashboard" if use_dash else "sensing" if use_sensing else "desktop")
        if now_showing != showing: log("gauge shows: %s (mode %s)" % (now_showing, mode)); showing = now_showing; last_hash = None
        if use_sensing:
            b = io.BytesIO()
            (deck_panel.render(status, col) if use_dash else sensing_panel.render(status)).save(
                b, "JPEG", quality=80, subsampling=2, optimize=False, progressive=False)
            jpeg = b.getvalue(); h = hashlib.md5(jpeg).digest()
            if h != last_hash or time.time() - last_sent > KEEPALIVE_S:
                err = gauge.frame(jpeg)
                if err is None: last_hash, last_sent = h, time.time(); sensing_frames += 1
                else:
                    errors += 1
                    if errors % 20 == 1: log("sensing frame not shown: %s" % err)
                    time.sleep(1)
            write_state(mode, showing, desktop_frames, sensing_frames)
            time.sleep(max(0.0, SENSING_PERIOD_S - (time.time() - t0)))
            continue
        if remote["client"] is None:
            env = env or wl_env()
            if not env:
                time.sleep(2); continue
            if time.time() - last_output_check > 15:
                last_output_check = time.time()
                if not ensure_output(env): env = None; time.sleep(5); continue
            jpeg = capture(env)
            if jpeg is None:
                env = None; last_output_check = 0; time.sleep(1); continue
            h = hashlib.md5(jpeg).digest()
            if h != last_hash or time.time() - last_sent > KEEPALIVE_S:
                err = gauge.frame(jpeg)
                if err is None: last_hash, last_sent = h, time.time(); desktop_frames += 1
                else:
                    errors += 1
                    if errors % 20 == 1: log("desktop frame not shown: %s" % err)
                    time.sleep(1)
        write_state(mode, showing, desktop_frames, sensing_frames)
        dt = time.time() - t0
        time.sleep(max(0.0, 1.0 / MAX_FPS - dt) if remote["client"] is None else 0.2)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "mode" and sys.argv[2] in ("auto", "dashboard", "sensing", "desktop"):
        os.makedirs(os.path.dirname(MODE_FILE), exist_ok=True)
        with open(MODE_FILE, "w") as f: f.write(sys.argv[2] + "\n")
        print("gauge mode: %s" % sys.argv[2])
    else:
        main()
