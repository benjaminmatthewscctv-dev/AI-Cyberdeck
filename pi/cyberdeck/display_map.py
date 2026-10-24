#!/usr/bin/env python3
"""display_map.py - the cyberdeck's real map on the BIMO display (V833 dash display, NAV tab / MAP mode).

The display is a native LVGL app with no browser: its map is a picture stream. This service renders the deck's own map page
(God's Eye View in the deck window's MAP page: the globe following the deck, the route as the orange / amber progress bar,
readers / events / detections markers, the turn banner and the speed-limit sign) and sends it as JPEG frames:

  nested compositor   a second labwc with the headless backend (GPU rendering through the usual Mesa / V3D path, no screen),
                      one output HEADLESS-1 sized W x H
  the page            chromium --app=http://127.0.0.1:8130/?kiosk=map&fps=8  (front.html hides the tab bar, the globe renders
                      at <= 8 fps so the second Cesium instance stays cheap)
  capture             grim of that output at FPS (default 2) -> baseline 4:2:0 JPEG, only when the picture changed, <= MAX_KB
  transport           the display's mirror port (TCP 5833), framed "BMR1" (12-byte header: magic, type, flags, u16, u32 len LE),
                      HELLO json {"name":"deck map","role":"map","w":W,"h":H,"touch":false}, then JPEG frames, PING every 5 s;
                      the display answers BYE when it closes the map session (then we back off and try again later).
                      The display is found by its UDP beacon (port 5832, ~/bimo/bimohub.py discover) or display.host in cyberdeck.yaml.

While streaming, ~/bimo/.map_external holds this process's pid: the deck_agent's own OSM tile map (deck_map.py) stands down
when it sees that file. Runs as the user unit deck-display-map.service; log in ~/cyberdeck/logs/display_map.log.
"""
import hashlib, io, json, os, select, signal, socket, struct, subprocess, sys, threading, time

try: import yaml
except ImportError: yaml = None
from PIL import Image

HOME = os.path.expanduser("~")
CFG = {}
try:
    for p in (os.path.join(HOME, "cyberdeck", "cyberdeck.yaml"), os.path.join(HOME, ".config", "cyberdeck", "config.yaml")):
        if yaml and os.path.exists(p): CFG.update((yaml.safe_load(open(p)) or {}).get("display") or {})
except Exception: pass
W, H = int(CFG.get("w") or 960), int(CFG.get("h") or 640)
FPS = float(CFG.get("fps") or 2); QUALITY = int(CFG.get("quality") or 74); MAX_KB = int(CFG.get("max_kb") or 150)
SOI = bytes.fromhex("ffd8ff"); EOI = bytes.fromhex("ffd9")
WF_CAPTURE = bool(CFG.get("wf_capture", True)); WF_QSCALE = int(CFG.get("wf_qscale") or 4)   # wf-recorder mjpeg: qscale 2 (best) .. 31
PAUSE_WHILE_STREAMING = bool(CFG.get("pause_while_streaming", True))   # the nav_background / nav_pause programs also yield while the display shows the map, not only while a route guides
TILE_CACHE_GB = int(CFG.get("tile_cache_gb") or 4)      # the map browser's HTTP disk cache on the SSD: Google's 3D tiles are kept as long as their cache headers allow (no bulk prefetch: their terms forbid it)
SEND_SCALE = float(CFG.get("send_scale") or 1.0)      # < 1: frames go out smaller (grim -s), the display scales them up to its canvas: more fps for the same decode budget
PORT = int(CFG.get("port") or 5833); HOST_CFG = str(CFG.get("host") or "")
PAGE = str(CFG.get("page") or "http://127.0.0.1:8130/?kiosk=map&fps=8")
RUNTIME = os.environ.get("XDG_RUNTIME_DIR") or "/run/user/%d" % os.getuid()
FLAG = os.path.join(HOME, "bimo", ".map_external")
HOST_FILE = os.path.join(HOME, "bimo", ".display_host")     # shared with deck_agent.py / bimohub.py: the display's address, first token
LOG = os.path.join(HOME, "cyberdeck", "logs", "display_map.log")
MAGIC = b"BMR1"; T_JPEG, T_HELLO, T_PING, T_BYE = 1, 2, 3, 8


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG, "a") as f: f.write(line + "\n")
    except OSError: pass


