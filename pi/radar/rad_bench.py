#!/usr/bin/env python3
"""Rad bench helper: labelled synth sweeps through the bridge, saved and compared step by step.

  python3 ~/rad_bench.py cmd "bias 50"                 send any Rad command, print Rad's events for 3 s
  python3 ~/rad_bench.py sweep <label> [a b step]      sweep (default 900 1400 5 MHz), save ~/radar_data/bench/<label>.jsonl
  python3 ~/rad_bench.py compare <label A> <label B>   step-by-step difference B - A, the steps that stand out
  python3 ~/rad_bench.py list                          saved sweeps
  python3 ~/rad_bench.py ladder [step%] [a b step]     BIAS ladder: `bias` duty 0..100 (D6 -> 1k -> BIAS pad, 10 uF to GND),
                                                       at each duty: bias read + a sweep, compared with base_nobias_a; ends at `bias off`
  python3 ~/rad_bench.py pintest [label]               Rad's pin test (fw +pintest): every wired line at idle, then each control
                                                       line worked in turn; table + what moved; saved to ~/radar_data/bench/

Every sweep also records Rad's diag (bias duty, shift, lock) at the start so a file says what state it was taken in.
"""
import json, os, statistics, sys, time, urllib.request

BRIDGE = "http://127.0.0.1:8097"
LOG = os.path.expanduser("~/radar_log")
OUT = os.path.expanduser("~/radar_data/bench")


def post(cmd):
    r = urllib.request.Request(BRIDGE + "/rad/cmd", data=json.dumps({"cmd": cmd}).encode(), headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=8).read() or b"{}")


def diag():
    post("diag"); time.sleep(2.5)
    return json.loads(urllib.request.urlopen(BRIDGE + "/diag", timeout=8).read()).get("diag", {})


def log_tail_from(pos):
    fn = os.path.join(LOG, "events_%s.log" % time.strftime("%Y%m%d"))
    if not os.path.exists(fn): return [], pos
    with open(fn, errors="replace") as f:
        f.seek(pos); data = f.read(); pos = f.tell()
    out, seen = [], set()
    for line in data.splitlines():
        i = line.find("{")
        if i < 0: continue
        try: o = json.loads(line[i:])
        except ValueError: continue
        k = json.dumps(o, sort_keys=True)
        if k in seen: continue                      # the bridge logs each Rad event twice (serial + UDP)
        seen.add(k); out.append(o)
    return out, pos


def log_pos():
    fn = os.path.join(LOG, "events_%s.log" % time.strftime("%Y%m%d"))
    return os.path.getsize(fn) if os.path.exists(fn) else 0


def sweep(label, a=900, b=1400, step=5):
    os.makedirs(OUT, exist_ok=True)
    g = diag()
    state = {k: g.get(k) for k in ("fw", "bias_duty", "shift", "lock", "park_mhz", "laser_en")}
    pos = log_pos(); post("sweep %g %g %g" % (a, b, step))
    rows, done, t0 = {}, None, time.time()
    while time.time() - t0 < 30 + (b - a) / step * 0.5 and not done:
        time.sleep(1)
        evs, pos = log_tail_from(pos)
        for o in evs:
            if o.get("event") == "sweep": rows[int(o["mhz"])] = o
            elif o.get("event") == "sweep_done": done = o
    fn = os.path.join(OUT, label + ".jsonl")
    with open(fn, "w") as f:
        f.write(json.dumps({"label": label, "utc": time.strftime("%Y-%m-%dT%H:%M:%S"), "state": state, "done": done}) + "\n")
        for m in sorted(rows): f.write(json.dumps(rows[m]) + "\n")
    pk = [r["peak"] for r in rows.values()]; mn = [r["rssi"] for r in rows.values()]
    unl = sum(1 for r in rows.values() if not r.get("lock"))
    print("%s: %d steps %g-%g MHz, state %s" % (label, len(rows), a, b, state))
    if pk:
        print("  mean rssi %.3f V, peak median %.3f V, max %.3f V at %d MHz, unlocked steps %d" % (
            statistics.mean(mn), statistics.median(pk), max(pk), max(rows, key=lambda m: rows[m]["peak"]), unl))
    if not done: print("  (no sweep_done seen: partial)")
    print("  saved", fn)


def load(label):
    with open(os.path.join(OUT, label + ".jsonl")) as f:
        head = json.loads(f.readline()); rows = {int(json.loads(l)["mhz"]): json.loads(l) for l in f if l.strip()}
    return head, rows


