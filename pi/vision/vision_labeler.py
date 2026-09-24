#!/usr/bin/env python3
"""vision-labeler - the mobile node's camera as a second, independent reference for the WiFi sensing: who is in the room, and
whether anyone is moving, every few seconds, with timestamps.

Every PERIOD_S (10 s):
  - the newest frame from c5-camera (/dev/shm/c5-camera/latest.jpg, 640 px long side, upright; skipped when older than 5 s - no stale labels)
  - motion, measured here: mean absolute difference of two frames 1 s apart (grey, 160x90). A fact about the pixels, not a guess:
    ~1.5 with someone sitting at the bench making small movements (measured 2026-09-24); walking reads far higher.
  - people from the person detector on the home PC (laptop/person_detector.py: YOLO11n on the Radeon via DirectML, ~15 ms per
    frame, boxes + scores), and posture from a vision model there (Ollama, default qwen2.5vl:3b, ~0.4 s once loaded, JSON forced
    by a schema). The model's own count is kept next to the detector's as a cross-check; when the detector is down its count is
    used instead. A single frame cannot show motion, so neither is asked for it.
  - both go into health-ingest (the same ground-truth store as the wearable readings) as "camera_people" and "camera_motion"
    items, so csi_dataset.py lines them up with the CSI chunks like any other label.
  - a small copy of the frame is kept per label in ~/datasets/camera_labels/YYYYmmdd/HHMMSS_<n>p.jpg so any label can be checked
    by eye (at most 320 px, same shape as the live view) (oldest removed above LABEL_IMG_GB); /api/dataset lists them for the laptop.
When the home PC is off, motion is still recorded and people counts pause (logged once).
  journalctl -u vision-labeler -f
"""
import base64, datetime, glob, io, json, os, time, urllib.request
from PIL import Image, ImageChops, ImageStat

LIVE = "/dev/shm/c5-camera/latest.jpg"
OLLAMA = os.environ.get("VISION_OLLAMA", "http://100.101.188.108:11434")
MODEL = os.environ.get("VISION_MODEL", "qwen2.5vl:3b")
PERIOD_S = float(os.environ.get("VISION_PERIOD_S", "10"))
MOTION_T = float(os.environ.get("VISION_MOTION_T", "4.0"))
INGEST = os.environ.get("VISION_INGEST", "http://127.0.0.1:8002")
DETECTOR = os.environ.get("VISION_DETECTOR", "http://100.101.188.108:8120")
TOKEN_FILE = os.path.expanduser("~/.config/health-ingest/token")
IMG_DIR = os.path.expanduser(os.environ.get("VISION_IMG_DIR", "~/datasets/camera_labels"))
IMG_MAX = float(os.environ.get("LABEL_IMG_GB", "2")) * 1e9

SCHEMA = {"type": "object", "required": ["people", "posture", "confidence"], "properties": {
    "people": {"type": "integer"},
    "posture": {"type": "string", "enum": ["none", "sitting", "standing", "lying", "mixed"]},
    "confidence": {"type": "number"}}}
PROMPT = ("One frame from a fixed camera in a room. Count the people visible; a partly visible person counts, a person in a "
          "picture, poster or screen does not. posture: none if nobody, otherwise sitting, standing, lying or mixed. "
          "confidence 0-1 in your count. Answer only JSON.")


def log(msg): print(msg, flush=True)


def frame():
    """(jpeg bytes, PIL image) of the newest camera frame, or None when it is stale or missing"""
    try:
        if time.time() - os.path.getmtime(LIVE) > 5: return None
        b = open(LIVE, "rb").read(); im = Image.open(io.BytesIO(b)); im.load(); return b, im
    except (OSError, ValueError): return None


def motion():
    a = frame(); time.sleep(1.0); b = frame()
    if not a or not b: return None, None
    g = lambda im: im.convert("L").resize((160, 90))
    return round(ImageStat.Stat(ImageChops.difference(g(a[1]), g(b[1]))).mean[0], 2), b


