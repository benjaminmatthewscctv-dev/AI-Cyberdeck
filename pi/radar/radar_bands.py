#!/usr/bin/env python3
"""radar_bands.py - what band each logged alert most likely was, from the evidence the deck has, with the reasoning spelled out.

  python3 radar_bands.py [--in ~/radar_data/encounters.jsonl] [--out ~/radar_data/encounters_bands.jsonl] [--report ~/radar_data/bands.md]

Rad's slots are still untuned (2026-10-16: the tuned path does not respond to the LO at all - alerts come through the detector's
broadband pickup, proven with a 24 GHz source), so no alert carries a frequency. What the log DOES carry is enough for a
reasoned guess, the way a human reads a detector: WHERE it happened (the same spot again and again is a fixed source), WHETHER the
deck was moving, HOW LONG it lasted, HOW STRONG it was over the quiet floor, and whether the signal was PULSED (automotive radar
on nearby cars is FMCW/pulsed; door openers, traffic sensors and police guns are continuous).

Guesses (band, kind) and the public facts behind them (BANDS.md):
  K fixed      a continuous source seen 3+ times at one place, deck parked or slow: an automatic door, a traffic/speed sign,
               a parking-lot sensor. Almost always 24 GHz K band in the US today (X-band openers are rare). False for the drive.
  K automotive short (< 2.5 s), pulsed, while moving: blind-spot / adaptive-cruise radar on a passing car (24 GHz K). False.
  K/Ka police  continuous, 3 s or longer or strong (>= 0.6 V over floor) while moving, not at a known fixed site: the profile
               of a police gun. K and Ka cannot be told apart without a tuned slot; Ka is the likelier for a modern gun.
  weak/noise   under 1.5 s, under 0.3 V over floor, no pulses: threshold chatter. False.
  laser        the laser (gun) path - a short low-duty 905 nm pulse train (a police lidar gun).
  lidar        the lidar-source path - a sustained strong 905 nm flood (a scanner or another vehicle's lidar, not a gun).
  unknown      nothing above fits.
A human label (labels.jsonl, the FALSE button) always overrides the guess, and the output keeps both for training.
"""
import argparse, collections, json, math, os

DATA = os.path.expanduser("~/radar_data")
SITE_M = 120.0
LASER2_FIX = "2026-10-16 18:14"          # laser alerts before this came from the level rule that fired on light (BANDS.md, laser2)


def haversine_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2); dp = p2 - p1; dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(math.sqrt(a))


def load(path):
    try: return [json.loads(l) for l in open(path) if l.strip()]
    except OSError: return []


def sites(encs):
    """greedy clustering of the encounters that have a position: site ids by proximity (SITE_M)"""
    centers = []
    for e in encs:
        if e.get("lat") is None or e.get("lon") is None: e["site"] = None; continue
        for i, c in enumerate(centers):
            if haversine_m(e["lat"], e["lon"], c[0], c[1]) <= SITE_M: e["site"] = i; c[2] += 1; break
        else: centers.append([e["lat"], e["lon"], 1]); e["site"] = len(centers) - 1
    return centers