def compare(la, lb):
    ha, ra = load(la); hb, rb = load(lb)
    common = sorted(set(ra) & set(rb))
    d = [(m, rb[m]["peak"] - ra[m]["peak"], rb[m]["rssi"] - ra[m]["rssi"]) for m in common]
    if not d: print("no common steps"); return
    dp = [x[1] for x in d]; dm = [x[2] for x in d]
    print("%s %s\n -> %s %s" % (la, ha["state"], lb, hb["state"]))
    print("%d common steps: mean rssi change %+.3f V, peak change median %+.3f V (5-95 %%: %+.3f .. %+.3f)" % (
        len(d), statistics.mean(dm), statistics.median(dp), sorted(dp)[len(dp) // 20], sorted(dp)[-1 - len(dp) // 20]))
    sd = statistics.pstdev(dp) or 1e-6; med = statistics.median(dp)
    hits = [x for x in d if abs(x[1] - med) > 4 * sd and abs(x[1] - med) > 0.1]
    print("steps that stand out (> 4 sd and > 0.1 V):", [(m, round(p, 3)) for m, p, _ in hits[:25]] or "none")


def pintest(label="pintest"):
    os.makedirs(OUT, exist_ok=True); pos = log_pos(); post("pintest"); steps, done, t0 = [], False, time.time()
    while time.time() - t0 < 30 and not done:
        time.sleep(1)
        evs, pos = log_tail_from(pos)
        for o in evs:
            if o.get("event") == "pintest" and not any(x.get("step") == o.get("step") for x in steps): steps.append(o)
            elif o.get("event") == "pintest_done": done = True
    if not steps: print("no pintest events: is Rad on firmware +pintest and reachable?"); return
    keys = ["rssi", "af", "vtune", "laser", "bias_v", "ld", "lock"]
    idle = steps[0]
    print("idle pads: PWM_BIAS %s V, SHIFT %s V, SDATA idle %s, edges %s, high %s %%" % (
        idle.get("pwm_bias_pad"), idle.get("shift_pad"), idle.get("sdata_idle"), idle.get("sdata_edges"), idle.get("sdata_high_pct")))
    print("%-16s" % "step" + "".join("%8s" % k for k in keys) + "   moved vs idle (> 0.05 V or a flag)")
    for o in steps:
        moved = [k for k in keys[:5] if o.get(k) is not None and abs(o[k] - idle.get(k, 0)) > 0.05] + [k for k in keys[5:] if o.get(k) != idle.get(k)]
        print("%-16s" % o["step"] + "".join("%8s" % o.get(k, "-") for k in keys) + "   " + (", ".join(moved) or "-") + ("   " + o["why"] if o.get("why") else ""))
    fn = os.path.join(OUT, "%s_%s.jsonl" % (label, time.strftime("%Y%m%d_%H%M%S")))
    with open(fn, "w") as f:
        for o in steps: f.write(json.dumps(o) + chr(10))
    print("saved", fn, "" if done else "(no pintest_done seen: partial)")


def ladder(stepp=10, a=900, b=1400, st=10):
    res = []
    try:
        for d in range(0, 101, int(stepp)):
            post("bias %d" % d); time.sleep(1.5)
            pos = log_pos(); post("bias read"); time.sleep(2)
            bv = [o.get("bias_v") for o in log_tail_from(pos)[0] if o.get("event") == "bias"]
            lab = "ladder_%03d" % d; sweep(lab, a, b, st)
            h, rows = load(lab); pk = [r["peak"] for r in rows.values()]; mn = [r["rssi"] for r in rows.values()]
            res.append((d, bv[-1] if bv else None, statistics.mean(mn) if mn else None, max(pk) if pk else None,
                        max(rows, key=lambda m: rows[m]["peak"]) if rows else None))
    finally:
        post("bias off")
    print(); print("duty  bias_v   mean_rssi  max_peak  at_MHz")
    for d, bv, mr, mp, mm in res: print("%4d  %6s   %8.3f  %8.3f  %6s" % (d, bv, mr or 0, mp or 0, mm))
    print("compare any step with:  python3 ~/rad_bench.py compare base_nobias_a ladder_050")


def main():
    a = sys.argv[1:]
    if not a: print(__doc__); return
    if a[0] == "cmd":
        pos = log_pos(); print(post(" ".join(a[1:]))); time.sleep(3)
        for o in log_tail_from(pos)[0]:
            if o.get("event") not in ("sweep",) and "t" not in o: print(o)
    elif a[0] == "sweep": sweep(a[1], *(float(x) for x in a[2:5]))
    elif a[0] == "compare": compare(a[1], a[2])
    elif a[0] == "pintest": pintest(*a[1:2])
    elif a[0] == "ladder": ladder(*(float(x) for x in a[1:5]))
    elif a[0] == "list":
        for fn in (sorted(f for f in os.listdir(OUT) if not f.startswith('pintest')) if os.path.isdir(OUT) else []):
            with open(os.path.join(OUT, fn)) as f: h = json.loads(f.readline())
            print("%-28s %s %s" % (fn[:-6], h["utc"], h["state"]))
    else: print(__doc__)


if __name__ == "__main__":
    main()
