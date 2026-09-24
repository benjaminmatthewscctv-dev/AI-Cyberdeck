"""train_csi - trains the deck's WiFi-sensing models on the home PC from deckhub's dataset.

  deckd-ml\\venv\\Scripts\\python.exe train_csi.py            pull the newest data, then train and report
  ... train_csi.py --no-pull                                  train on what is already here
  ... train_csi.py --cnn                                      also a small 1-D CNN for presence on the Radeon (DirectML)

Data: pull_dataset.py copies deckhub's CSI chunks (~/csi/captures, one parquet per 5 minutes: every frame's t_host, amplitude and
phase per subcarrier) and the index that lines each ground-truth reading up with a frame range (camera people/motion every 10 s,
wearable heart rate, steps, sleep, ...). Everything lands in %USERPROFILE%\\deck-dataset.

Per labelled window, features that carry the physics: how much the amplitudes vary over time (bodies move the multipath), how fast
they change (motion), and how much of that variation sits in the breathing band (0.1-0.6 Hz) and the heart band (0.8-2.5 Hz) on the
subcarriers that vary most, plus RSSI. One model per target (HistGradientBoosting):
  presence (camera people > 0), people (count), moving (camera motion), heart_rate, respiratory_rate, steps (per minute),
  resp_camera (breathing measured from the SkyViper video by camera_vitals.py, confident windows only)
Scored by cross-validation grouped by chunk (a chunk is never in both training and test, so neighbouring seconds cannot leak), and
always next to the trivial baseline (majority class / mean) - a model has to beat that to mean anything.
Output: models\\csi_<target>.joblib, reports\\report_<time>.json, and the same summary printed.
"""
import argparse, glob, json, os, subprocess, sys, time
import numpy as np, pandas as pd, pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(os.path.expanduser("~"), "deck-dataset")
BANDS = {"breath": (0.1, 0.6), "heart": (0.8, 2.5), "fast": (3.0, 8.0)}
FS = 20.0                                              # windows are resampled to 20 Hz before the spectrum
MOTION_T = 4.0                                         # the camera's frame difference above which someone is "moving"
MIN_LABELS = 20


def pull():
    env = dict(os.environ, DECK_TOKEN=open(os.path.join(HERE, "token")).read().strip())
    subprocess.run([sys.executable, os.path.join(HERE, "pull_dataset.py"), DATA], env=env, check=False)


_cache = {}
def chunk(name):
    if name not in _cache:
        if len(_cache) > 6: _cache.clear()
        t = pq.read_table(os.path.join(DATA, "captures", name), columns=["t_host", "amp", "rssi"])
        amp = t.column("amp").combine_chunks()
        try: a = amp.flatten().to_numpy(zero_copy_only=False).reshape(len(amp), -1).astype(np.float32)
        except ValueError: a = np.array([np.asarray(x, dtype=np.float32) for x in amp.to_pylist()], dtype=object)
        _cache[name] = (t.column("t_host").to_numpy(), a, t.column("rssi").to_numpy().astype(np.float32))
    return _cache[name]


def features(name, a0, a1):
    t, amp, rssi = chunk(name)
    t, amp, rssi = t[a0:a1], amp[a0:a1], rssi[a0:a1]
    if amp.dtype == object:                                # mixed subcarrier counts: keep the common width
        w = min(len(x) for x in amp); amp = np.stack([x[:w] for x in amp]).astype(np.float32)
    if len(t) < 20 or t[-1] - t[0] < 2: return None
    amp = np.nan_to_num(amp); dur = float(t[-1] - t[0])
    sd = amp.std(0); mean = amp.mean(0) + 1e-6
    f = {"n": len(t), "dur": dur, "rate": len(t) / dur, "rssi_mean": float(rssi.mean()), "rssi_std": float(rssi.std()),
         "amp_mean": float(mean.mean()), "cv_mean": float((sd / mean).mean()), "cv_max": float((sd / mean).max()),
         "cv_p90": float(np.percentile(sd / mean, 90)),
         "diff_mean": float(np.abs(np.diff(amp, axis=0)).mean() / mean.mean())}
    top = np.argsort(sd)[-10:]                            # the subcarriers that vary most
    grid = np.arange(t[0], t[-1], 1.0 / FS)
    if len(grid) >= 32:
        sig = np.stack([np.interp(grid, t, amp[:, k]) for k in top], 1)
        sig = sig - sig.mean(0); sig *= np.hanning(len(sig))[:, None]
        spec = (np.abs(np.fft.rfft(sig, axis=0)) ** 2).mean(1); freq = np.fft.rfftfreq(len(sig), 1.0 / FS)
        total = spec[freq > 0.05].sum() + 1e-9
        for b, (lo, hi) in BANDS.items():
            m = (freq >= lo) & (freq <= hi)
            f["p_" + b] = float(spec[m].sum() / total) if m.any() else 0.0
            f["f_" + b] = float(freq[m][spec[m].argmax()] * 60) if m.any() and spec[m].any() else 0.0   # per minute
    return f