def guess(e, site_n, site_days, site_parked_share):
    moving = (e.get("speed_kn") or 0) > 3
    dur = float(e.get("dur_s") or 0); over = e.get("over_floor_v"); over = float(over) if over is not None else None
    pulsed = (e.get("pulses_max") or 0) > 5
    if e.get("sim"): return "simulated", "sim", "a simulated alert (sim command)"
    if e.get("src") == "lidar":
        return "905nm", "lidar scanner", "the lidar-source path alerted: a sustained strong 905 nm flood (a scanner, or another vehicle's lidar), not a police gun"
    if e.get("src") == "laser":
        if e.get("start_iso", "") < LASER2_FIX: return "laser", "laser (old light rule, false)", "before the 2026-10-16 laser rule fix the diode fired on room light and sunlight; not a lidar gun"
        return "laser", "laser", "the laser path alerted (pulse rule)"
    if dur >= 600: return "K", "bench source", "a continuous signal for %.0f minutes: a source sitting next to Rad (the 24 GHz test sensor), not the road" % (dur / 60)
    if site_n >= 3 and site_days >= 2 and site_parked_share >= 0.6 and not pulsed:
        return "K", "fixed source", "seen %d times over %d days at this spot with the deck parked/slow and a continuous signal: a door opener, traffic sensor or speed sign" % (site_n, site_days)
    if moving and dur < 2.5 and pulsed:
        return "K", "automotive radar", "short (%.1f s), pulsed, while moving: blind-spot or adaptive-cruise radar on a passing car" % dur
    if dur < 1.5 and (over is None or over < 0.3) and not pulsed:
        return "none", "noise", "under 1.5 s and under 0.3 V over the floor: threshold chatter"
    if moving and not pulsed and (dur >= 3 or (over is not None and over >= 0.6)):
        return "K/Ka", "police radar candidate", "continuous, %s while moving and not at a known fixed site: the profile of a radar gun (K or Ka; the slot is untuned)" % ("%.1f s long" % dur if dur >= 3 else "%.2f V over the floor" % over)
    if not moving and site_n >= 2 and not pulsed:
        return "K", "fixed source (likely)", "repeat at one spot while parked, continuous; too few visits to be sure"
    if pulsed: return "K", "automotive radar (likely)", "pulsed signal; most pulsed 24 GHz sources are vehicle radars"
    return "unknown", "unknown", "nothing in the log singles out a source"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=os.path.join(DATA, "encounters.jsonl")); ap.add_argument("--labels", default=os.path.join(DATA, "labels.jsonl"))
    ap.add_argument("--out", default=os.path.join(DATA, "encounters_bands.jsonl")); ap.add_argument("--report", default=os.path.join(DATA, "bands.md"))
    a = ap.parse_args()
    encs = load(a.inp); labels = load(a.labels)
    if not encs: print("no encounters at", a.inp); return 1
    centers = sites(encs)
    by_site = collections.defaultdict(list)
    for e in encs:
        if e.get("site") is not None: by_site[e["site"]].append(e)
    stats = {}
    for sid, es in by_site.items():
        days = {x["start_iso"][:10] for x in es}; parked = sum(1 for x in es if (x.get("speed_kn") or 0) <= 3)
        stats[sid] = (len(es), len(days), parked / len(es))
    # human labels: by start time (within 3 s)
    lab_by_t = [(float(l.get("t") or l.get("start") or 0), l) for l in labels if (l.get("t") or l.get("start"))]
    for e in encs:
        sid = e.get("site"); n, d, p = stats.get(sid, (0, 0, 0.0)) if sid is not None else (0, 0, 0.0)
        band, kind, why = guess(e, n, d, p)
        e["band_guess"], e["kind_guess"], e["why"] = band, kind, why
        hl = next((l for t, l in lab_by_t if abs(t - float(e["start"])) < 3), None)
        if hl: e["label"] = hl.get("label") or hl.get("verdict"); e["label_band"] = hl.get("band")
    with open(a.out, "w") as f:
        for e in encs: f.write(json.dumps(e) + "\n")
    kinds = collections.Counter(e["kind_guess"] for e in encs); bands = collections.Counter(e["band_guess"] for e in encs)
    L = ["# Rad alerts by likely band", "", "%d encounters. Guesses from place, motion, duration, strength and pulse shape - the slots are untuned, so no alert" % len(encs),
         "carries a measured frequency; see the rules at the top of radar_bands.py and the band facts in BANDS.md.", "",
         "| band guess | count |", "|---|---|"] + ["| %s | %d |" % kv for kv in bands.most_common()] + ["", "| kind | count |", "|---|---|"] + ["| %s | %d |" % kv for kv in kinds.most_common()]
    L += ["", "## Fixed-source sites (the same spot, again and again)", "", "| site | lat | lon | alerts | days | parked share | typical dur s | typical over floor V | guess |", "|---|---|---|---|---|---|---|---|---|"]
    for sid, es in sorted(by_site.items(), key=lambda kv: -len(kv[1]))[:15]:
        n, d, p = stats[sid]; durs = sorted(float(x.get("dur_s") or 0) for x in es); ovs = sorted(float(x["over_floor_v"]) for x in es if x.get("over_floor_v") is not None)
        g = collections.Counter(x["kind_guess"] for x in es).most_common(1)[0][0]
        L.append("| %d | %.5f | %.5f | %d | %d | %.0f%% | %.1f | %s | %s |" % (sid, centers[sid][0], centers[sid][1], n, d, p * 100, durs[len(durs) // 2], ("%.2f" % ovs[len(ovs) // 2]) if ovs else "-", g))
    cands = [e for e in encs if e["kind_guess"] == "police radar candidate"]
    L += ["", "## Police-radar candidates (continuous, long or strong, while moving)", "", "| when | dur s | over floor V | speed kn | lat | lon | why |", "|---|---|---|---|---|---|---|"]
    for e in sorted(cands, key=lambda x: -(x.get("over_floor_v") or 0))[:25]:
        L.append("| %s | %s | %s | %s | %s | %s | %s |" % (e["start_iso"], e["dur_s"], e.get("over_floor_v"), e.get("speed_kn"), e.get("lat"), e.get("lon"), e["why"]))
    nogps = sum(1 for e in encs if e.get("site") is None)
    L += ["", "%d encounters had no position (no GPS log at the time): those can only be judged by duration, strength and pulses." % nogps, "",
          "What would make this definitive: a tuned slot per band (BANDS.md), which needs a Ka source and a bench session on the",
          "Road Scout's tuned path; until then the FALSE button's labels are the ground truth and these guesses are the pre-sort."]
    open(a.report, "w").write("\n".join(L) + "\n")
    print("%d encounters -> %s, report %s | bands %s | kinds %s" % (len(encs), a.out, a.report, dict(bands), dict(kinds)))
    return 0


if __name__ == "__main__": raise SystemExit(main())
