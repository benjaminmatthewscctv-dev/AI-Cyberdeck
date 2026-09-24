"""camera_vitals - breathing and heart rate from the SkyViper's video, cross-checked against the watch, as extra ground truth.

  deckd-ml\\venv\\Scripts\\python.exe camera_vitals.py [--hours 6]      new recordings of the last N hours (default 6)

For each 5-minute recording on deckhub (~/camera/rec, 1280x720 H.264 ~20 fps) in which the camera labels saw someone:
  1. YOLO11s (the detector's model, on the Radeon) finds the person once a second; 30-s windows in which the box stays put
     (centre moves < 4 % of the frame, height within 12 %) are "still" windows - only those are measured.
  2. breathing: vertical optical flow (Farneback) over the torso band of the box, every frame -> band-pass 0.1-0.7 Hz -> the
     strongest frequency x 60 = breaths/min. Chest motion is large and slow, so this works across the room when someone is still.
  3. heart rate (rPPG, POS method): mean skin colour of the head region every frame -> band-pass 0.7-3 Hz -> strongest
     frequency x 60 = beats/min. Needs a lit face of a fair size; at the SkyViper's distance faces are ~20-40 px, so expect low
     confidence - the watch comparison below says how good it really is.
  confidence = share of the band's power within +-0.05 Hz of the peak (0..1; noise spreads it out, a real rhythm concentrates it).
  4. each estimate is compared with the watch's heart rate within +-60 s (health-ingest), and stored back into health-ingest as
     camera_resp_rate / camera_heart_rate (dev skyviper) with confidence, face size and the watch value, so csi_dataset lines them
     up with the CSI like any other label. A summary of camera-vs-watch agreement is printed and saved to reports\\.
Recordings still being written, or with nobody seen, are skipped; processed ones are remembered in camera_vitals_state.json.
"""
import argparse, json, os, sys, tempfile, time, urllib.parse, urllib.request
os.environ.setdefault("OPENCV_FFMPEG_LOGLEVEL", "-8")        # the recordings' lost-packet glitches would flood the output
import numpy as np, cv2, onnxruntime as ort
from scipy.signal import butter, filtfilt, welch

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("DECKHUB", "http://100.100.233.56:8002").rstrip("/")
TOKEN = open(os.path.join(HERE, "token")).read().strip()
STATE = os.path.join(HERE, "camera_vitals_state.json")
MODEL = os.path.join(HERE, "models", "yolo11s.onnx")
WIN_S, STEP_S, CONF = 30.0, 15.0, 0.45
RESP_BAND, HEART_BAND = (0.1, 0.7), (0.7, 3.0)


def api(path, **q):
    url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"X-Deck-Token": TOKEN}), timeout=60) as r: return json.load(r)