def load():
    idx = pd.read_parquet(os.path.join(DATA, "dataset", "index.parquet"))
    rows = []
    for r in idx.itertuples():
        if not os.path.exists(os.path.join(DATA, "captures", r.capture)): continue
        f = features(r.capture, int(r.frame_start), int(r.frame_end))
        if f: f.update({"capture": r.capture, "label_type": r.label_type, "value": r.value, "extra": r.extra,
                        "in_room": getattr(r, "in_room", "") or ""}); rows.append(f)
    return pd.DataFrame(rows)


def conf_of(extra):
    try: return float(json.loads(extra or "{}").get("conf", 0))
    except (ValueError, TypeError): return 0.0


CAM_CONF = 0.5          # camera vitals below this confidence are not used as labels (camera_vitals.py's peak-power share)


IN_ROOM_ONLY = True      # wearable labels only where the cameras saw the wearer in the room (in_room "yes"; "unknown" = before the cameras)


def targets(df):
    # people: the room label (the larger count of both cameras) where there is one, the single camera's before it existed
    cam = df[df.label_type == "room_people"] if (df.label_type == "room_people").any() else df[df.label_type == "camera_people"]
    mot = df[df.label_type == "camera_motion"]
    wear = df[df.in_room == "yes"] if IN_ROOM_ONLY else df                  # vitals: only while the wearer was in the room
    return {
        "presence": (cam, (cam.value > 0).astype(int), "class"),
        "people": (cam, cam.value.astype(int), "class"),
        "moving": (mot, (mot.value > MOTION_T).astype(int), "class"),
        "heart_rate": (wear[wear.label_type == "heart_rate"], wear[wear.label_type == "heart_rate"].value, "reg"),
        "respiratory_rate": (wear[wear.label_type == "respiratory_rate"], wear[wear.label_type == "respiratory_rate"].value, "reg"),
        "steps": (wear[wear.label_type == "steps"], wear[wear.label_type == "steps"].value, "reg"),
        # breathing seen by the camera (chest motion), only the confident windows; the camera's heart rate is not trained on -
        # at the SkyViper's distance it is ~15 bpm off the watch (camera_vitals reports keep checking it)
        "resp_camera": (cr := df[(df.label_type == "camera_resp_rate") & (df.extra.map(conf_of) >= CAM_CONF)], cr.value, "reg"),
    }


def evaluate(name, X, y, groups, kind):
    from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
    from sklearn.model_selection import GroupKFold
    from sklearn.metrics import accuracy_score, balanced_accuracy_score, mean_absolute_error
    n_groups = len(set(groups))
    if len(y) < MIN_LABELS or n_groups < 3: return {"skipped": "only %d labels in %d chunks (need %d in 3+)" % (len(y), n_groups, MIN_LABELS)}
    if kind == "class" and y.nunique() < 2: return {"skipped": "only one class so far (%s) - nothing to learn yet" % y.iloc[0]}
    cv = GroupKFold(n_splits=min(5, n_groups)); pred = np.zeros(len(y)); base = np.zeros(len(y))
    for tr, te in cv.split(X, y, groups):
        m = (HistGradientBoostingClassifier(max_iter=200, class_weight="balanced") if kind == "class" else HistGradientBoostingRegressor(max_iter=200))
        m.fit(X.iloc[tr], y.iloc[tr]); pred[te] = m.predict(X.iloc[te])
        base[te] = y.iloc[tr].mode()[0] if kind == "class" else y.iloc[tr].mean()
    final = (HistGradientBoostingClassifier(max_iter=200, class_weight="balanced") if kind == "class" else HistGradientBoostingRegressor(max_iter=200)).fit(X, y)
    import joblib
    os.makedirs(os.path.join(HERE, "models"), exist_ok=True)
    joblib.dump({"model": final, "features": list(X.columns), "kind": kind, "trained": time.time()}, os.path.join(HERE, "models", "csi_%s.joblib" % name))
    if kind == "class":
        return {"labels": len(y), "chunks": n_groups, "classes": {str(k): int(v) for k, v in y.value_counts().items()},
                "accuracy": round(accuracy_score(y, pred), 3), "balanced_accuracy": round(balanced_accuracy_score(y, pred), 3),
                "baseline_accuracy": round(accuracy_score(y, base), 3), "baseline_balanced": round(balanced_accuracy_score(y, base), 3)}
    return {"labels": len(y), "chunks": n_groups, "mae": round(mean_absolute_error(y, pred), 2),
            "baseline_mae": round(mean_absolute_error(y, base), 2), "range": [round(float(y.min()), 1), round(float(y.max()), 1)]}


