"""person_detector - counts people in a camera frame on the home PC's GPU, for deckhub's vision-labeler.

YOLO11s (Ultralytics, COCO "person"; YOLO11n until 2026-09-24), exported to ONNX by export_model.py and run with onnxruntime-directml on the Radeon (DirectML), CPU if the
GPU is not available. One HTTP endpoint, on the Tailscale address and localhost only, deck token required:

  POST /detect   body = one JPEG           -> {"people": 1, "boxes": [[x1, y1, x2, y2, score], ...], "ms": 7.9, "w": 360, "h": 640}
  GET  /health                             -> model, execution provider, frames served

Started at logon by the scheduled task "deckd-detector" (install_laptop.ps1); log in deckd-ml\\detector.log.
"""
import http.server, io, json, os, socketserver, sys, threading, time
import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
# yolo11s over yolo11n (checked 2026-09-24 on the deck's frames): higher scores on real people and a person on the ultrawide that
# 11n missed, ~12 ms vs ~10 ms per frame on the RX 9070 XT. CONF 0.45: its one false second "person" scored 0.37, real ones 0.55+.
MODEL = os.path.join(HERE, "models", os.environ.get("DETECTOR_MODEL", "yolo11s") + ".onnx")
TOKEN = open(os.path.join(HERE, "token")).read().strip()
PORT = int(os.environ.get("DETECTOR_PORT", "8120"))
CONF, IOU, SIZE = float(os.environ.get("DETECTOR_CONF", "0.45")), 0.5, 640
LOG = open(os.path.join(HERE, "detector.log"), "a", buffering=1)
served = 0


def log(msg): LOG.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


if not os.path.exists(MODEL): raise SystemExit("%s missing - run export_model.py first" % MODEL)
import onnxruntime as ort
sess = ort.InferenceSession(MODEL, providers=["DmlExecutionProvider", "CPUExecutionProvider"])
INPUT = sess.get_inputs()[0].name
log("detector up: %s on %s, port %d" % (os.path.basename(MODEL), sess.get_providers()[0], PORT))


def detect(jpeg):
    im = Image.open(io.BytesIO(jpeg)).convert("RGB"); w, h = im.size
    s = SIZE / max(w, h); nw, nh = int(round(w * s)), int(round(h * s))
    canvas = Image.new("RGB", (SIZE, SIZE), (114, 114, 114)); dx, dy = (SIZE - nw) // 2, (SIZE - nh) // 2
    canvas.paste(im.resize((nw, nh), Image.BILINEAR), (dx, dy))
    x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
    out = sess.run(None, {INPUT: x})[0][0]                        # (84, 8400): cx, cy, w, h, 80 class scores
    scores = out[4]                                               # class 0 = person
    keep = scores >= CONF
    if not keep.any(): return [], (w, h)
    cx, cy, bw, bh, sc = out[0][keep], out[1][keep], out[2][keep], out[3][keep], scores[keep]
    x1, y1, x2, y2 = cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2
    order = sc.argsort()[::-1]; picked = []
    while order.size:                                             # non-maximum suppression
        i = order[0]; picked.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]]); yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]]); yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        union = (x2[i] - x1[i]) * (y2[i] - y1[i]) + (x2[order[1:]] - x1[order[1:]]) * (y2[order[1:]] - y1[order[1:]]) - inter
        order = order[1:][inter / np.maximum(union, 1e-6) < IOU]
    return [[round(float((x1[i] - dx) / s), 1), round(float((y1[i] - dy) / s), 1), round(float((x2[i] - dx) / s), 1),
             round(float((y2[i] - dy) / s), 1), round(float(sc[i]), 3)] for i in picked], (w, h)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)

    def _ok(self):
        if self.headers.get("X-Deck-Token", "") != TOKEN: self._send(401, {"error": "deck token missing or wrong"}); return False
        return True

    def do_GET(self):
        if self.path.startswith("/health") and self._ok():
            self._send(200, {"model": os.path.basename(MODEL), "conf": CONF, "provider": sess.get_providers()[0], "served": served})
        elif self.path.startswith("/health"): pass
        else: self._send(404, {"error": "not found"})

    def do_POST(self):
        global served
        if self.path != "/detect": return self._send(404, {"error": "not found"})
        if not self._ok(): return
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n < 8_000_000: return self._send(413, {"error": "one JPEG under 8 MB"})
        t0 = time.time()
        try: r = detect(self.rfile.read(n))
        except Exception as e: return self._send(400, {"error": str(e)[:200]})
        boxes, (w, h) = r
        served += 1
        self._send(200, {"people": len(boxes), "boxes": boxes, "ms": round((time.time() - t0) * 1000, 1), "w": w, "h": h})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True; allow_reuse_address = True


def tailscale_ip():
    import subprocess
    try: return subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=10).stdout.split()[0]
    except Exception: return None


if __name__ == "__main__":
    addrs = ["127.0.0.1"]
    for _ in range(30):                                            # Tailscale may still be coming up at logon
        ip = tailscale_ip()
        if ip: addrs.append(ip); break
        time.sleep(5)
    for a in addrs[1:]: threading.Thread(target=Server((a, PORT), Handler).serve_forever, daemon=True).start()
    log("listening on %s" % ", ".join(addrs))
    Server((addrs[0], PORT), Handler).serve_forever()
