#!/usr/bin/env python3
"""Rad fast-capture report: reads laser_fast / laser_fast_raw events from ~/radar_log/events_*.log.

  python3 ~/laser_fast_report.py            # today's captures as a table
  python3 ~/laser_fast_report.py --all      # every day on disk
  python3 ~/laser_fast_report.py --last 5   # only the newest N
  python3 ~/laser_fast_report.py --pulses   # also print each capture's pulse times (first 60)

Raw captures ("laser fast 400 raw") are rebuilt from their laser_fast_raw chunks into
~/radar_data/laser_fast/<utc>_<why>.csv (t_us,counts,volts) for plotting.
"""
import glob, json, os, sys

LOG = os.path.expanduser("~/radar_log")
OUT = os.path.expanduser("~/radar_data/laser_fast")


def events(files):
    seen = set()                       # the bridge logs a Rad event once per path (serial and UDP): keep one copy
    for fn in files:
        with open(fn, errors="replace") as f:
            for line in f:
                i = line.find("{")
                if i < 0 or "laser_fast" not in line: continue
                try: o = json.loads(line[i:])
                except ValueError: continue
                if not str(o.get("event", "")).startswith("laser_fast"): continue
                k = json.dumps(o, sort_keys=True)
                if k in seen: continue
                seen.add(k); yield line[:i].strip(), o


def main():
    a = sys.argv[1:]
    pat = "events_*.log" if "--all" in a else "events_%s.log" % __import__("time").strftime("%Y%m%d")
    files = sorted(glob.glob(os.path.join(LOG, pat)))
    if not files: print("no event logs match", os.path.join(LOG, pat)); return
    caps, raw = [], {}
    for utc, o in events(files):
        if o["event"] == "laser_fast": caps.append((utc, o))
        else:
            seq = int(o.get("seq", 0))                       # chunks of one capture: seq 0..of-1, a new capture restarts at 0
            if seq == 0 or not raw: raw[len(raw)] = {"utc": utc, "meta": o, "chunks": {}}
            raw[len(raw) - 1]["chunks"][seq] = o.get("c", [])
    if "--last" in a: caps = caps[-int(a[a.index("--last") + 1]):]
    if not caps: print("no laser_fast captures in", ", ".join(os.path.basename(f) for f in files)); return
    hdr = "%-20s %-6s %6s %6s %6s %5s %8s %6s %5s %7s %6s %5s  %s" % (
        "utc", "why", "kHz", "base", "noise", "puls", "prf_hz", "cv", "brst", "brst_hz", "w_us", "duty", "verdict")
    print(hdr); print("-" * len(hdr))
    for utc, o in caps:
        f = lambda k, fmt="%s": (fmt % o[k]) if o.get(k) is not None else "-"
        print("%-20s %-6s %6s %6s %6s %5s %8s %6s %5s %7s %6s %5s  %s" % (
            utc[-19:], str(o.get("why", ""))[:6], f("rate_khz", "%.1f"), f("base_v", "%.2f"), f("noise_mv", "%.0f"),
            f("pulses"), f("prf_hz", "%.1f"), f("iv_cv", "%.2f"), f("bursts"), f("burst_hz", "%.1f"),
            f("width_med_us", "%.0f"), f("duty", "%.2f"), o.get("verdict", "")))
        if "--pulses" in a and o.get("pulse_t_us"): print("    pulses_us:", o["pulse_t_us"])
    if raw:
        os.makedirs(OUT, exist_ok=True)
        for key, r in raw.items():
            m = r["meta"]; us = float(m.get("us_per_sample") or 0); vpc = float(m.get("v_per_count") or 0)
            vals = [v for c in sorted(r["chunks"]) for v in r["chunks"][c]]
            fn = os.path.join(OUT, "%s_%d.csv" % (r["utc"].replace(":", "").replace(" ", "_")[-17:], key))
            with open(fn, "w") as w:
                w.write("t_us,counts,volts\n")
                for i, v in enumerate(vals): w.write("%.1f,%d,%.4f\n" % (i * us, v, v * vpc))
            print("raw capture -> %s (%d samples, %d/%s chunks)" % (fn, len(vals), len(r["chunks"]), m.get("of", "?")))


if __name__ == "__main__":
    main()
