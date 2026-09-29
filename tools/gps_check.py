#!/usr/bin/env python3
"""gps_check - a verification pass on the UNO Q's GPS module and compass, from deckworker's /sensors.

Samples every PERIOD s for the given minutes, keeps every sample in a CSV, and reports:
  lock       share of samples with a fix, time to first fix, how many times the fix was lost, longest gap
  sky        satellites used / heard, strongest signal (C/N0 dB-Hz), satellites whose elevation the receiver does not know
             (-91 in NAV-SAT: no almanac yet = a cold start)
  position   (fixed samples only) spread around the mean: 50 % / 95 % radius in metres, altitude spread
  direction  course over ground (only meaningful while moving > ~1 m/s)
  compass    heading mean and scatter while the deck sits still, |B| (field magnitude, should stay constant when turned), tilt
             from the Modulino accelerometer. With --turn: the heading range covered while the deck is turned a full circle,
             and the hard-iron centre found from the magnetometer min/max (the calibration offsets).

  python3 gps_check.py [minutes] [--url http://100.124.191.33:8090/sensors] [--csv gps_check.csv] [--turn]
"""
import argparse, csv, json, math, statistics as st, sys, time, urllib.request


def get(url):
    with urllib.request.urlopen(url, timeout=4) as r: return json.load(r)


def circ_mean_std(deg):
    """mean direction and circular standard deviation (degrees) - headings wrap at 360"""
    s = sum(math.sin(math.radians(d)) for d in deg) / len(deg); c = sum(math.cos(math.radians(d)) for d in deg) / len(deg)
    r = min(1.0, math.hypot(s, c))
    return (math.degrees(math.atan2(s, c)) % 360, math.degrees(math.sqrt(-2 * math.log(r))) if r > 0 else 180.0)


def pct(xs, p):
    xs = sorted(xs); return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("minutes", nargs="?", type=float, default=10)
    ap.add_argument("--url", default="http://100.124.191.33:8090/sensors"); ap.add_argument("--csv", default="gps_check.csv")
    ap.add_argument("--period", type=float, default=2.0); ap.add_argument("--turn", action="store_true")
    a = ap.parse_args()
    rows, t_end = [], time.time() + a.minutes * 60
    keys = ["t", "ok", "fix", "sats", "visible", "best_cno", "no_elev", "lat", "lon", "alt", "knots", "course", "heading",
            "mx", "my", "mz", "pitch", "roll", "frames", "detail"]
    with open(a.csv, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys); w.writeheader()
        while time.time() < t_end:
            t0 = time.time(); row = {"t": round(t0, 1), "ok": 0}
            try:
                d = get(a.url); g = d.get("gps") or {}; m = d.get("move") or {}
                sats = (g.get("detail") or "").split("sats=")[-1].split(";")[0].split()
                row.update(ok=1, fix=g.get("fix"), sats=g.get("sats"), visible=g.get("visible"), best_cno=g.get("best_cno"),
                           no_elev=sum(1 for s in sats if s.endswith(":-91")), lat=g.get("lat"), lon=g.get("lon"), alt=g.get("alt"),
                           knots=g.get("knots"), course=g.get("course"), heading=g.get("heading"),
                           mx=(g.get("mag") or [None] * 3)[0], my=(g.get("mag") or [None] * 3)[1], mz=(g.get("mag") or [None] * 3)[2],
                           pitch=round(m.get("pitch", 0), 1) if m else None, roll=round(m.get("roll", 0), 1) if m else None,
                           frames=g.get("frames"), detail=(g.get("detail") or "")[:300])
            except Exception as e:
                row["detail"] = "error: %s" % e
            w.writerow(row); f.flush(); rows.append(row)
            time.sleep(max(0.1, a.period - (time.time() - t0)))
    report(rows, a)