def cnn_presence(df):
    """a small 1-D CNN on the raw amplitude windows, on the Radeon through DirectML - a check that the GPU path works end to end"""
    import torch, torch.nn as nn, torch_directml
    from sklearn.model_selection import GroupShuffleSplit
    kind = "room_people" if (df.label_type == "room_people").any() else "camera_people"
    cam = df[df.label_type == kind]
    if len(cam) < 50 or cam.value.gt(0).nunique() < 2: return {"skipped": "needs 50+ camera labels with both empty and occupied"}
    idx = pd.read_parquet(os.path.join(DATA, "dataset", "index.parquet")); idx = idx[idx.label_type == kind]
    xs, ys, gs = [], [], []
    for r in idx.itertuples():
        if not os.path.exists(os.path.join(DATA, "captures", r.capture)): continue
        t, amp, _ = chunk(r.capture); a = amp[int(r.frame_start):int(r.frame_end)]
        if a.dtype == object or len(a) < 64: continue
        grid = np.linspace(t[int(r.frame_start)], t[int(r.frame_end) - 1], 200)
        w = np.stack([np.interp(grid, t[int(r.frame_start):int(r.frame_end)], a[:, k]) for k in range(a.shape[1])], 0)
        w = (w - w.mean(1, keepdims=True)) / (w.std(1, keepdims=True) + 1e-6)
        xs.append(w.astype(np.float32)); ys.append(int(r.value > 0)); gs.append(r.capture)
    if len(set(ys)) < 2: return {"skipped": "one class only"}
    X = torch.tensor(np.stack(xs)); Y = torch.tensor(ys, dtype=torch.float32)
    tr, te = next(GroupShuffleSplit(1, test_size=0.3, random_state=0).split(xs, ys, gs))
    dev = torch_directml.device()
    net = nn.Sequential(nn.Conv1d(X.shape[1], 64, 7, padding=3), nn.ReLU(), nn.MaxPool1d(2), nn.Conv1d(64, 64, 5, padding=2), nn.ReLU(),
                        nn.AdaptiveAvgPool1d(1), nn.Flatten(), nn.Linear(64, 1)).to(dev)
    opt = torch.optim.Adam(net.parameters(), 1e-3); lossf = nn.BCEWithLogitsLoss(); t0 = time.time()
    for epoch in range(40):
        for i in range(0, len(tr), 32):
            b = tr[i:i + 32]; opt.zero_grad(); loss = lossf(net(X[b].to(dev)).squeeze(1), Y[b].to(dev)); loss.backward(); opt.step()
    with torch.no_grad(): p = (net(X[te].to(dev)).squeeze(1).cpu() > 0).float()
    return {"windows": len(xs), "test_windows": len(te), "test_accuracy": round(float((p == Y[te]).float().mean()), 3),
            "baseline": round(float(max(Y[te].mean(), 1 - Y[te].mean())), 3), "device": torch_directml.device_name(0).strip("\x00"),
            "seconds": round(time.time() - t0, 1)}


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--no-pull", action="store_true"); ap.add_argument("--cnn", action="store_true")
    a = ap.parse_args()
    if not a.no_pull: pull()
    df = load()
    print("windows with features: %d  %s" % (len(df), df.label_type.value_counts().to_dict() if len(df) else {}))
    report = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "windows": len(df), "results": {}}
    if len(df):
        feats = [c for c in df.columns if c not in ("capture", "label_type", "value", "extra", "in_room")]
        for name, (sub, y, kind) in targets(df).items():
            sub = sub.reset_index(drop=True); y = pd.Series(np.asarray(y))       # features and labels row-aligned
            r = evaluate(name, sub[feats], y, sub.capture.values, kind) if len(sub) else {"skipped": "no labels yet"}
            report["results"][name] = r; print("%-17s %s" % (name, json.dumps(r)))
        if a.cnn: report["results"]["cnn_presence"] = r = cnn_presence(df); print("%-17s %s" % ("cnn_presence", json.dumps(r)))
    os.makedirs(os.path.join(HERE, "reports"), exist_ok=True)
    out = os.path.join(HERE, "reports", "report_%s.json" % time.strftime("%Y%m%d_%H%M%S"))
    json.dump(report, open(out, "w"), indent=1); print("report:", out)


if __name__ == "__main__":
    main()
