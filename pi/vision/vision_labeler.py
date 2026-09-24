#!/usr/bin/env python3
"""vision-labeler - the deck's cameras as a second, independent reference for the WiFi sensing: who is in the room, and whether
anyone is moving, every few seconds, with timestamps.

Cameras (0.3): the SkyViper on the C5 node ("skyviper", /dev/shm/c5-camera) and deckhub's ultrawide OV5647 ("pi-ultrawide",
/dev/shm/pi-camera). Each gets its own camera_people / camera_motion labels (dev = the camera); "room_people" is the larger of the
two counts - someone out of one camera's view still counts - and is what training uses for presence and people.

Every PERIOD_S (10 s):
  - the newest frame from each camera (skipped when older than 5 s - no stale labels)
  - motion, measured here: mean absolute difference of two frames 1 s apart (grey, 160x90). A fact about the pixels, not a guess:
    per camera, since the scenes differ: SkyViper ~1.5-2.8 with someone sitting at the bench (threshold 4), the ultrawide ~0.5 on a
    still scene (threshold 1.5), both measured 2026-09-24.
  - people from the person detector on the home PC (laptop/person_detector.py: YOLO11s on the Radeon via DirectML, ~12 ms per
    frame, boxes + scores), and posture from a vision model there (Ollama, default qwen2.5vl:3b, ~0.4 s once loaded, JSON forced
    by a schema). The model's own count is kept next to the detector's as a cross-check; when the detector is down its count is
    used instead. A single frame cannot show motion, so neither is asked for it.
  - both go into health-ingest (the same ground-truth store as the wearable readings) as "camera_people" and "camera_motion"
    items, so csi_dataset.py lines them up with the CSI chunks like any other label.
  - a small copy of each frame is kept per label in ~/datasets/camera_labels/YYYYmmdd/HHMMSS_<camera>_<n>p.jpg so any label can be checked
    by eye (at most 320 px, same shape as the live view) (oldest removed above LABEL_IMG_GB); /api/dataset lists them for the laptop.
When the home PC is off, motion is still recorded and people counts pause (logged once).
  journalctl -u vision-labeler -f
"""
import base64, datetime, glob, io, json, os, time, urllib.request
from PIL import Image, ImageChops, ImageStat

CAMERAS = [  # name, live frame, motion threshold (frame difference above which someone is moving)
    ("skyviper", "/dev/shm/c5-camera/latest.jpg", float(os.environ.get("VISION_MOTION_T", "4.0"))),
    ("pi-ultrawide", "/dev/shm/pi-camera/latest.jpg", float(os.environ.get("VISION_MOTION_T_PI", "1.5"))),
]
OLLAMA = os.environ.get("VISION_OLLAMA", "http://100.101.188.108:11434")
MODEL = os.environ.get("VISION_MODEL", "qwen2.5vl:3b")
PERIOD_S = float(os.environ.get("VISION_PERIOD_S", "10"))
INGEST = os.environ.get("VISION_INGEST", "http://127.0.0.1:8002")
DETECTOR = os.environ.get("VISION_DETECTOR", "http://100.101.188.108:8120")
# CSI presence baseline, measured when the cameras say the room is empty. csi-dash judges presence against an empty-room baseline it
# otherwise guesses at start-up (2026-09-24 it read "occupied" all through 07:20-10:48 while nobody was there; the cameras had it
# right). When both cameras have seen nobody and no motion for EMPTY_FOR_S, its /api/presence/calibrate is called (the last window
# of CSI becomes the baseline) - at most every CALIBRATE_EVERY_S, and on the first empty stretch after this service starts
# (the Pi restarting also restarts csi-dash, which loses its baseline).
CSI_DASH = os.environ.get("VISION_CSI_DASH", "http://100.100.233.56:8000")
EMPTY_FOR_S = float(os.environ.get("VISION_EMPTY_FOR_S", "600"))
CALIBRATE_EVERY_S = float(os.environ.get("VISION_CALIBRATE_EVERY_S", "21600"))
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
def token(): return open(TOKEN_FILE).read().strip()


def frame(path):
    """(jpeg bytes, PIL image) of a camera's newest frame, or None when it is stale or missing"""
    try:
        if time.time() - os.path.getmtime(path) > 5: return None
        b = open(path, "rb").read(); im = Image.open(io.BytesIO(b)); im.load(); return b, im
    except (OSError, ValueError): return None


def motions():
    """{camera: (score, (jpeg, image))} - every camera sampled over the same second"""
    first = {name: frame(path) for name, path, _ in CAMERAS}
    time.sleep(1.0)
    g = lambda im: im.convert("L").resize((160, 90))
    out = {}
    for name, path, _ in CAMERAS:
        b = frame(path)
        if first[name] and b: out[name] = (round(ImageStat.Stat(ImageChops.difference(g(first[name][1]), g(b[1]))).mean[0], 2), b)
    return out


