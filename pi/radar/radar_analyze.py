#!/usr/bin/env python3
"""radar_analyze.py - every alert Rad ever logged, with everything the logs can say about it.

  python3 radar_analyze.py [--out ~/radar_data/encounters.jsonl] [--report ~/radar_data/encounters.md]

Reads ~/radar_log/events_*.log (alert_start / alert_end) and alerts_*.csv (every frame while an alert was on), joins them into
ENCOUNTERS, and adds the GPS fix nearest in time from ~/gps_log/roadscout_*.csv when there is one. Per encounter:
  start, end, dur_s, band (as Rad named it - "untuned" until its slots are tied to bands, see BANDS.md), synth_mhz, src (rssi /
  laser), class (radar / pulsed / laser), frames, rssi_max_v, rssi_mean_v, floor_v (quiet level before the alert), over_floor_v,
  pulses_max, laser_max_v, lat, lon, speed_kn, hour, weekday, sim (a simulated alert), and a GUESS:
  likely = "false" when it was short and weak and the deck was parked (the profile of a door opener, a passing car's blind-spot
  radar, or noise), "watch" when strong or long while moving, else "unknown". Frequency and direction are NOT invented: a single
  antenna gives no bearing, and an untuned slot gives no frequency - those come from the band calibration, not from the log.
The JSONL is the pre-labelling set (the FALSE button and labels.jsonl override the guess), the report is for reading.
"""
import argparse, collections, glob, json, os, time

LOG = os.path.expanduser("~/radar_log"); DATA = os.path.expanduser("~/radar_data"); GPSD = os.path.expanduser("~/gps_log")


def iso_t(s):
    try: return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError: return None


def load_events():
    ev = []
    for fn in sorted(glob.glob(os.path.join(LOG, "events_*.log"))):
        for line in open(fn, errors="ignore"):
            iso, _, js = line.strip().partition(" ")
            t = iso_t(iso)
            try: o = json.loads(js)
            except ValueError: continue
            if t and "event" in o: ev.append((t, o))
    return ev


def load_alert_frames():
    fr = []
    for fn in sorted(glob.glob(os.path.join(LOG, "alerts_*.csv"))):
        for line in open(fn, errors="ignore"):
            iso, _, js = line.strip().partition(",")
            t = iso_t(iso)
            try: o = json.loads(js)
            except ValueError: continue
            if t: fr.append((t, o))
    return fr


def load_status_floor():
    """status_<day>.log: '<iso> lock=1 rssi=1.093 band=untuned ...' every 15 s while quiet -> (t, rssi)"""
    out = []
    for fn in sorted(glob.glob(os.path.join(LOG, "status_*.log"))):
        for line in open(fn, errors="ignore"):
            iso = line[:19]; t = iso_t(iso)
            if not t: continue
            for part in line.split():
                if part.startswith("rssi="):
                    try: out.append((t, float(part[5:])))
                    except ValueError: pass
    return out


def load_gps():
    pts = []
    for fn in sorted(glob.glob(os.path.join(GPSD, "roadscout_*.csv"))):
        for line in open(fn, errors="ignore"):
            p = line.strip().split(",")
            if len(p) >= 8 and p[4] and p[5] and p[1] not in ("ERR", "0", "utc"):
                t = iso_t(p[0])
                if t:
                    try: lat, lon = float(p[4]), float(p[5])
                    except ValueError: continue
                    if abs(lat) < 1 or abs(lon) < 1 or abs(lat) > 90 or abs(lon) > 180: continue    # a corrupt row (seen: lat 0.07, lon +86.6) must not place an alert
                    pts.append((t, lat, lon, float(p[7] or 0)))
    return pts


def nearest(points, t, window):
    best = None
    for p in points:
        d = abs(p[0] - t)
        if d <= window and (best is None or d < abs(best[0] - t)): best = p
    return best


