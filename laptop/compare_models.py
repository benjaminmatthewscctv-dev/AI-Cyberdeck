"""compare_models - runs two detector models over the same frames and prints people counts, scores and time side by side.

  deckd-ml\\venv\\Scripts\\python.exe compare_models.py <image dir> [yolo11n yolo11s]
"""
import glob, os, sys, time
sys.argv += [] if len(sys.argv) > 2 else ["yolo11n", "yolo11s"]
os.environ.setdefault("DETECTOR_NO_SERVER", "1")
import numpy as np, onnxruntime as ort
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
CONF, IOU, SIZE = 0.35, 0.5, 640


def load(name):
    return ort.InferenceSession(os.path.join(HERE, "models", name + ".onnx"), providers=["DmlExecutionProvider", "CPUExecutionProvider"])


def detect(sess, path):
    im = Image.open(path).convert("RGB"); w, h = im.size
    s = SIZE / max(w, h); nw, nh = int(round(w * s)), int(round(h * s))
    canvas = Image.new("RGB", (SIZE, SIZE), (114, 114, 114)); canvas.paste(im.resize((nw, nh), Image.BILINEAR), ((SIZE - nw) // 2, (SIZE - nh) // 2))
    x = np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255.0
    out = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]
    sc = out[4]; keep = sc >= CONF
    if not keep.any(): return []
    cx, cy, bw, bh, sc = out[0][keep], out[1][keep], out[2][keep], out[3][keep], sc[keep]
    x1, y1, x2, y2 = cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2
    order = sc.argsort()[::-1]; picked = []
    while order.size:
        i = order[0]; picked.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]]); yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]]); yy2 = np.minimum(y2[i], y2[order[1:]])
        inter = np.clip(xx2 - xx1, 0, None) * np.clip(yy2 - yy1, 0, None)
        union = (x2[i] - x1[i]) * (y2[i] - y1[i]) + (x2[order[1:]] - x1[order[1:]]) * (y2[order[1:]] - y1[order[1:]]) - inter
        order = order[1:][inter / np.maximum(union, 1e-6) < IOU]
    return [round(float(sc[i]), 2) for i in picked]


files = sorted(glob.glob(os.path.join(sys.argv[1], "*.jpg")))
models = sys.argv[2:4]
sess = {m: load(m) for m in models}
for m in models: detect(sess[m], files[0])                         # warm up
times = {m: [] for m in models}
print("%-34s %s" % ("frame (labelled count in name)", "   ".join("%-18s" % m for m in models)))
for f in files:
    row = []
    for m in models:
        t = time.time(); r = detect(sess[m], f); times[m].append(time.time() - t)
        row.append("%-18s" % ("%d %s" % (len(r), r)))
    print("%-34s %s" % (os.path.basename(f), "   ".join(row)))
for m in models: print("%s: %.1f ms per frame on %s" % (m, 1000 * np.mean(times[m]), sess[m].get_providers()[0]))