def post(items):
    body = json.dumps({"phone": "camera-vitals", "items": items}).encode()
    req = urllib.request.Request(BASE + "/api/health/ingest", data=body, headers={"Content-Type": "application/json", "X-Deck-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=60) as r: return json.load(r)


def download(path, dest):
    req = urllib.request.Request(BASE + "/api/dataset/file?" + urllib.parse.urlencode({"path": path}), headers={"X-Deck-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as out:
        while True:
            b = r.read(1 << 20)
            if not b: break
            out.write(b)


# ---------------------------------------------------------------- person detection (same preprocessing as person_detector.py)
sess = ort.InferenceSession(MODEL, providers=["DmlExecutionProvider", "CPUExecutionProvider"]); INP = sess.get_inputs()[0].name


def person_box(bgr):
    h, w = bgr.shape[:2]; s = 640 / max(w, h); nw, nh = int(round(w * s)), int(round(h * s))
    canvas = np.full((640, 640, 3), 114, np.uint8); dx, dy = (640 - nw) // 2, (640 - nh) // 2
    canvas[dy:dy + nh, dx:dx + nw] = cv2.resize(bgr, (nw, nh))[:, :, ::-1]
    out = sess.run(None, {INP: canvas.transpose(2, 0, 1)[None].astype(np.float32) / 255.0})[0][0]
    sc = out[4]; i = int(sc.argmax())
    if sc[i] < CONF: return None
    cx, cy, bw, bh = out[0][i], out[1][i], out[2][i], out[3][i]          # the most confident person (the deck's user)
    return np.array([(cx - bw / 2 - dx) / s, (cy - bh / 2 - dy) / s, (cx + bw / 2 - dx) / s, (cy + bh / 2 - dy) / s, sc[i]])


# ---------------------------------------------------------------- signals
def band_rate(sig, fs, band):
    """(rate per minute, confidence 0..1) of the strongest rhythm in band"""
    if len(sig) < fs * 10 or np.std(sig) == 0: return None, 0.0
    b, a = butter(2, [band[0] / (fs / 2), min(band[1] / (fs / 2), 0.99)], btype="band")
    x = filtfilt(b, a, (sig - sig.mean()) / (sig.std() + 1e-9))
    f, p = welch(x, fs=fs, nperseg=min(len(x), int(fs * 20)), nfft=max(2048, len(x)))
    m = (f >= band[0]) & (f <= band[1])
    if not m.any() or p[m].sum() == 0: return None, 0.0
    fb, pb = f[m], p[m]; k = int(pb.argmax())
    conf = float(pb[np.abs(fb - fb[k]) <= 0.05].sum() / pb.sum())
    return float(fb[k] * 60), conf


def pos_signal(rgb, fs):
    """POS rPPG (Wang et al. 2017) from per-frame mean RGB (N x 3)"""
    n = len(rgb); l = int(1.6 * fs); h = np.zeros(n)
    for t in range(0, n - l + 1):
        c = rgb[t:t + l].T; cn = c / (c.mean(axis=1, keepdims=True) + 1e-9)
        s = np.array([[0, 1, -1], [-2, 1, 1]]) @ cn
        hh = s[0] + (s[0].std() / (s[1].std() + 1e-9)) * s[1]
        h[t:t + l] += hh - hh.mean()
    return h


def analyse(path):
    """-> list of window results: t_offset (s from the start), fs, resp, heart, face px, frames"""
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS); fps = fps if 5 < fps < 61 else 19.5
    boxes, flow, rgb, face_px, prev = {}, [], [], [], None
    i = 0; box = None
    while True:
        ok, fr = cap.read()
        if not ok: break
        if i % int(round(fps)) == 0:                                   # detection once a second
            box = person_box(fr); boxes[i // int(round(fps))] = box
        if box is None:
            flow.append(np.nan); rgb.append((np.nan,) * 3); face_px.append(0); prev = None
        else:
            x0, y0, x1, y1 = [int(v) for v in box[:4]]; bh = y1 - y0; bw = x1 - x0
            x0, y0 = max(0, x0), max(0, y0)
            torso = fr[y0 + int(bh * 0.18):y0 + int(bh * 0.55), x0:x1]
            g = cv2.resize(cv2.cvtColor(torso, cv2.COLOR_BGR2GRAY), (64, 64)) if torso.size else None
            if g is not None and prev is not None:
                fl = cv2.calcOpticalFlowFarneback(prev, g, None, 0.5, 2, 9, 2, 5, 1.1, 0)
                flow.append(float(fl[:, :, 1].mean()))
            else: flow.append(0.0)
            prev = g
            head = fr[y0:y0 + int(bh * 0.14), x0 + int(bw * 0.3):x1 - int(bw * 0.3)]
            rgb.append(tuple(head.reshape(-1, 3).mean(0)[::-1]) if head.size else (np.nan,) * 3)
            face_px.append(head.shape[1] if head.size else 0)
        i += 1
    cap.release()
    n = i; flow = np.array(flow); rgb = np.array(rgb, dtype=float); face_px = np.array(face_px)
    out = []
    for t0 in np.arange(0, max(0, n / fps - WIN_S) + 1e-6, STEP_S):
        secs = range(int(t0), int(t0 + WIN_S))
        bs = [boxes.get(s) for s in secs]
        if any(b is None for b in bs): continue
        c = np.array([((b[0] + b[2]) / 2, (b[1] + b[3]) / 2, b[3] - b[1]) for b in bs])
        if np.ptp(c[:, 0]) > 0.04 * 1280 or np.ptp(c[:, 1]) > 0.04 * 720 or np.ptp(c[:, 2]) > 0.12 * c[:, 2].mean(): continue
        a, b = int(t0 * fps), int((t0 + WIN_S) * fps)
        fw, cw = flow[a:b], rgb[a:b]
        if np.isnan(fw).any() or np.isnan(cw).any(): continue
        resp = band_rate(np.cumsum(fw), fps, RESP_BAND)                  # displacement, not velocity
        heart = band_rate(pos_signal(cw, fps), fps, HEART_BAND)
        out.append({"t": t0 + WIN_S / 2, "fps": fps, "resp": resp, "heart": heart, "face_px": int(np.median(face_px[a:b])), "frames": n})
    return out, n, fps


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--hours", type=float, default=6); a = ap.parse_args()
    state = json.load(open(STATE)) if os.path.exists(STATE) else {"done": []}
    now = time.time()
    recs = [f for f in api("/api/dataset/list") if f["path"].startswith("camera_rec/") and f["path"].endswith(".ts")
            and now - f["mtime"] > 60 and now - f["mtime"] < a.hours * 3600 and f["path"] not in state["done"]]
    print("%d new recordings in the last %.0f h" % (len(recs), a.hours))
    results = []
    for f in recs:
        people = api("/api/health/samples", type="room_people", **{"from": (f["mtime"] - 330) * 1000, "to": f["mtime"] * 1000})
        if not any((p["value"] or 0) >= 1 for p in people):
            state["done"].append(f["path"]); continue
        tmp = os.path.join(tempfile.gettempdir(), "camvit.ts")
        t0 = time.time(); download(f["path"], tmp)
        wins, n, fps = analyse(tmp)
        start = f["mtime"] - n / fps                                      # the file ends at its mtime (deckhub keeps it)
        hr = api("/api/health/samples", type="heart_rate", **{"from": int((start - 90) * 1000), "to": int((f["mtime"] + 90) * 1000)})
        items = []
        for w in wins:
            t = start + w["t"]; tm = int(t * 1000)
            near = [h for h in hr if abs(h["t_start"] / 1000 - t) <= 60]
            watch = min(near, key=lambda h: abs(h["t_start"] / 1000 - t))["value"] if near else None
            (rr, rc), (hb, hc) = w["resp"], w["heart"]
            if rr is not None:
                items.append({"type": "camera_resp_rate", "id": "vit-%s-%d" % (os.path.basename(f["path"]), tm), "t": tm, "v": round(rr, 1),
                              "src": "cam-flow", "dev": "skyviper", "x": {"conf": round(rc, 3), "window_s": WIN_S}})
            if hb is not None:
                items.append({"type": "camera_heart_rate", "id": "vit-%s-%d" % (os.path.basename(f["path"]), tm), "t": tm, "v": round(hb, 1),
                              "src": "cam-rppg", "dev": "skyviper", "x": {"conf": round(hc, 3), "face_px": w["face_px"], "watch_hr": watch,
                                                                          "diff": None if watch is None else round(hb - watch, 1)}})
            results.append({"rec": f["path"], "t": t, "resp": rr, "resp_conf": rc, "heart": hb, "heart_conf": hc, "watch": watch, "face_px": w["face_px"]})
        if items: post(items)
        print("  %s: %d frames at %.1f fps, %d still windows, %.0f s" % (os.path.basename(f["path"]), n, fps, len(wins), time.time() - t0))
        state["done"].append(f["path"]); json.dump(state, open(STATE, "w"))
        try: os.remove(tmp)
        except OSError: pass
    json.dump(state, open(STATE, "w"))
    # camera vs watch
    both = [r for r in results if r["heart"] is not None and r["watch"] is not None]
    rep = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "windows": len(results), "with_watch": len(both)}
    if both:
        d = np.array([r["heart"] - r["watch"] for r in both]); good = [r for r in both if r["heart_conf"] >= 0.5]
        rep.update({"heart_mae_all": round(float(np.abs(d).mean()), 1), "within_10bpm_all": round(float((np.abs(d) <= 10).mean()), 2),
                    "confident_windows": len(good),
                    "heart_mae_confident": round(float(np.mean([abs(r["heart"] - r["watch"]) for r in good])), 1) if good else None,
                    "median_face_px": int(np.median([r["face_px"] for r in both]))})
    rr = [r["resp"] for r in results if r["resp"] is not None and r["resp_conf"] >= 0.5]
    rep["resp_confident"] = len(rr); rep["resp_median"] = round(float(np.median(rr)), 1) if rr else None
    print(json.dumps(rep))
    os.makedirs(os.path.join(HERE, "reports"), exist_ok=True)
    json.dump({"summary": rep, "windows": results}, open(os.path.join(HERE, "reports", "camera_vitals_%s.json" % time.strftime("%Y%m%d_%H%M%S")), "w"), indent=1)


if __name__ == "__main__":
    main()
