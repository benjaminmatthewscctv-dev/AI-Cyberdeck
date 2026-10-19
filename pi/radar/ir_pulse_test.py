#!/usr/bin/env python3
"""IR pulse test: the GIGA's D10 IR LED array plays known pulse patterns, Rad captures each one, and the verdict is graded.

  python3 ~/ir_pulse_test.py              # every pattern once
  python3 ~/ir_pulse_test.py --reps 3     # three captures per pattern
  python3 ~/ir_pulse_test.py --only gun   # patterns whose name contains "gun"

Point the IR array at Rad's laser lens (start ~30 cm away). For the daylight test run it in shade first, then in
direct sun with the sun on the lens: the "off" rows must stay "no pulse train" and the pattern rows must keep
their verdicts. Results print as a table and append to ~/radar_data/ir_pulse_tests.csv.

Needs the cyberdeck app (:8130, POST /irpulse -> GIGA 0.36) and the radar bridge (:8097, POST /rad/cmd, GET /events).
"""
import json, os, sys, time, urllib.request

DECK, BRIDGE = "http://127.0.0.1:8130", "http://127.0.0.1:8097"
OUT = os.path.expanduser("~/radar_data/ir_pulse_tests.csv")

# name, hz, width_us, burst_hz, burst_on_ms, the verdict word expected
PATTERNS = [
    ("off (ambient control)",      0,    0,  0, 0, "no pulse"),
    ("gun 300 Hz, 50 us",        300,   50,  0, 0, "gun"),
    ("gun 300 Hz, 30 us",        300,   30,  0, 0, "gun"),
    ("gun 300 Hz, 20 us",        300,   20,  0, 0, "gun"),
    ("gun 300 Hz, 10 us",        300,   10,  0, 0, "gun"),        # shorter than one sample: shows the detection limit
    ("gun 1000 Hz, 30 us",      1000,   30,  0, 0, "gun"),
    ("gun 130 Hz, 30 us",        130,   30,  0, 0, "gun"),        # mains rate but laser-short: must NOT read as a lamp
    ("lamp 120 Hz, 3 ms",        120, 3000,  0, 0, "mains"),
    ("LED PWM 1 kHz, 40 %",     1000,  400,  0, 0, "LED/PWM"),
    ("scanner 5 kHz in 3 ms bursts @ 10 Hz", 5000, 20, 10, 3, "bursts"),
    ("scanner one pass @ 10 Hz, 200 us", 10, 200, 0, 0, "one pass"),
]


def call(url, body=None, timeout=6):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.loads(r.read().decode() or "{}")


def asked_events():
    return [e for e in call(BRIDGE + "/events").get("events", []) if e.get("event") == "laser_fast" and e.get("why") == "asked"]


def capture():
    seen = {json.dumps(e, sort_keys=True) for e in asked_events()}
    call(BRIDGE + "/rad/cmd", {"cmd": "laser fast 400"})
    for _ in range(16):
        time.sleep(0.5)
        new = [e for e in asked_events() if json.dumps(e, sort_keys=True) not in seen]
        if new: return new[-1]
    return None


def main():
    a = sys.argv[1:]
    reps = int(a[a.index("--reps") + 1]) if "--reps" in a else 1
    only = a[a.index("--only") + 1].lower() if "--only" in a else ""
    pats = [p for p in PATTERNS if only in p[0].lower()]
    new_file = not os.path.exists(OUT); os.makedirs(os.path.dirname(OUT), exist_ok=True)
    rows, passed = [], 0
    print("%-38s %-4s %6s %6s %-4s %5s %7s %5s %5s %6s  %s" % ("pattern", "ok", "base", "peak", "pol", "puls", "prf_hz", "cv", "duty", "w_us", "verdict"))
    try:
        for name, hz, w, bhz, bon, want in pats:
            for r in range(reps):
                call(DECK + "/irpulse", {"hz": hz, "width_us": w or 20, "seconds": 8, "burst_hz": bhz, "burst_on_ms": bon})
                time.sleep(1.0)
                e = capture() or {}
                v = e.get("verdict", "no answer from Rad"); ok = want.lower() in v.lower(); passed += ok
                print("%-38s %-4s %6s %6s %-4s %5s %7s %5s %5s %6s  %s" % (name[:38], "PASS" if ok else "FAIL", e.get("base_v", "-"),
                      e.get("max_v" if e.get("pol") == "up" else "min_v", "-"), e.get("pol", "-"), e.get("pulses", "-"),
                      e.get("prf_hz", "-"), e.get("iv_cv", "-"), e.get("duty", "-"), e.get("width_med_us", "-"), v), flush=True)
                rows.append([time.strftime("%Y-%m-%dT%H:%M:%S"), name, hz, w, bhz, bon, want, ok, e.get("base_v"), e.get("noise_mv"),
                             e.get("pulses"), e.get("prf_hz"), e.get("iv_cv"), e.get("duty"), e.get("width_med_us"), e.get("bursts"), e.get("burst_hz"), v])
    finally:
        try: call(DECK + "/irpulse", {"hz": 0})
        except Exception as x: print("could not switch the IR array off:", x)
    with open(OUT, "a") as f:
        if new_file: f.write("utc,pattern,hz,width_us,burst_hz,burst_on_ms,expect,pass,base_v,noise_mv,pulses,prf_hz,iv_cv,duty,width_us_seen,bursts,burst_hz,verdict\n")
        for row in rows: f.write(",".join('"%s"' % c if isinstance(c, str) and "," in c else str(c) for c in row) + "\n")
    print("\n%d / %d passed; saved to %s" % (passed, len(rows), OUT))


if __name__ == "__main__":
    main()