# ---------------------------------------------------------------- the nested compositor + the page
def blank_cursor_theme():
    """~/.icons/blank: an Xcursor theme whose every cursor is one transparent pixel. The nested labwc uses it (its environment
    file), so the pointer of the headless seat, which nothing ever moves, no longer shows at the top-left of the map."""
    import struct
    base = os.path.join(HOME, ".icons", "blank"); cur = os.path.join(base, "cursors")
    try:
        if os.path.exists(os.path.join(cur, "left_ptr")): return
        os.makedirs(cur, exist_ok=True)
        with open(os.path.join(base, "index.theme"), "w") as f: f.write("[Icon Theme]" + chr(10) + "Name=blank" + chr(10) + "Comment=invisible cursor for the headless map renderer" + chr(10))
        img = struct.pack("<IIIIIIIII", 36, 0xfffd0002, 24, 1, 1, 1, 0, 0, 0) + bytes(4)
        data = struct.pack("<4sIII", b"Xcur", 16, 0x10000, 1) + struct.pack("<III", 0xfffd0002, 24, 28) + img
        for n in ("left_ptr default arrow pointer hand1 hand2 text xterm ibeam crosshair grabbing grab move wait watch progress not-allowed "
                  "col-resize row-resize n-resize s-resize e-resize w-resize ne-resize nw-resize se-resize sw-resize ew-resize ns-resize "
                  "nesw-resize nwse-resize top_left_corner top_right_corner bottom_left_corner bottom_right_corner left_side right_side "
                  "top_side bottom_side sb_h_double_arrow sb_v_double_arrow fleur question_arrow context-menu help copy alias no-drop "
                  "dnd-move dnd-copy zoom-in zoom-out cell vertical-text all-scroll pencil X_cursor plus").split():
            with open(os.path.join(cur, n), "wb") as f: f.write(data)
    except OSError as e: log("blank cursor theme: %s" % e)

def socket_outputs(name):
    """the output names a wayland compositor socket exposes (wlr-randr), [] when it does not answer"""
    try:
        out = subprocess.run(["wlr-randr"], env=dict(os.environ, XDG_RUNTIME_DIR=RUNTIME, WAYLAND_DISPLAY=name), capture_output=True, text=True, timeout=4).stdout
        return [l.split()[0] for l in out.splitlines() if l and not l[0].isspace()]
    except Exception: return []

def socket_is_headless(name):
    outs = socket_outputs(name)
    return bool(outs) and all(o.startswith("HEADLESS") for o in outs)