def report(rows, a):
    ok = [r for r in rows if r["ok"] and r.get("fix") is not None]      # (no gps block: the sketch was being flashed)
    span = (rows[-1]["t"] - rows[0]["t"]) / 60 if len(rows) > 1 else 0
    print("GPS check: %d samples over %.1f min (%d unanswered)" % (len(rows), span, len(rows) - len(ok)))
    if not ok: return
    fixed = [r for r in ok if r["fix"] == 1]
    first = next((r["t"] for r in ok if r["fix"] == 1), None)
    losses, gap, longest, prev = 0, None, 0.0, None
    for r in ok:
        if prev == 1 and r["fix"] != 1: losses += 1
        if r["fix"] != 1: gap = gap or r["t"]
        elif gap: longest = max(longest, r["t"] - gap); gap = None
        prev = r["fix"]
    if gap: longest = max(longest, ok[-1]["t"] - gap)
    print("\nLOCK      fix in %d of %d samples (%.0f %%); first fix %s; lost %d times; longest time without a fix %.1f min"
          % (len(fixed), len(ok), 100 * len(fixed) / len(ok), "after %.0f s" % (first - ok[0]["t"]) if first else "never",
             losses, longest / 60))
    vis = [r["visible"] for r in ok if r["visible"] is not None and r["visible"] >= 0]
    cno = [r["best_cno"] for r in ok if r["best_cno"]]
    print("SKY       satellites used: median %s, max %s | heard: median %s, max %s | strongest signal: median %s, max %s dB-Hz"
          % (st.median([r["sats"] for r in ok]), max(r["sats"] for r in ok), st.median(vis) if vis else "-", max(vis) if vis else "-",
             st.median(cno) if cno else "-", max(cno) if cno else "-"))
    print("          satellites with unknown elevation (no almanac): median %s   (a fix needs >= 4 at >= ~30 dB-Hz; indoors 20-28 is typical)"
          % st.median([r["no_elev"] for r in ok]))
    print("          last constellations/satellites: %s" % ok[-1]["detail"])
    if len(fixed) >= 3:
        lat0 = st.mean(r["lat"] for r in fixed); lon0 = st.mean(r["lon"] for r in fixed)
        dist = [math.hypot((r["lat"] - lat0) * 111320, (r["lon"] - lon0) * 111320 * math.cos(math.radians(lat0))) for r in fixed]
        print("POSITION  mean %.6f, %.6f | spread: 50 %% within %.1f m, 95 %% within %.1f m | altitude %.0f m +- %.0f"
              % (lat0, lon0, pct(dist, 50), pct(dist, 95), st.mean(r["alt"] for r in fixed), st.pstdev([r["alt"] for r in fixed])))
        moving = [r for r in fixed if (r["knots"] or 0) > 2]
        print("DIRECTION course over ground: %s" % ("%d samples moving > 2 kn, last course %.0f deg" % (len(moving), moving[-1]["course"])
                                                   if moving else "deck not moving (course only exists while moving)"))
    else:
        print("POSITION  no fix - nothing to judge (without a fix the module reports a placeholder position, not where it is)")
    hd = [r["heading"] for r in ok if r["heading"] is not None and r["heading"] >= 0]
    if hd:
        mean, sd = circ_mean_std(hd)
        B = [math.sqrt(r["mx"] ** 2 + r["my"] ** 2 + r["mz"] ** 2) for r in ok if r["mx"] is not None]
        print("COMPASS   heading mean %.1f deg, scatter %.1f deg (range %.0f-%.0f) | |B| %.0f +- %.0f counts | tilt pitch %.1f roll %.1f"
              % (mean, sd, min(hd), max(hd), st.mean(B), st.pstdev(B), st.mean(r["pitch"] or 0 for r in ok), st.mean(r["roll"] or 0 for r in ok)))
        if a.turn:
            xs, ys, zs = [r["mx"] for r in ok], [r["my"] for r in ok], [r["mz"] for r in ok]
            cx, cy, cz = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2, (max(zs) + min(zs)) / 2
            covered = len({int(h // 30) for h in hd})
            print("          turn: headings seen in %d of 12 30-degree sectors | hard-iron centre (offsets) x %.0f y %.0f z %.0f"
                  " | x span %.0f, y span %.0f (equal spans = no soft-iron distortion)"
                  % (covered, cx, cy, cz, max(xs) - min(xs), max(ys) - min(ys)))


if __name__ == "__main__":
    main()