def encounters():
    ev = load_events(); frames = load_alert_frames(); floor = load_status_floor(); gps = load_gps(); out = []
    open_t = None; open_o = None
    for t, o in ev:
        if o["event"] == "alert_start": open_t, open_o = t, o
        elif o["event"] == "alert_end" and open_t is not None:
            fr = [f for ft, f in frames if open_t - 2 <= ft <= t + 2]
            rssi = [float(f.get("rssi_v", 0) or 0) for f in fr]; rmax = [float(f.get("rssi_max_v", 0) or 0) for f in fr]
            pulses = [int(f.get("rssi_pulses", 0) or 0) for f in fr]; laser = [float(f.get("laser_max_v", 0) or 0) for f in fr]
            before = [v for ft, v in floor if open_t - 600 <= ft < open_t]
            fl = sum(before) / len(before) if before else None
            g = nearest(gps, open_t, 120)
            e = {"start": open_t, "end": t, "start_iso": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(open_t)), "dur_s": round(t - open_t, 1),
                 "band": o.get("band") or open_o.get("band") or "", "synth_mhz": next((f.get("synth") for f in fr if f.get("synth") is not None), None),
                 "src": o.get("src") or open_o.get("src") or "", "class": open_o.get("class") or "", "frames": len(fr),
                 "rssi_max_v": round(max(rmax), 3) if rmax else float(o.get("peak_v") or 0), "rssi_mean_v": round(sum(rssi) / len(rssi), 3) if rssi else None,
                 "floor_v": round(fl, 3) if fl is not None else None, "pulses_max": max(pulses) if pulses else None, "laser_max_v": round(max(laser), 3) if laser else None,
                 "lat": g[1] if g else None, "lon": g[2] if g else None, "speed_kn": g[3] if g else None,
                 "hour": time.localtime(open_t).tm_hour, "weekday": time.strftime("%a", time.localtime(open_t)), "sim": any(f.get("sim") for f in fr)}
            e["over_floor_v"] = round(e["rssi_max_v"] - fl, 3) if fl is not None else None
            moving = (g[3] or 0) > 3 if g else None
            if e["sim"]: e["likely"] = "simulated"
            elif e["src"] == "lidar": e["likely"] = "lidar"
            elif e["src"] == "laser": e["likely"] = "watch"
            elif e["dur_s"] < 1.5 and (e["over_floor_v"] is None or e["over_floor_v"] < 0.35) and not moving: e["likely"] = "false"
            elif e["dur_s"] >= 3 or (e["over_floor_v"] or 0) >= 0.8 or moving: e["likely"] = "watch"
            else: e["likely"] = "unknown"
            out.append(e); open_t = open_o = None
    return out


def report(encs):
    by = collections.Counter(e["likely"] for e in encs); bands = collections.Counter(e["band"] or "?" for e in encs); hours = collections.Counter(e["hour"] for e in encs)
    L = ["# Rad encounters", "", "%d encounters from the logs (%d simulated excluded from the counts below)." % (len(encs), by.get("simulated", 0)), "",
         "| likely | count |", "|---|---|"] + ["| %s | %d |" % (k, v) for k, v in by.most_common()] + ["", "| band (as Rad named it) | count |", "|---|---|"] + \
        ["| %s | %d |" % (k, v) for k, v in bands.most_common()] + ["", "Busiest hours: " + ", ".join("%02d:00 (%d)" % (h, n) for h, n in hours.most_common(5)), "",
         "What the logs give per encounter: duration, peak and mean RSSI, the quiet floor before it, peak over floor, pulse count, laser level, the deck's position and speed",
         "when a GPS log covered it, time of day. What they cannot give: frequency (every alert so far is on an untuned slot - see BANDS.md for the calibration) and",
         "direction (one antenna). The 'likely' column is a rule of thumb for pre-sorting; the FALSE button's labels are the ground truth.", "",
         "| when | dur s | band | class | peak V | over floor | pulses | speed kn | likely |", "|---|---|---|---|---|---|---|---|---|"]
    for e in sorted(encs, key=lambda x: -x["start"])[:40]:
        L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (e["start_iso"], e["dur_s"], e["band"] or "?", e["class"], e["rssi_max_v"], e["over_floor_v"], e["pulses_max"], e["speed_kn"] if e["speed_kn"] is not None else "-", e["likely"]))
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default=os.path.join(DATA, "encounters.jsonl")); ap.add_argument("--report", default=os.path.join(DATA, "encounters.md"))
    a = ap.parse_args(); encs = encounters(); os.makedirs(DATA, exist_ok=True)
    with open(a.out, "w") as f:
        for e in encs: f.write(json.dumps(e) + "\n")
    open(a.report, "w").write(report(encs))
    c = collections.Counter(e["likely"] for e in encs)
    print("%d encounters -> %s and %s | %s" % (len(encs), a.out, a.report, dict(c)))


if __name__ == "__main__": main()
