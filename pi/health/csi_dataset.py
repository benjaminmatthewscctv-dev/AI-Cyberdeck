#!/usr/bin/env python3
"""csi_dataset - CSI recordings lined up with wearable ground truth, for training on deckhub and the home PC.

  record   (service csi-recorder) keeps the CSI dashboard recording in 5-minute chunks while the room is occupied,
           plus one chunk in every CSI_EMPTY_EVERY while it is empty (negative examples for presence),
           (~/csi/captures/YYYYmmdd_HHMMSS_continuous.parquet + .meta.json, every frame with its t_host). Chunks are the
           dashboard's own capture format; recording stops while nobody is there, and the oldest "continuous" chunks are deleted
           above CSI_MAX_GB. A recording someone started by hand is never touched.
  build    (timer csi-dataset, hourly) joins every chunk with the health samples from health-ingest (~/health/health.db) by time:
           one row per health sample that falls inside a chunk, with the chunk file and the frame range covering
           [t - WINDOW_S/2, t + WINDOW_S/2]. Written to ~/datasets/csi_health/index.parquet (+ index.csv for a quick look).
           The raw frames stay in the chunk files; a training loader reads the rows' frame slices from them.

Clocks: t_host is the Pi's UTC wall clock when a frame arrived; health samples are the wearable's timestamps in UTC as Health
Connect reports them (both NTP-synced). Wearable heart rate is typically one reading per 1-10 minutes and respiratory rate often only
during sleep, so these are sparse labels for windows, not beat-by-beat truth.

  ~/csi/venv/bin/python csi_dataset.py record | build
"""
import glob, json, os, sqlite3, sys, time, urllib.request

DASH = os.environ.get("CSI_DASH", "http://100.100.233.56:8000")
CAPTURES = os.path.expanduser(os.environ.get("CSI_CAPTURES", "~/csi/captures"))
HEALTH_DB = os.path.expanduser(os.environ.get("HEALTH_DB", "~/health/health.db"))
OUT = os.path.expanduser(os.environ.get("DATASET_DIR", "~/datasets/csi_health"))
CHUNK_S = int(os.environ.get("CSI_CHUNK_S", "300"))
MAX_BYTES = float(os.environ.get("CSI_MAX_GB", "60")) * 1e9
WINDOW_S = float(os.environ.get("DATASET_WINDOW_S", "30"))
ALWAYS = os.environ.get("CSI_RECORD_ALWAYS", "0") == "1"      # record even when the room reads empty
EMPTY_HOLD_S = float(os.environ.get("CSI_EMPTY_HOLD_S", "60"))  # presence flickers: stop only after it has read empty this long
# Empty-room CSI is needed too (a presence model has to see "nobody"): while the room reads empty, one chunk in every
# CSI_EMPTY_EVERY is still recorded (4 -> a quarter of the empty time, 5 min in every 20).
EMPTY_EVERY = int(os.environ.get("CSI_EMPTY_EVERY", "4"))
LABEL = "continuous"
# Interval readings longer than this are summaries, not labels for a moment (Samsung Health writes whole-day step totals).
MAX_SPAN_S = {"steps": 3600}
TYPES = ("heart_rate", "resting_heart_rate", "respiratory_rate", "hrv_rmssd", "spo2", "body_temperature",
         "sleep_stage", "steps", "exercise", "camera_people", "camera_motion", "room_people",
         "camera_resp_rate", "camera_heart_rate")                   # (csi_calibration events are not labels)
# Instant readings label the frames around them: WINDOW_S by default; the camera labels come every 10 s, so +-5 s each.
WINDOW_BY_TYPE = {"camera_people": 10.0, "camera_motion": 10.0, "room_people": 10.0}
# Readings from the wearable describe its wearer - they label the room's CSI only while the cameras see someone there (2026-09-24:
# heart rate kept coming from the watch while its wearer was out 07:20-10:48 and would have labelled empty-room CSI). Each such row
# gets in_room = yes / unknown (no camera labels at the time); rows with the cameras seeing nobody are left out.
WEARABLE = {"heart_rate", "resting_heart_rate", "respiratory_rate", "hrv_rmssd", "spo2", "body_temperature", "sleep_stage", "steps", "exercise"}