def ask_model(jpeg):
    body = {"model": MODEL, "prompt": PROMPT, "images": [base64.b64encode(jpeg).decode()], "stream": False, "format": SCHEMA,
            "options": {"temperature": 0}, "keep_alive": "30m"}
    req = urllib.request.Request(OLLAMA + "/api/generate", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r: return json.loads(json.load(r)["response"])


def detect(jpeg):
    req = urllib.request.Request(DETECTOR + "/detect", data=jpeg, headers={"Content-Type": "image/jpeg", "X-Deck-Token": token()})
    with urllib.request.urlopen(req, timeout=10) as r: return json.load(r)


def token(): return open(TOKEN_FILE).read().strip()


def post(items):
    req = urllib.request.Request(INGEST + "/api/health/ingest", data=json.dumps({"phone": "vision-labeler", "items": items}).encode(),
                                 headers={"Content-Type": "application/json", "X-Deck-Token": token()})
    with urllib.request.urlopen(req, timeout=10) as r: return json.load(r)


def keep_image(im, t, people):
    d = os.path.join(IMG_DIR, time.strftime("%Y%m%d", time.localtime(t)))
    os.makedirs(d, exist_ok=True)
    small = im.convert("RGB"); small.thumbnail((320, 320))                 # keep the shape (the live view is rotated to portrait)
    small.save(os.path.join(d, "%s_%sp.jpg" % (time.strftime("%H%M%S", time.localtime(t)),
                                                                              "x" if people is None else people)), quality=70)


def prune_images():
    files = sorted(glob.glob(os.path.join(IMG_DIR, "*", "*.jpg")))
    total = sum(os.path.getsize(f) for f in files)
    while files and total > IMG_MAX:
        f = files.pop(0); total -= os.path.getsize(f); os.remove(f)


def main():
    log("vision-labeler: every %.0f s, people from the detector at %s, posture from %s at %s, motion threshold %.1f"
        % (PERIOD_S, DETECTOR, MODEL, OLLAMA, MOTION_T))
    said, n = None, 0
    while True:
        t0 = time.time()
        score, cur = motion()
        if cur is None:
            state = "camera frames are stale or missing - waiting"
        else:
            t_ms = int(time.time() * 1000); jpeg, im = cur
            items = [{"type": "camera_motion", "id": "cam-%d" % t_ms, "t": t_ms, "v": score, "src": "frame-diff", "dev": "skyviper",
                      "x": {"moving": score > MOTION_T}}]
            people, det, ans, why = None, None, None, []
            try: det = detect(jpeg)
            except Exception as e: why.append("detector %s" % e.__class__.__name__)
            try: ans = ask_model(jpeg)
            except Exception as e: why.append("vision model %s" % e.__class__.__name__)
            if det is not None or ans is not None:
                people = det["people"] if det is not None else int(ans.get("people", 0))
                x = {"posture": "none" if people == 0 else (ans or {}).get("posture"), "vlm_people": (ans or {}).get("people"), "vlm_confidence": (ans or {}).get("confidence")}
                if det is not None: x.update({"scores": [b[4] for b in det["boxes"]], "boxes": [b[:4] for b in det["boxes"]], "frame": [det["w"], det["h"]]})
                items.append({"type": "camera_people", "id": "cam-%d" % t_ms, "t": t_ms, "v": people, "dev": "skyviper", "x": x,
                              "src": "yolo11n" if det is not None else "vision:" + MODEL})
            state = "labelling" + (" (%s unavailable)" % ", ".join(why) if why else "") if people is not None else                     "home PC not reachable (%s) - motion only" % ", ".join(why)
            try:
                post(items); keep_image(im, t_ms / 1000.0, people); n += 1
                if n % 360 == 0: prune_images(); log("%d labels so far; last: %s people, motion %.2f" % (n, people, score))
            except Exception as e:
                state = "could not store labels: %s" % e
        if state != said: log(state); said = state
        time.sleep(max(0.5, PERIOD_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