def ask_model(jpeg):
    body = {"model": MODEL, "prompt": PROMPT, "images": [base64.b64encode(jpeg).decode()], "stream": False, "format": SCHEMA,
            "options": {"temperature": 0}, "keep_alive": "30m"}
    req = urllib.request.Request(OLLAMA + "/api/generate", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r: return json.loads(json.load(r)["response"])


def detect(jpeg):
    req = urllib.request.Request(DETECTOR + "/detect", data=jpeg, headers={"Content-Type": "image/jpeg", "X-Deck-Token": token()})
    with urllib.request.urlopen(req, timeout=10) as r: return json.load(r)


def post(items):
    req = urllib.request.Request(INGEST + "/api/health/ingest", data=json.dumps({"phone": "vision-labeler", "items": items}).encode(),
                                 headers={"Content-Type": "application/json", "X-Deck-Token": token()})
    with urllib.request.urlopen(req, timeout=10) as r: return json.load(r)


def keep_image(im, t, cam, people):
    d = os.path.join(IMG_DIR, time.strftime("%Y%m%d", time.localtime(t)))
    os.makedirs(d, exist_ok=True)
    small = im.convert("RGB"); small.thumbnail((320, 320))                 # keep the shape (portrait SkyViper, landscape ultrawide)
    small.save(os.path.join(d, "%s_%s_%sp.jpg" % (time.strftime("%H%M%S", time.localtime(t)), cam, "x" if people is None else people)),
               quality=70)


def prune_images():
    files = sorted(glob.glob(os.path.join(IMG_DIR, "*", "*.jpg")))
    total = sum(os.path.getsize(f) for f in files)
    while files and total > IMG_MAX:
        f = files.pop(0); total -= os.path.getsize(f); os.remove(f)


def label(name, t_ms, score, jpeg, thr):
    """one camera's items and its people count (None when the home PC could not say); why = what was unavailable"""
    items = [{"type": "camera_motion", "id": "cam-%s-%d" % (name, t_ms), "t": t_ms, "v": score, "src": "frame-diff", "dev": name,
              "x": {"moving": score > thr}}]
    people, det, ans, why = None, None, None, []
    try: det = detect(jpeg)
    except Exception as e: why.append("detector %s" % e.__class__.__name__)
    try: ans = ask_model(jpeg)
    except Exception as e: why.append("vision model %s" % e.__class__.__name__)
    if det is not None or ans is not None:
        people = det["people"] if det is not None else int(ans.get("people", 0))
        x = {"posture": "none" if people == 0 else (ans or {}).get("posture"), "vlm_people": (ans or {}).get("people"),
             "vlm_confidence": (ans or {}).get("confidence")}
        if det is not None:
            x.update({"scores": [b[4] for b in det["boxes"]], "boxes": [b[:4] for b in det["boxes"]], "frame": [det["w"], det["h"]]})
        items.append({"type": "camera_people", "id": "cam-%s-%d" % (name, t_ms), "t": t_ms, "v": people, "dev": name, "x": x,
                      "src": "yolo11n" if det is not None else "vision:" + MODEL})
    return items, people, why


def main():
    log("vision-labeler: every %.0f s, cameras %s; people from the detector at %s, posture from %s at %s"
        % (PERIOD_S, ", ".join("%s (motion > %.1f)" % (n, t) for n, _, t in CAMERAS), DETECTOR, MODEL, OLLAMA))
    said, n = None, 0
    empty_since, last_cal = None, 0.0                   # last_cal 0: the first empty stretch after a start calibrates
    while True:
        t0 = time.time()
        m = motions()
        if not m:
            state = "no fresh frames from any camera - waiting"
        else:
            t_ms = int(time.time() * 1000); items, counts, whys = [], {}, set()
            for name, path, thr in CAMERAS:
                if name not in m: continue
                score, (jpeg, im) = m[name]
                its, people, why = label(name, t_ms, score, jpeg, thr)
                items += its; whys.update(why)
                if people is not None: counts[name] = people
                try: keep_image(im, t_ms / 1000.0, name, people)
                except OSError: pass
            if counts:                                          # the room: the most that any one camera sees
                items.append({"type": "room_people", "id": "room-%d" % t_ms, "t": t_ms, "v": max(counts.values()), "src": "cameras",
                              "dev": "+".join(sorted(counts)),
                              "x": {"per_camera": counts, "moving": any(m[c][0] > thr for c, _, thr in CAMERAS if c in m)}})
            # empty-room CSI calibration: every camera answered, nobody, no motion - for EMPTY_FOR_S in a row
            all_empty = len(counts) == len(CAMERAS) and max(counts.values()) == 0 and not any(m[c][0] > thr for c, _, thr in CAMERAS if c in m)
            empty_since = (empty_since or time.time()) if all_empty else None
            if empty_since and time.time() - empty_since >= EMPTY_FOR_S and time.time() - last_cal >= CALIBRATE_EVERY_S:
                try:
                    req = urllib.request.Request(CSI_DASH + "/api/presence/calibrate", data=b"", method="POST")
                    with urllib.request.urlopen(req, timeout=10) as r: res = json.load(r)
                    log("CSI empty-room baseline set from %d min of camera-confirmed empty room: %s" % ((time.time() - empty_since) / 60, res))
                    last_cal = time.time()
                    items.append({"type": "csi_calibration", "id": "cal-%d" % t_ms, "t": t_ms, "v": res.get("baseline"), "src": "vision-labeler",
                                  "dev": "csi-dash", "x": {"empty_for_s": int(time.time() - empty_since)}})
                except Exception as e:
                    log("CSI calibration failed: %s" % e); last_cal = time.time() - CALIBRATE_EVERY_S + 600   # retry in 10 min
            missing = [c for c, _, _ in CAMERAS if c not in m]
            if counts:
                state = "labelling %s" % "+".join(sorted(counts))
                if whys: state += " (%s unavailable)" % ", ".join(sorted(whys))
                if missing: state += " - no frames from %s" % ", ".join(missing)
            else:
                state = "home PC not reachable (%s) - motion only" % ", ".join(sorted(whys))
            try:
                post(items); n += 1
                if n % 360 == 0: prune_images(); log("%d cycles so far; last counts %s" % (n, counts))
            except Exception as e:
                state = "could not store labels: %s" % e
        if state != said: log(state); said = state
        time.sleep(max(0.5, PERIOD_S - (time.time() - t0)))


if __name__ == "__main__":
    main()