def log(msg): print(msg, flush=True)


def api(path, body=None, timeout=60):
    req = urllib.request.Request(DASH + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"}, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try: return e.code, json.load(e)
        except Exception: return e.code, {}
    except Exception as e:
        return 0, {"error": str(e)}


# ---------------------------------------------------------------- record
def ours(meta_path):
    try:
        with open(meta_path) as f: return json.load(f).get("label") == LABEL
    except (OSError, ValueError): return False


def prune():
    metas = sorted(glob.glob(os.path.join(CAPTURES, "*_%s.meta.json" % LABEL)))
    pairs = [(m, m[:-len(".meta.json")] + ".parquet") for m in metas if ours(m)]
    total = sum(os.path.getsize(p) for m, p in pairs if os.path.exists(p))
    for m, p in pairs:
        if total <= MAX_BYTES: break
        if os.path.exists(p): total -= os.path.getsize(p); os.remove(p)
        os.remove(m); log("deleted %s (over %.0f GB)" % (os.path.basename(p), MAX_BYTES / 1e9))


def record():
    log("csi-recorder: %d s chunks while occupied%s -> %s (max %.0f GB)" % (CHUNK_S, " (always)" if ALWAYS else "", CAPTURES, MAX_BYTES / 1e9))
    mine, started, last_state, seen = False, 0.0, None, 0.0

    def on_stop(*_):                                        # service stop/restart: save the open chunk, don't leave it running
        if mine: api("/api/record/stop", {}); log("stopping: chunk saved")
        sys.exit(0)
    import signal
    signal.signal(signal.SIGTERM, on_stop)
    while True:
        code, st = api("/api/status", timeout=5)
        if bool(((st or {}).get("presence") or {}).get("occupied")): seen = time.time()
        live = code == 200 and ((st or {}).get("stats") or {}).get("packet_rate", 0) > 1
        occupied_now = time.time() - seen < EMPTY_HOLD_S
        empty_turn = EMPTY_EVERY > 0 and int(time.time() // CHUNK_S) % EMPTY_EVERY == 0
        want = live and (ALWAYS or occupied_now or empty_turn)
        if mine and (not want or time.time() - started >= CHUNK_S):
            code, r = api("/api/record/stop", {})
            saved = (r.get("saved") or {}).get("parquet") if code == 200 else None
            log("chunk saved: %s" % (os.path.basename(saved) if saved else "(nothing: %s)" % r)); mine = False
            prune()
        state = ("no CSI from the node" if not live else "room empty - not recording" if not want else
                 "recording" if occupied_now or ALWAYS else "recording an empty-room chunk")
        if want and not mine:
            code, r = api("/api/record/start", {"label": LABEL, "tags": ["auto", "health-ground-truth"],
                                                "notes": "csi-recorder: continuous chunk for wearable ground truth"})
            if code == 200: mine, started = True, time.time()
            else: state = "the dashboard is recording something else - waiting" if code == 409 else "could not start: %s %s" % (code, r)
        if state != last_state: log(state); last_state = state
        time.sleep(5)


# ---------------------------------------------------------------- build
def build():
    import pyarrow as pa, pyarrow.parquet as pq
    os.makedirs(OUT, exist_ok=True)
    if not os.path.exists(HEALTH_DB): log("no health data yet (%s)" % HEALTH_DB); return
    db = sqlite3.connect("file:%s?mode=ro" % HEALTH_DB, uri=True)
    rows, skipped_away = [], 0
    for meta_path in sorted(glob.glob(os.path.join(CAPTURES, "*.meta.json"))):
        pq_path = meta_path[:-len(".meta.json")] + ".parquet"
        try:
            meta = json.load(open(meta_path))
            t0, t1 = float(meta["start_host_ts"]), float(meta["end_host_ts"])
        except (OSError, ValueError, KeyError): continue
        if not os.path.exists(pq_path) or t1 <= t0: continue
        hs = db.execute("SELECT type, t_start, t_end, value, extra, src, dev FROM samples WHERE t_start <= ? AND t_end >= ? "
                        "AND type IN (%s) ORDER BY t_start" % ",".join("?" * len(TYPES)),
                        [int(t1 * 1000), int(t0 * 1000)] + list(TYPES)).fetchall()
        if not hs: continue
        try:                                                    # a chunk stopped with no frames is an empty table without t_host
            if "t_host" not in pq.read_schema(pq_path).names: continue
            t_host = pq.read_table(pq_path, columns=["t_host"]).column(0).to_numpy()
        except Exception as e:
            log("skipped %s: %s" % (os.path.basename(pq_path), e)); continue
        if not len(t_host): continue
        import numpy as np
        # the cameras' room counts over this chunk: a wearable reading only describes the CSI when its wearer is in the room
        room = [(t / 1000.0, (c or 0)) for typ_, t, _, c, *_ in hs if typ_ == "room_people"]
        for typ, ts, te, v, extra, src, dev in hs:
            if te and typ in MAX_SPAN_S and (te - ts) / 1000.0 > MAX_SPAN_S[typ]: continue
            if typ == "steps" and te and te > ts and v is not None:        # counts over different spans -> steps per minute
                extra = json.dumps({"count": v, "minutes": round((te - ts) / 60000.0, 2)}); v = round(v / ((te - ts) / 60000.0), 1)
            mid = (ts + te) / 2000.0 if te and te != ts else ts / 1000.0
            if te and te > ts:                                        # an interval label (steps, sleep stage, exercise): exactly its span
                lo, hi = max(ts / 1000.0, t0), min(te / 1000.0, t1)
            else:
                w = WINDOW_BY_TYPE.get(typ, WINDOW_S); lo, hi = mid - w / 2, mid + w / 2
            a, b = int(np.searchsorted(t_host, lo)), int(np.searchsorted(t_host, hi))
            if b - a < 10: continue
            in_room = ""
            if typ in WEARABLE:                                   # yes / no / unknown (no camera labels then, e.g. before 2026-09-24)
                near = [c for t, c in room if lo - 15 <= t <= hi + 15]
                in_room = ("yes" if max(near) >= 1 else "no") if near else "unknown"
                if in_room == "no": skipped_away += 1; continue    # the wearer was elsewhere: this CSI is not about them
            rows.append({"capture": os.path.basename(pq_path), "label_type": typ, "value": v,
                         "extra": extra or "", "t_label": mid, "t_from": float(t_host[a]), "t_to": float(t_host[b - 1]),
                         "frame_start": a, "frame_end": b, "n_frames": b - a,
                         "capture_label": meta.get("label", ""), "src": src or "", "dev": dev or "", "in_room": in_room})
    table = pa.Table.from_pylist(rows) if rows else pa.table({"capture": pa.array([], pa.string())})
    tmp = os.path.join(OUT, "index.parquet.tmp")
    pq.write_table(table, tmp); os.replace(tmp, os.path.join(OUT, "index.parquet"))
    import csv
    with open(os.path.join(OUT, "index.csv.tmp"), "w", newline="") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    os.replace(os.path.join(OUT, "index.csv.tmp"), os.path.join(OUT, "index.csv"))
    by = {}
    for r in rows: by[r["label_type"]] = by.get(r["label_type"], 0) + 1
    inr = {}
    for r in rows:
        if r["in_room"]: inr[r["in_room"]] = inr.get(r["in_room"], 0) + 1
    log("dataset: %d labelled windows %s -> %s; wearable rows in the room: %s, %d left out (wearer away)"
        % (len(rows), json.dumps(by), OUT, json.dumps(inr), skipped_away))


if __name__ == "__main__":
    {"record": record, "build": build}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: sys.exit(__doc__))()