class Renderer:
    def __init__(self):
        self.labwc = None; self.chrome = None; self.display = None; self.env = None
        self.cap_lock = threading.Lock(); self.cap_seq = 0; self.cap_taken = 0; self.cap_data = None; self.cap_t = 0.0; self.cap_run = False; self.cap_thread = None
        self.cap_proc = None; self.cap_restart = False; self.cap_q = []

    def start(self):
        before = {n for n in os.listdir(RUNTIME) if n.startswith("wayland-") and "." not in n}
        env = dict(os.environ); env.pop("WAYLAND_DISPLAY", None); env.pop("DISPLAY", None)
        env.update({"XDG_RUNTIME_DIR": RUNTIME, "WLR_BACKENDS": "headless", "WLR_RENDERER": "gles2", "WLR_HEADLESS_OUTPUTS": "1"})
        # a private config dir with an EMPTY autostart: without it the nested labwc runs the desktop's
        # /etc/xdg/labwc/autostart (squeekboard, pcmanfm, kanshi...) on the hidden output, and the
        # single-instance on-screen keyboard then lives there instead of on the touchscreen
        cfg = os.path.join(HOME, ".config", "deck-display-map", "labwc")
        os.makedirs(cfg, exist_ok=True)
        blank_cursor_theme()
        files = {"autostart": "# intentionally empty: nothing but chromium runs on the headless output" + chr(10),
                 "environment": "XCURSOR_THEME=blank" + chr(10) + "XCURSOR_SIZE=24" + chr(10),   # the headless seat's pointer sat at 0,0 and the grabber copied it into every frame
                 "rc.xml": '<?xml version="1.0"?>' + chr(10) + "<labwc_config><core><decoration>none</decoration></core></labwc_config>" + chr(10)}
        for name, body in files.items():
            try:
                with open(os.path.join(cfg, name), "w") as f: f.write(body)
            except OSError: pass
        self.labwc = subprocess.Popen(["labwc", "-C", cfg], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        # Which socket is ours? Not "the newest": at boot the desktop's labwc and this one come up together and the names
        # (wayland-0 / wayland-1) land in either order; picking by name once put the map page on the 7-inch screen and the deck
        # window on the hidden output. Ours is the compositor whose only output is the headless one.
        for _ in range(60):
            time.sleep(0.25)
            cands = [n for n in os.listdir(RUNTIME) if n.startswith("wayland-") and "." not in n and n not in before]
            for n in sorted(cands, reverse=True):
                if socket_is_headless(n): self.display = n; break
            if self.display: break
        if not self.display: raise RuntimeError("the nested labwc made no wayland socket (none of %s is headless-only)" % sorted(os.listdir(RUNTIME)))
        self.env = dict(env); self.env["WAYLAND_DISPLAY"] = self.display
        subprocess.run(["wlr-randr", "--output", "HEADLESS-1", "--custom-mode", "%dx%d" % (W, H)], env=self.env, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        prof = os.path.join(HOME, ".config", "deck-display-map")
        self.chrome = subprocess.Popen(["chromium", "--ozone-platform=wayland", "--password-store=basic", "--remote-debugging-port=9229", "--app=" + PAGE, "--window-size=%d,%d" % (W, H), "--start-fullscreen",
                                        "--user-data-dir=" + prof, "--disk-cache-dir=" + os.path.join(HOME, ".cache", "godseye-tiles"), "--disk-cache-size=%d" % (TILE_CACHE_GB * 1024 ** 3), "--no-first-run", "--noerrdialogs", "--disable-infobars", "--autoplay-policy=no-user-gesture-required"],
                                       env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        self.cap_run = True; self.cap_thread = threading.Thread(target=self.capture_loop, daemon=True); self.cap_thread.start()
        log("renderer up: %s, %dx%d, %s" % (self.display, W, H, PAGE))

    def alive(self):
        return self.labwc and self.labwc.poll() is None and self.chrome and self.chrome.poll() is None

    def resize(self, w, h):
        """the display asked for another canvas size: re-mode the headless output (the fullscreen page follows)"""
        global W, H
        if (w, h) == (W, H): return
        self.cap_restart = True
        p = self.cap_proc
        if p:
            try: os.killpg(p.pid, signal.SIGTERM)
            except Exception: pass
        W, H = w, h
        subprocess.run(["wlr-randr", "--output", "HEADLESS-1", "--custom-mode", "%dx%d" % (W, H)], env=self.env, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log("renderer output -> %dx%d" % (W, H))

    def grab_jpeg(self):
        """the next encoded frame from the capture thread's short queue (ffmpeg flushes its muxer in bursts, so frames can
        arrive two at a time: both are sent, the display shows them in order); None when the queue is empty"""
        with self.cap_lock:
            if not self.cap_q: return None
            self.cap_taken += 1; return self.cap_q.pop(0)

    def capture_loop(self):
        """wf-recorder encodes the headless output as a baseline 4:2:0 MJPEG stream at FPS (ffmpeg's mjpeg encoder, GPU buffers,
        one long-running process: ~2x the frame rate of grim + PIL; chromium's GPU status: curl 127.0.0.1:9229/json then chrome://gpu through the debug port); the stream is split at JPEG SOI/EOI and the newest frame
        published. grim + PIL remains the fallback when wf-recorder is missing or dies."""
        while self.cap_run:
            if WF_CAPTURE and self.wf_loop(): continue
            self.grim_loop()

    def wf_loop(self):
        args = ["wf-recorder", "-o", "HEADLESS-1", "-c", "mjpeg", "-x", "yuvj420p", "-r", str(int(round(FPS))), "-p", "qscale=%d" % WF_QSCALE,
                "-m", "mjpeg", "-y", "-f", "/dev/stdout"]
        try: proc = subprocess.Popen(args, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e: log("wf-recorder: %s (grim fallback)" % e); return False
        self.cap_proc = proc; buf = bytearray(); t0 = time.time(); n = 0; last = None
        try:
            while self.cap_run and not self.cap_restart:
                chunk = proc.stdout.read(65536)
                if not chunk: break
                buf += chunk
                while True:
                    i = buf.find(SOI)
                    if i < 0: del buf[:-2]; break
                    j = buf.find(EOI, i + 2)
                    if j < 0:
                        if i > 0: del buf[:i]
                        break
                    data = bytes(buf[i:j + 2]); del buf[:j + 2]; n += 1
                    if n % 150 == 0: log("capture: %d frames from wf-recorder in %.0f s (%.1f/s), %d published" % (n, time.time() - t0, n / max(time.time() - t0, 1), self.cap_seq))
                    if len(data) > MAX_KB * 1024: data = jpeg(Image.open(io.BytesIO(data)).convert("RGB"))
                    h = hashlib.md5(data).hexdigest()
                    if h != last or time.time() - self.cap_t > 3.0:
                        with self.cap_lock:
                            self.cap_q.append(data); self.cap_seq += 1; self.cap_t = time.time()
                            if len(self.cap_q) > 4: del self.cap_q[0]          # the network fell behind: drop the oldest
                        last = h
        finally:
            try: os.killpg(proc.pid, signal.SIGTERM)
            except Exception: pass
            self.cap_proc = None
        if self.cap_restart: self.cap_restart = False; return True             # the output was re-moded: start again at the new size
        if time.time() - t0 < 5 and n == 0: log("wf-recorder produced nothing (grim fallback)"); return False
        log("wf-recorder ended after %d frames, restarting" % n); time.sleep(1); return True

    def grim_loop(self):
        """grim (PPM, this grim has no JPEG support) + PIL encode, paced at FPS; a frame that did not change is dropped here"""
        last = None
        while self.cap_run and not self.cap_restart:
            t0 = time.time()
            try:
                im = self.grab()
                if im is not None:
                    sw, sh = (int(W * SEND_SCALE) // 16 * 16, int(H * SEND_SCALE) // 16 * 16) if SEND_SCALE < 0.999 else (W, H)
                    if im.size != (sw, sh): im = im.resize((sw, sh))
                    h = hashlib.md5(im.resize((96, 64)).tobytes()).hexdigest()
                    if h != last or time.time() - self.cap_t > 3.0:
                        data = jpeg(im)
                        with self.cap_lock:
                            self.cap_q.append(data); self.cap_seq += 1; self.cap_t = time.time()
                            if len(self.cap_q) > 4: del self.cap_q[0]
                        last = h
            except Exception as e:
                log("capture: %s" % str(e)[:100]); time.sleep(1)
            dt = time.time() - t0
            if dt < 1.0 / FPS: time.sleep(1.0 / FPS - dt)
        self.cap_restart = False

    def grab(self):
        args = ["grim", "-o", "HEADLESS-1", "-t", "ppm"] + (["-s", "%.3f" % SEND_SCALE] if SEND_SCALE < 0.999 else []) + ["-"]
        r = subprocess.run(args, env=self.env, capture_output=True, timeout=5)
        if r.returncode != 0 or not r.stdout: return None
        return Image.open(io.BytesIO(r.stdout)).convert("RGB")

    def stop(self):
        self.cap_run = False
        for p in (self.chrome, self.labwc):
            if p and p.poll() is None:
                try: os.killpg(p.pid, signal.SIGTERM)
                except Exception: p.terminate()
        self.chrome = self.labwc = None


def jpeg(im):
    """baseline 4:2:0 (the display decodes that in software), under MAX_KB: the quality steps down when a busy frame is too big"""
    q = QUALITY
    while True:
        b = io.BytesIO(); im.save(b, "JPEG", quality=q, subsampling=2, progressive=False, optimize=False)
        if b.tell() <= MAX_KB * 1024 or q <= 35: return b.getvalue()
        q -= 8


# ---------------------------------------------------------------- the display
LAST_HOST = {"ip": ""}


def scan_subnet():
    """the beacon is a broadcast, and a phone hotspot does not pass broadcasts between its clients: look for the display's
    map port (TCP 5833) on every address of this Pi's own network instead (unicast works there); a few seconds, in threads"""
    import ipaddress, threading
    nets = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            parts = line.split()
            if len(parts) > 3 and parts[1] not in ("lo",) and not parts[1].startswith("tailscale") and not parts[1].startswith("docker"):
                net = ipaddress.ip_interface(parts[3]).network
                if net.prefixlen >= 22 and net.is_private: nets.append(net)
    except Exception as e:
        log("subnet: %s" % str(e)[:80]); return ""
    found = []; lock = threading.Lock()
    def probe(ip):
        try:
            s = socket.create_connection((ip, PORT), timeout=0.5); s.close()
            with lock: found.append(ip)
        except OSError: pass
    own = set()
    try:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) > 3 and parts[2] == "inet": own.add(parts[3].split("/")[0])
    except Exception: pass
    hosts = [str(h) for net in nets for h in net.hosts() if str(h) not in own]   # never ourselves: the deck's relay listens on 5833 too
    if LAST_HOST["ip"]: hosts = [LAST_HOST["ip"]] + [h for h in hosts if h != LAST_HOST["ip"]]
    ts = []
    for ip in hosts:
        t = threading.Thread(target=probe, args=(ip,), daemon=True); t.start(); ts.append(t)
        if len(ts) >= 64: [x.join() for x in ts]; ts = []
        if found: break
    [x.join() for x in ts]
    if found: log("found the display's map port by scanning: %s" % found[0]); return found[0]
    return ""


def remember_host(ip):
    try:
        os.makedirs(os.path.dirname(HOST_FILE), exist_ok=True)
        with open(HOST_FILE, "w") as f: f.write(ip + chr(10))
    except OSError: pass


def find_display():
    if HOST_CFG: return HOST_CFG
    try:                                                                # last known address first (written by us or by deck_agent)
        ip = open(HOST_FILE).read().split()[0]
        s = socket.create_connection((ip, PORT), timeout=1.5); s.close(); LAST_HOST["ip"] = ip; return ip
    except (OSError, IndexError): pass
    try:
        sys.path.insert(0, os.path.join(HOME, "bimo"))
        from bimohub import discover
        info = discover(timeout=6.0)
        ip = (info or {}).get("ip") or (info or {}).get("host")
        if ip: LAST_HOST["ip"] = ip; remember_host(ip); return ip
    except Exception as e:
        log("beacon: %s" % str(e)[:80])
    ip = scan_subnet()
    if ip: LAST_HOST["ip"] = ip; remember_host(ip)
    return ip


class Link:
    def __init__(self): self.s = None; self.host = ""; self.want_w = W; self.want_h = H

    def connect(self, host):
        s = socket.create_connection((host, PORT), timeout=6); s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1); s.settimeout(15)   # a 150 KB frame over slow hotspot WiFi can take seconds
        self.s = s; self.host = host
        self.want_w, self.want_h = W, H
        self.send(T_HELLO, json.dumps({"name": "deck map", "role": "map", "w": W, "h": H, "touch": False}).encode())
        with open(FLAG, "w") as f: f.write(str(os.getpid()))
        log("streaming the map to %s:%d" % (host, PORT))

    def send(self, t, payload=b""):
        if not self.s: return False
        try: self.s.sendall(MAGIC + struct.pack("<BBHI", t, 0, 0, len(payload)) + payload); return True
        except OSError as e: log("send failed: %s" % e); self.close(); return False

    def poll_bye(self):
        """the display's side: BYE = it closed the map session (we stop and retry later); anything else is ignored"""
        if not self.s: return False
        try:
            if not select.select([self.s], [], [], 0)[0]: return False      # nothing waiting: never block the sender here
            h = self.s.recv(12)
        except socket.timeout: return False
        except OSError: self.close(); return False
        if not h: self.close(); return False
        if len(h) != 12 or h[:4] != MAGIC: return False
        t, n = h[4], struct.unpack("<I", h[8:12])[0]
        p = b""
        try:
            self.s.settimeout(3)
            while len(p) < n: c = self.s.recv(n - len(p)); p += c; 
            self.s.settimeout(15)
        except OSError: self.close(); return False
        if t == T_BYE: log("the display closed the map session (BYE)"); self.close(); return True
        if t == 6:                                                      # ACK {"t":"ack","w":..,"h":..}: the display's canvas size - follow it
            try:
                j = json.loads(p.decode(errors="replace") or "{}"); w, hh = int(j.get("w") or 0), int(j.get("h") or 0)
                if w >= 320 and hh >= 240 and (w, hh) != (self.want_w, self.want_h): self.want_w, self.want_h = w, hh; log("the display wants %dx%d" % (w, hh))
            except (ValueError, TypeError): pass
        return False

    def close(self):
        if self.s:
            try: self.s.close()
            except OSError: pass
        self.s = None
        try: os.remove(FLAG)
        except OSError: pass


NAV_FOCUS = bool(CFG.get("nav_focus", True))
DECK = "http://127.0.0.1:8130"
_deck = {"t": 0.0, "moving": False, "nav": False, "window": ""}
def deck_state():
    """is the car moving / a route guiding, and which tab the deck's own window shows: a snapshot kept fresh by deck_poll_thread
    (the deck app's HTTP answers can take seconds under load, so nothing in the frame loop ever waits for them)"""
    return _deck

def deck_poll():
    _deck["t"] = time.time()
    try:
        import urllib.request, json as _j
        g = _j.loads(urllib.request.urlopen(DECK + "/gps", timeout=3).read().decode() or "{}")
        n = _j.loads(urllib.request.urlopen(DECK + "/nav", timeout=3).read().decode() or "{}")
        st = _j.loads(urllib.request.urlopen(DECK + "/state", timeout=3).read().decode() or "{}")
        _deck["moving"] = float(((g.get("position") or {}).get("mph")) or 0) > 3
        _deck["nav"] = bool(n.get("active"))
        _deck["window"] = str(((st.get("ui") or {}).get("current")) or "")
    except Exception:
        pass

def deck_poll_thread(link):
    while True:
        try:
            deck_poll(); nav_focus(link)
        except Exception as e: log("deck poll: %s" % str(e)[:80])
        time.sleep(10)

NAV_BACKGROUND = list(CFG.get("nav_background") or ["csi_dataset.py", "scrapwired", "editor.py", "pi_camera.py", "roadwatch"])
NAV_PAUSE = list(CFG.get("nav_pause") or ["csi_dataset.py"])      # these are STOPPED (SIGSTOP) while a route guides and continued after
def phone_screen_running():
    """phone_screen.py (the phone's second screen) is streaming to the display: its status file says running, fresh"""
    try:
        st = json.load(open(os.path.join(HOME, ".cache", "phone_screen.status.json")))
        return st.get("state") == "running" and time.time() - float(st.get("t") or 0) < 45
    except (OSError, ValueError): return False

def nav_background(on):
    """while a route guides, the Pi's background jobs (dataset builds, the studio, the camera recorder) get the lowest CPU and
    I/O priority so the map renderer and the deck app are never starved; they come back to normal when the route ends"""
    if not NAV_BACKGROUND: return
    try:
        import re as _re
        out = subprocess.run(["ps", "-eo", "pid,ni,stat,args"], capture_output=True, text=True, timeout=5).stdout
        changed = 0
        for line in out.splitlines()[1:]:
            parts = line.split(None, 3)
            if len(parts) < 4: continue
            pid, ni, stat, args = parts
            if "display_map" in args or args.startswith("ps "): continue
            if any(k in args for k in NAV_PAUSE):
                stopped = stat.startswith("T")
                if on == stopped: continue                       # already in the wanted state (re-applied periodically)
                try: os.kill(int(pid), signal.SIGSTOP if on else signal.SIGCONT); changed += 1
                except Exception: pass
                continue
            if not any(k in args for k in NAV_BACKGROUND): continue
            want = 19 if on else 0
            if int(ni) == want: continue
            subprocess.run(["renice", "-n", str(want), "-p", pid], capture_output=True, timeout=5)
            subprocess.run(["ionice", "-c", "3" if on else "2", "-p", pid], capture_output=True, timeout=5)
            changed += 1
        if changed: log("nav %s: %d background process(es) %s" % ("focus" if on else "over", changed, "paused / to idle priority" if on else "continued / back to normal"))
    except Exception as e: log("nav background: %s" % str(e)[:80])

def nav_focus(link):
    """while the display shows the map and a route is guiding, the deck's own window leaves its MAP tab: two Cesium globes
    on the Pi starve the one the display needs (cyberdeck.yaml display.nav_focus)"""
    if not link.s:
        if nav_focus.bg: nav_focus.bg = False; nav_background(False)
        return
    d = deck_state()
    if not NAV_FOCUS and not PAUSE_WHILE_STREAMING: return
    quiet = bool(d["nav"]) or (PAUSE_WHILE_STREAMING and link.s is not None)   # a route guiding, or simply the display showing the map
    if quiet != nav_focus.bg: nav_focus.bg = quiet; nav_focus.reapply = time.time(); nav_background(quiet)
    elif quiet and time.time() - nav_focus.reapply > 60: nav_focus.reapply = time.time(); nav_background(True)   # catches programs started since
    if d["nav"] and d["window"] in ("map", "", None) and time.time() - nav_focus.t > 120:   # the window may not report its tab: ask anyway, every 2 min
        nav_focus.t = time.time()
        try:
            import urllib.request, json as _j
            req = urllib.request.Request(DECK + "/ui/tab", data=_j.dumps({"tab": "stats"}).encode(), headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=3).read(); log("nav focus: the deck window leaves MAP (the display has the map) - one globe on the Pi")
        except Exception as e: log("nav focus: %s" % str(e)[:80])
nav_focus.t = 0.0; nav_focus.bg = None; nav_focus.reapply = 0.0

def main():
    log("display_map starting (%dx%d, %.1f fps, q%d, <= %d KB)" % (W, H, FPS, QUALITY, MAX_KB))
    r = Renderer(); link = Link(); last_hash = None; last_sent = 0.0; next_ping = 0.0; backoff = 0.0; frames = 0
    last_change = time.time(); stats = {"n": 0, "t": 0.0, "max": 0.0, "kb": 0.0, "t0": time.time()}; prof = {"iters": 0, "empty": 0, "poll": 0.0, "grab": 0.0, "t0": time.time()}
    def bye(*a): nav_background(False); link.close(); r.stop(); sys.exit(0)
    threading.Thread(target=deck_poll_thread, args=(link,), daemon=True).start()
    signal.signal(signal.SIGTERM, bye); signal.signal(signal.SIGINT, bye)
    while True:
        try:
            if not r.alive():
                r.stop(); r.start(); time.sleep(8); last_hash = None
            if not link.s:
                if time.time() < backoff: time.sleep(1); continue
                host = find_display()
                if not host: log("no display found (beacon / display.host)"); backoff = time.time() + 20; continue
                try: link.connect(host)
                except OSError as e: log("connect %s: %s" % (host, e)); backoff = time.time() + 15; continue
            t_it = time.time()
            if link.poll_bye(): backoff = time.time() + 30; continue
            prof["poll"] += time.time() - t_it
            if (link.want_w, link.want_h) != (W, H): r.resize(link.want_w, link.want_h); last_hash = None; time.sleep(1.5)
            now = time.time()
            if True:
                if phone_screen_running():                  # the phone's second screen has the display: send nothing, keep the link
                    r.grab_jpeg(); time.sleep(0.2); continue
                t_g = time.time(); data = r.grab_jpeg(); prof["grab"] += time.time() - t_g; prof["iters"] += 1
                if data is None: prof["empty"] += 1
                if data is not None:
                    h = hashlib.md5(data).hexdigest()
                    if h != last_hash: last_change = now
                    elif now - last_change > 45 and (deck_state()["moving"] or deck_state()["nav"]):
                        # the page's WebGL has died (frozen picture while the car moves / a route guides): a fresh chromium
                        log("page frozen for %d s while %s: restarting chromium" % (now - last_change, "moving" if deck_state()["moving"] else "guiding"))
                        r.stop(); r.start(); time.sleep(8); last_hash = None; last_change = time.time(); continue
                    if h != last_hash or now - last_sent > 3.0:
                        ts = time.time()
                        if link.send(T_JPEG, data): frames += 1; last_sent = now; last_hash = h
                        st = time.time() - ts; stats["n"] += 1; stats["t"] += st; stats["max"] = max(stats["max"], st); stats["kb"] += len(data) / 1024
                        if time.time() - stats["t0"] > 30:
                            log("loop: %d iterations, %d empty, poll %.0f ms, grab %.0f ms, total loop time %.1f s of 30" % (prof["iters"], prof["empty"], 1000 * prof["poll"], 1000 * prof["grab"], time.time() - prof["t0"])); prof.update(iters=0, empty=0, poll=0.0, grab=0.0, t0=time.time())
                            log("send: %d frames in 30 s, avg %.0f ms, max %.0f ms, %.0f KB/frame" % (stats["n"], 1000 * stats["t"] / max(stats["n"], 1), 1000 * stats["max"], stats["kb"] / max(stats["n"], 1)))
                            stats.update(n=0, t=0.0, max=0.0, kb=0.0, t0=time.time())
                else:
                    time.sleep(0.02)                 # nothing new from the capture thread yet (it publishes at FPS)
            if now > next_ping: link.send(T_PING); next_ping = now + 5
            time.sleep(0.01)
        except Exception as e:
            log("loop: %s" % str(e)[:160]); time.sleep(3)


if __name__ == "__main__":
    main()
