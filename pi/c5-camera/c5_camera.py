#!/usr/bin/env python3
"""c5-camera - brings the mobile node's camera (the SkyViper drone camera on the ESP32-C5) into the deck.

The camera board serves H.264 over RTSP (rtsp://<camera>/media/stream2). It lives on "deck-cam", the small network the C5 hosts
(192.168.77.0/24, camera = .2), and the C5 routes between that and its own WiFi. So this service:

  1. finds the C5 (deck-c5.local) and keeps a route to 192.168.77.0/24 through it (it moves when the C5 gets a new address),
  2. finds the camera on deck-cam (RTSP port open, .2 first) and pulls the video (1280x720 H.264, ~20 fps, ~1.6 Mbit/s) with
     ffmpeg over UDP: over TCP (interleaved) the camera dropped the session after ~3 frames through the C5; UDP ran steadily
     (the C5 routes without NAT, so the RTP packets reach deckhub as they are),
  3. records it unchanged to the SSD in 5-minute pieces (~/camera/rec/YYYYmmdd-HHMMSS.ts; MPEG-TS, so a piece cut off by a dropped
     link still plays) and deletes the oldest pieces above CAMERA_MAX_GB,
  4. keeps a live snapshot in RAM (/dev/shm/c5-camera/latest.jpg, 640x360, a few per second) for the dashboards and the AI side,
  5. serves  /  (live view + status)   /stream.mjpg   /latest.jpg   /status.json   on port 8001 (Tailscale address + localhost).

  journalctl -u c5-camera -f
  CAMERA_MAX_GB=20  CAMERA_FPS=4  CAMERA_ROTATE=0  CAMERA_PORT=8001  CAMERA_BIND="100.100.233.56 127.0.0.1"   (environment, see the unit)
"""
import glob, http.server, json, os, shutil, socket, socketserver, subprocess, threading, time

C5_NAME = os.environ.get("CAMERA_C5", "deck-c5.local")
CAM_NET = "192.168.77.0/24"
CAM_HOSTS = ["192.168.77.%d" % i for i in range(2, 8)]
RTSP_PATH = "/media/stream2"
REC_DIR = os.path.expanduser(os.environ.get("CAMERA_REC", "~/camera/rec"))
LIVE_DIR = "/dev/shm/c5-camera"
LIVE_JPG = LIVE_DIR + "/latest.jpg"
MAX_BYTES = float(os.environ.get("CAMERA_MAX_GB", "20")) * 1e9
FPS = os.environ.get("CAMERA_FPS", "4")
ROTATE = os.environ.get("CAMERA_ROTATE", "0")            # live view only (recordings stay as the camera sends them): 0/90/180/270
ROTATE_VF = {"90": ",transpose=clock", "180": ",hflip,vflip", "270": ",transpose=cclock"}
PORT = int(os.environ.get("CAMERA_PORT", "8001"))
BIND = os.environ.get("CAMERA_BIND", "100.100.233.56 127.0.0.1").split()

state = {"c5": None, "route": False, "camera": None, "streaming": False, "since": None, "note": "starting",
         "recordings_gb": 0.0, "last_frame": None}


def log(msg):
    print(msg, flush=True); state["note"] = msg


def resolve(name):
    try: return socket.getaddrinfo(name, None, socket.AF_INET)[0][4][0]
    except OSError: return None


def ensure_route(c5):
    r = subprocess.run(["ip", "-4", "route", "replace", CAM_NET, "via", c5], capture_output=True, text=True)
    if r.returncode != 0: log("route to deck-cam via %s failed: %s" % (c5, r.stderr.strip())); return False
    return True


def port_open(host, port, timeout=1.0):
    try:
        with socket.create_connection((host, port), timeout=timeout): return True
    except OSError: return False


def find_camera():
    for h in ([state["camera"]] if state["camera"] else []) + CAM_HOSTS:
        if h and port_open(h, 554): return h
    return None


def prune():
    files = sorted(glob.glob(os.path.join(REC_DIR, "*.ts")))
    total = sum(os.path.getsize(f) for f in files)
    while files and total > MAX_BYTES:
        f = files.pop(0); total -= os.path.getsize(f); os.remove(f)
    state["recordings_gb"] = round(total / 1e9, 2)


