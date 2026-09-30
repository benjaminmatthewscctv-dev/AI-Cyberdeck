"""Accuracy harness CLI.

    python -m corpus pull                                   fetch/refresh the feeds
    python -m corpus score --mode offline --run r1          score cached feeds -> runs/r1.jsonl
    python -m corpus score --mode enriched --pos 500 --neg 5000 --run r2
    python -m corpus score --mode full --pos 200 --neg 2000 --run r3
    python -m corpus report --run r2 [--threshold 70] [--upload https://box.example.net --password ...]
    python -m corpus diff --old r1 --new r2                 what flipped between runs
    python -m corpus shadow --server https://box... --token gd_... --hours 24
                                                            log verdicts from a live box without blocking

Staged flow (README):  1 offline on the corpora  →  2 enriched on a sample  →  3 full on a small
sample  →  4 shadow on your own devices for a week  →  5 enforce on your own devices  →  6 second household.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"

from . import feeds, scoring  # noqa: E402


def _progress(i, n):
    print(f"\r  {i}/{n}", end="", file=sys.stderr, flush=True)


def cmd_pull(a):
    key = a.phishtank_key or os.environ.get("PHISHTANK_KEY")
    for name, st in feeds.pull(a.feeds, a.max_age, key).items():
        print(f"{name:10s} {st}")


def cmd_score(a):
    RUNS.mkdir(exist_ok=True)
    samples = feeds.load_all(pos_limit=a.pos, tranco_top=a.neg,
                             extra_pos=Path(a.extra_pos) if a.extra_pos else None,
                             extra_neg=Path(a.extra_neg) if a.extra_neg else None)
    if not samples:
        sys.exit("No samples. Run `python -m corpus pull` first, or pass --extra-pos/--extra-neg files.")
    pos = sum(s.label for s in samples)
    print(f"scoring {len(samples)} URLs ({pos} phish, {len(samples) - pos} legit) in {a.mode} mode", file=sys.stderr)
    t = time.time()
    results = asyncio.run(scoring.run_scoring(samples, a.mode, a.concurrency, a.budget, _progress))
    print(f"\n  done in {time.time() - t:.1f}s", file=sys.stderr)
    out = RUNS / f"{a.run}.jsonl"
    scoring.save_results(results, out)
    c = scoring.confusion(results, a.threshold)
    print(f"saved {out}\nrecall {c['recall']:.3f}  fpr {c['fpr']:.4f}  precision {c['precision']:.3f}  (threshold {a.threshold})")


def build_report(results, threshold: int, run_id: str) -> dict:
    c = scoring.confusion(results, threshold)
    return {
        "run_id": run_id, "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "thresholds": {"block": threshold},
        "sample_counts": {"phish": c["tp"] + c["fn"], "legit": c["fp"] + c["tn"],
                          "errors": sum(1 for r in results if r.error)},
        "metrics": {"recall": c["recall"], "fpr": c["fpr"], "precision": c["precision"], "f1": c["f1"],
                    "tp": c["tp"], "fn": c["fn"], "fp": c["fp"], "tn": c["tn"],
                    "avg_ms": round(sum(r.ms for r in results) / max(1, len(results)), 2)},
        "sweep": scoring.sweep(results),
        "per_signal": scoring.per_signal(results, threshold),
        "ablation": scoring.ablation(results, threshold),
        "by_source": scoring.by_source(results, threshold),
        "worst_false_positives": scoring.worst_false_positives(results, threshold),
        "missed": scoring.missed(results, threshold),
    }


def render_md(rep: dict) -> str:
    m, L = rep["metrics"], []
    L += [f"# Accuracy report — {rep['run_id']}", "", f"Generated {rep['generated']}. Block threshold {rep['thresholds']['block']}.", "",
          f"| | |", "|---|---|",
          f"| Phish caught (recall) | **{m['recall']*100:.1f}%** ({m['tp']} of {m['tp']+m['fn']}) |",
          f"| Legit sites wrongly blocked (FPR) | **{m['fpr']*100:.3f}%** ({m['fp']} of {m['fp']+m['tn']}) |",
          f"| Precision | {m['precision']*100:.1f}% |", f"| Avg time per URL | {m['avg_ms']} ms |", ""]
    L += ["## Threshold sweep", "", "| threshold | recall | FPR | precision |", "|---|---|---|---|"]
    L += [f"| {s['threshold']} | {s['recall']*100:.1f}% | {s['fpr']*100:.3f}% | {s['precision']*100:.1f}% |" for s in rep["sweep"]]
    L += ["", "## By source", "", "| source | n | caught / kept clean | missed | false blocks |", "|---|---|---|---|---|"]
    L += [f"| {k} | {v['n']} | {v['rate']*100:.1f}% | {v['missed']} | {v['false_blocks']} |" for k, v in rep["by_source"].items()]
    L += ["", "## Signals — sorted by false blocks they caused", "",
          "| signal | fires on phish | fires on legit | lift | tipped blocks | tipped FALSE blocks |", "|---|---|---|---|---|---|"]
    L += [f"| {s['signal']} | {s['on_phish']} ({s['phish_rate']*100:.1f}%) | {s['on_legit']} ({s['legit_rate']*100:.2f}%) | {s['lift']} | {s['tipped_blocks']} | {s['tipped_false_blocks']} |"
          for s in rep["per_signal"]]
    L += ["", "## Ablation — remove one signal, what happens", "", "| without | recall Δ | FPR Δ |", "|---|---|---|"]
    L += [f"| {s['without']} | {s['recall_delta']*100:+.2f}% | {s['fpr_delta']*100:+.3f}% |" for s in rep["ablation"]]
    L += ["", "## Worst false positives", ""] + [f"- `{f['url']}` score {f['score']} — {', '.join(f['signals'])}" for f in rep["worst_false_positives"]]
    L += ["", "## Missed phish (lowest scores)", ""] + [f"- `{f['url']}` score {f['score']} ({f['source']})" for f in rep["missed"]]
    return "\n".join(L) + "\n"


def cmd_report(a):
    path = RUNS / f"{a.run}.jsonl"
    results = scoring.load_results(path)
    rep = build_report(results, a.threshold, a.run)
    (RUNS / f"{a.run}.report.json").write_text(json.dumps(rep, indent=1))
    (RUNS / f"{a.run}.report.md").write_text(render_md(rep))
    m = rep["metrics"]
    print(f"recall {m['recall']*100:.1f}%   FPR {m['fpr']*100:.3f}%   precision {m['precision']*100:.1f}%")
    print(f"wrote {RUNS / (a.run + '.report.md')}")
    if a.upload:
        upload(a.upload, a.password or os.environ.get("ADMIN_PASSWORD", ""), rep)


def upload(server: str, password: str, rep: dict) -> None:
    import httpx
    with httpx.Client(base_url=server.rstrip("/"), timeout=30) as c:
        r = c.post("/api/login", json={"password": password})
        r.raise_for_status()
        body = {"run_id": rep["run_id"], "metrics": rep["metrics"], "thresholds": rep["thresholds"],
                "sample_counts": rep["sample_counts"], "per_signal": rep["per_signal"][:200]}
        c.post("/api/admin/corpus", json=body).raise_for_status()
    print(f"uploaded to {server}/center")


def cmd_diff(a):
    old = scoring.load_results(RUNS / f"{a.old}.jsonl")
    new = scoring.load_results(RUNS / f"{a.new}.jsonl")
    d = scoring.diff_runs(old, new, a.threshold)
    print(f"newly blocked: {len(d['newly_blocked'])} ({d['new_false_blocks']} legit)   newly allowed: {len(d['newly_allowed'])} ({d['new_misses']} phish)")
    for f in d["newly_blocked"][:20]:
        print(f"  + {f['url']}  {f['from']}→{f['to']}  {'LEGIT' if f['label'] == 0 else 'phish'}")
    for f in d["newly_allowed"][:20]:
        print(f"  - {f['url']}  {f['from']}→{f['to']}  {'PHISH' if f['label'] == 1 else 'legit'}")


def cmd_shadow(a):
    """Shadow mode: pull the held/blocked events a live box recorded over the window and score them
    again locally, so you can see what *would* be blocked before you enforce anywhere."""
    import httpx
    with httpx.Client(base_url=a.server.rstrip("/"), timeout=30) as c:
        c.post("/api/login", json={"password": a.password or os.environ.get("ADMIN_PASSWORD", "")}).raise_for_status()
        ov = c.get("/api/overview").json()
    events = [e for e in ov.get("events", []) if e.get("domain")]
    samples = [feeds.Sample("https://" + e["domain"] + "/", 1 if e.get("status") in ("blocked", "denied") else 0, "live", e) for e in events]
    if not samples:
        print("No events with domains in the overview window; nothing to shadow-score.")
        return
    results = asyncio.run(scoring.run_scoring(samples, "offline"))
    print(f"{'domain':50s} live      offline")
    for r, e in zip(results, events):
        print(f"{e['domain'][:50]:50s} {e['status']:9s} {r.score:3d}  {','.join(r.signals)}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="corpus", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pull"); p.add_argument("--feeds", nargs="*"); p.add_argument("--max-age", type=float, default=6)
    p.add_argument("--phishtank-key"); p.set_defaults(fn=cmd_pull)
    p = sub.add_parser("score"); p.add_argument("--mode", choices=["offline", "enriched", "full"], default="offline")
    p.add_argument("--run", required=True); p.add_argument("--pos", type=int); p.add_argument("--neg", type=int, default=10000)
    p.add_argument("--extra-pos"); p.add_argument("--extra-neg"); p.add_argument("--threshold", type=int, default=70)
    p.add_argument("--concurrency", type=int, default=16); p.add_argument("--budget", type=float, default=8.0); p.set_defaults(fn=cmd_score)
    p = sub.add_parser("report"); p.add_argument("--run", required=True); p.add_argument("--threshold", type=int, default=70)
    p.add_argument("--upload", help="https://your-box"); p.add_argument("--password"); p.set_defaults(fn=cmd_report)
    p = sub.add_parser("diff"); p.add_argument("--old", required=True); p.add_argument("--new", required=True)
    p.add_argument("--threshold", type=int, default=70); p.set_defaults(fn=cmd_diff)
    p = sub.add_parser("shadow"); p.add_argument("--server", required=True); p.add_argument("--password"); p.set_defaults(fn=cmd_shadow)
    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
