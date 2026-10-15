#!/usr/bin/env python3
"""radar_dataset.py - the false-alert training set: every labelled alert with its features.

  python3 radar_dataset.py [--out ~/radar_data/alerts_labelled.jsonl] [--csv]

Joins ~/radar_data/labels.jsonl (the FALSE / TRUE verdicts from the GIGA or the Pi screen, with the alert's peak frame, floor,
duration and GPS as recorded by radar_ingest.py) with the alert rows in ~/radar_log/alerts_<day>.csv around each alert's time
window (every frame the Nano emitted while the alert was on), and writes one JSON line per labelled alert:

  {"t", "verdict", "note", "band", "synth_mhz", "src", "class", "dur_s", "frames", "peak": {...the strongest frame...},
   "floor_v", "over_floor_v", "rssi_mean_v", "rssi_max_v", "pulses_max", "laser_max_v", "gps": [lat, lon, speed_kn], "hour"}

That is the input for a small classifier (false vs true by band / peak-over-floor / duration / pulses / time of day / place),
and `--llm` adds a plain sentence per alert ("At 17:29 near 34.640,-86.567 an untuned alert, peak 0.21 V over the floor for
0.5 s, was marked false") for the BIMO mind's memory or the fine-tuning set. Unlabelled alerts are not exported.
"""
import argparse, csv, glob, json, os, time

LOG = os.path.expanduser("~/radar_log"); DATA = os.path.expanduser("~/radar_data")


def alert_frames(t0, t1):
    """the alert rows logged between t0 and t1 (alerts_<day>.csv: "<iso>,<json frame>")"""
    out = []
    for fn in sorted(glob.glob(os.path.join(LOG, "alerts_*.csv"))):
        for line in open(fn, errors="ignore"):
            iso, _, js = line.strip().partition(",")
            try: t = time.mktime(time.strptime(iso[:19], "%Y-%m-%dT%H:%M:%S"))
            except ValueError: continue
            if t0 - 2 <= t <= t1 + 2:
                try: out.append(json.loads(js))
                except ValueError: pass
    return out


def row_for(lab):
    t0 = float(lab.get("alert_start") or lab["t"]); t1 = float(lab.get("alert_end") or lab["t"])
    frames = alert_frames(t0, t1); peak = lab.get("peak") or {}
    rssi = [float(f.get("rssi_v", 0)) for f in frames if "rssi_v" in f] or [float(peak.get("rssi_v", 0) or 0)]
    rmax = [float(f.get("rssi_max_v", 0)) for f in frames if "rssi_max_v" in f] or [float(peak.get("rssi_max_v", 0) or 0)]
    pulses = [int(f.get("rssi_pulses", 0) or 0) for f in frames] or [int(peak.get("rssi_pulses", 0) or 0)]
    laser = [float(f.get("laser_max_v", 0) or 0) for f in frames] or [float(peak.get("laser_max_v", 0) or 0)]
    floor = lab.get("floor_v")
    gps = lab.get("gps") or ["", "", ""]
    return {"t": lab["t"], "verdict": lab.get("verdict"), "note": lab.get("note", ""), "band": lab.get("band") or "", "synth_mhz": lab.get("synth_mhz"),
            "src": lab.get("src"), "class": lab.get("class"), "dur_s": lab.get("dur_s"), "frames": max(lab.get("frames") or 0, len(frames)), "peak": peak,
            "floor_v": floor, "over_floor_v": round(max(rmax) - float(floor), 3) if floor is not None and rmax else None,
            "rssi_mean_v": round(sum(rssi) / len(rssi), 3), "rssi_max_v": round(max(rmax), 3), "pulses_max": max(pulses), "laser_max_v": round(max(laser), 3),
            "gps": gps, "hour": time.localtime(lab["t"]).tm_hour}


def sentence(r):
    when = time.strftime("%H:%M on %a %d %b", time.localtime(r["t"])); where = ("near %s,%s" % (r["gps"][0], r["gps"][1])) if r["gps"] and r["gps"][0] else "with no GPS fix"
    band = r["band"] if r["band"] and r["band"] != "untuned" else "an untuned RF"
    over = (" peaking %.2f V over the quiet floor" % r["over_floor_v"]) if r["over_floor_v"] is not None else ""
    return "At %s %s, a %s %s alert%s for %s s (%s pulses) was marked %s%s." % (when, where, band, r["class"] or "radar", over, r["dur_s"], r["pulses_max"], r["verdict"].upper(), (": " + r["note"]) if r["note"] else "")


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=os.path.join(DATA, "alerts_labelled.jsonl")); ap.add_argument("--csv", action="store_true"); ap.add_argument("--llm", action="store_true")
    a = ap.parse_args(); labels_path = os.path.join(DATA, "labels.jsonl")
    if not os.path.exists(labels_path): print("no labels yet (press FALSE on the deck after a bogus alert, or POST /label on the bridge)"); return
    rows = [row_for(json.loads(l)) for l in open(labels_path) if l.strip()]
    with open(a.out, "w") as f:
        for r in rows: f.write(json.dumps(r) + "\n")
    print("%d labelled alerts -> %s (%d false, %d true)" % (len(rows), a.out, sum(r["verdict"] == "false" for r in rows), sum(r["verdict"] == "true" for r in rows)))
    if a.csv:
        p = a.out.rsplit(".", 1)[0] + ".csv"; cols = ["t", "verdict", "band", "synth_mhz", "src", "class", "dur_s", "frames", "floor_v", "over_floor_v", "rssi_mean_v", "rssi_max_v", "pulses_max", "laser_max_v", "hour", "note"]
        with open(p, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore"); w.writeheader(); [w.writerow(r) for r in rows]
        print("csv ->", p)
    if a.llm:
        p = a.out.rsplit(".", 1)[0] + "_sentences.jsonl"
        with open(p, "w") as f:
            for r in rows: f.write(json.dumps({"t": r["t"], "verdict": r["verdict"], "text": sentence(r)}) + "\n")
        print("sentences for the mind ->", p)


if __name__ == "__main__": main()