def stream(cam):
    url = "rtsp://%s%s" % (cam, RTSP_PATH)
    live_vf = "fps=%s,scale=640:-2%s,format=yuvj420p" % (FPS, ROTATE_VF.get(ROTATE, ""))
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostdin",                      # -y: latest.jpg survives restarts
           "-rtsp_transport", "udp", "-buffer_size", "2097152", "-timeout", "5000000", "-i", url,
           "-map", "0:v", "-c", "copy", "-f", "segment", "-segment_time", "300", "-segment_format", "mpegts",
           "-reset_timestamps", "1", "-strftime", "1", os.path.join(REC_DIR, "%Y%m%d-%H%M%S.ts"),
           # full-range yuvj420p and one thread: the mjpeg encoder refuses to start otherwise (ffmpeg 7.1, "frame thread encoder")
           "-map", "0:v", "-vf", live_vf, "-threads", "1", "-q:v", "6",
           "-f", "image2", "-update", "1", "-atomic_writing", "1", LIVE_JPG]
    log("pulling %s" % url)
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    state["streaming"] = True; state["since"] = time.time()
    last_err, glitches, told = "", 0, time.time()
    for line in p.stderr:
        line = line.strip()
        if line.startswith("[h264") or "concealing" in line or "corrupt" in line.lower():
            glitches += 1                                  # a lost UDP packet: a smeared block for a frame, not worth a log line each
        else:
            last_err = line; print("ffmpeg: " + line, flush=True)
        state["glitches"] = glitches
        if glitches and time.time() - told > 600:
            print("%d decode glitches so far (lost UDP packets)" % glitches, flush=True); told = time.time()
    p.wait()
    state["streaming"] = False
    log("video stopped after %d s (ffmpeg exit %d%s)" % (time.time() - state["since"], p.returncode, ": " + last_err if last_err else ""))


def worker():
    os.makedirs(REC_DIR, exist_ok=True); os.makedirs(LIVE_DIR, exist_ok=True)
    said = None
    while True:
        c5 = resolve(C5_NAME)
        if c5 and (c5 != state["c5"] or not state["route"]):
            state["route"] = ensure_route(c5)
            if state["route"]: log("deck-cam (%s) routed via the C5 at %s" % (CAM_NET, c5))
        state["c5"] = c5
        cam = find_camera() if c5 else None
        state["camera"] = cam
        if cam:
            said = None; stream(cam); prune(); time.sleep(3)
        else:
            why = "C5 not found (%s)" % C5_NAME if not c5 else "no camera on deck-cam yet (is WIFI.TXT on its microSD?)"
            if why != said: log(why); said = why
            time.sleep(10)


def pruner():
    while True:
        try: prune()
        except OSError as e: print("prune: %s" % e, flush=True)
        time.sleep(60)


PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1"><title>C5 camera</title>
<style>body{margin:0;background:#0a0e14;color:#e8eef4;font:15px system-ui,sans-serif}main{max-width:960px;margin:auto;padding:16px}
img{width:100%%;background:#151c26;border-radius:10px;aspect-ratio:16/9;object-fit:contain}pre{color:#7a8a9a;white-space:pre-wrap}</style>
<main><h2>Mobile node camera</h2><img src="stream.mjpg" alt="no video yet"><pre id=s></pre></main>
<script>async function t(){try{document.getElementById('s').textContent=JSON.stringify(await (await fetch('status.json')).json(),null,1)}catch(e){}}
t();setInterval(t,3000)</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, ctype, body):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.encode())
        elif path == "/status.json":
            try: state["last_frame"] = round(time.time() - os.path.getmtime(LIVE_JPG), 1)
            except OSError: state["last_frame"] = None
            self._send(200, "application/json", json.dumps(state).encode())
        elif path == "/latest.jpg":
            try: self._send(200, "image/jpeg", open(LIVE_JPG, "rb").read())
            except OSError: self._send(404, "text/plain", b"no frame yet")
        elif path == "/stream.mjpg":
            self.send_response(200); self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store"); self.end_headers()
            last = 0
            try:
                while True:
                    try: m = os.path.getmtime(LIVE_JPG)
                    except OSError: m = 0
                    if m and m != last:
                        last = m; jpg = open(LIVE_JPG, "rb").read()
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg) + jpg + b"\r\n")
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
        else:
            self._send(404, "text/plain", b"not found")


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True; allow_reuse_address = True


def serve(addr):
    while True:
        try:
            Server((addr, PORT), Handler).serve_forever()
        except OSError as e:                              # the Tailscale address may not be up yet at boot
            print("web on %s:%d not available yet (%s)" % (addr, PORT, e), flush=True); time.sleep(15)


def main():
    if not shutil.which("ffmpeg"): raise SystemExit("c5-camera needs ffmpeg")
    log("c5-camera: the mobile node's camera -> %s (max %.0f GB), live on :%d" % (REC_DIR, MAX_BYTES / 1e9, PORT))
    for a in BIND: threading.Thread(target=serve, args=(a,), daemon=True).start()
    threading.Thread(target=pruner, daemon=True).start()
    worker()


if __name__ == "__main__":
    main()
