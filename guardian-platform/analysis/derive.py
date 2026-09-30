"""Open envelopes, derive patterns, propose weights. Offline only.

    python -m analysis.derive --inbox ~/guardian-analysis/inbox --key ~/guardian-analysis/analysis.key \
                              --out ~/guardian-analysis/derived

Produces
    sessions.jsonl     one line per opened session: redacted events, shape, source metadata (the training set)
    patterns.json      what the ingest server is allowed to hold back: tag frequencies, co-occurrence lift,
                       sequence n-grams, tool fingerprints, suggested tag-weight changes, notes
    captures/          any window captures, named by session id (review, then delete)

Then `python -m analysis.upload --server https://your-box --password ... --patterns .../patterns.json`
puts the derived (content-free) patterns on the dashboard.

Retention discipline lives here too: sessions.jsonl is your corpus. Keep it encrypted at rest
(a LUKS/BitLocker volume is fine) and off any machine that talks to the public internet.
"""
from __future__ import annotations

import argparse
import base64
import json
import math
import time
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path

from guardian.guardian_addons import attackshape, sealed


def open_inbox(inbox: Path, key_b64: str) -> list[dict]:
    """Decrypt every export-*.jsonl in the inbox. Envelopes that don't open with this key are skipped
    and counted; that is what a rotated key or a tampered row looks like."""
    out, skipped = [], 0
    for f in sorted(inbox.glob("export-*.jsonl")):
        for line in f.read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            try:
                inner = json.loads(sealed.open_sealed(key_b64, base64.b64decode(row["envelope"])))
            except (sealed.SealError, ValueError, KeyError):
                skipped += 1
                continue
            out.append({"id": row["id"], "ts": row["ts"], "household": row["household"], "kind": row["kind"],
                        "server_tags": row.get("tags", []), "server_score": row.get("score"), "payload": inner})
    if skipped:
        print(f"skipped {skipped} envelope(s) that did not open with this key")
    return out


def write_training_set(sessions: list[dict], out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    caps = out / "captures"
    n = 0
    with (out / "sessions.jsonl").open("w") as f:
        for s in sessions:
            p = s["payload"]
            cap = p.pop("capture_jpeg_b64", None)
            if cap:
                caps.mkdir(exist_ok=True)
                (caps / f"{s['id']}.jpg").write_bytes(base64.b64decode(cap))
            f.write(json.dumps({"id": s["id"], "ts": s["ts"], "household": s["household"], "kind": s["kind"],
                                "events": p.get("events", []), "shape": p.get("shape", {})}) + "\n")
            n += 1
    return n


def derive(sessions: list[dict]) -> dict:
    tag_n: Counter = Counter()
    pair_n: Counter = Counter()
    seq_n: Counter = Counter()
    gram_n: Counter = Counter()
    tools: Counter = Counter()
    signers: Counter = Counter()
    scores: list[int] = []
    by_kind: Counter = Counter()
    tag_score: dict[str, list[int]] = defaultdict(list)
    for s in sessions:
        shape = s["payload"].get("shape", {})
        tags = sorted(set(shape.get("tags", [])))
        sc = int(shape.get("score", 0))
        scores.append(sc)
        by_kind[s["kind"]] += 1
        for t in tags:
            tag_n[t] += 1
            tag_score[t].append(sc)
        for a, b in combinations(tags, 2):
            pair_n[(a, b)] += 1
        seq = shape.get("sequence", "")
        if seq:
            seq_n[seq] += 1
            parts = seq.split(">")
            for i in range(len(parts) - 1):
                gram_n[">".join(parts[i:i + 2])] += 1
            for i in range(len(parts) - 2):
                gram_n[">".join(parts[i:i + 3])] += 1
        for e in s["payload"].get("events", []):
            if e.get("kind") == "process":
                m = attackshape.REMOTE_TOOLS.search((e.get("name") or "") + " " + (e.get("path") or ""))
                if m:
                    tools[(m.group(1).lower(), "unsigned" if e.get("signed") is False else (e.get("signer") or "unknown"))] += 1
                if e.get("signed") is False:
                    signers[e.get("name") or "?"] += 1
    n = max(1, len(sessions))
    # lift of a pair vs independence: high lift = these belong together as a combo bonus
    pairs = []
    for (a, b), c in pair_n.most_common(60):
        exp = tag_n[a] * tag_n[b] / n
        pairs.append({"a": a, "b": b, "n": c, "lift": round(c / exp, 2) if exp else None})
    # weight suggestions: tags that appear almost only in high-score sessions are under-weighted if
    # they are rare; tags that appear in low-score sessions are the candidates for false alarms
    suggestions = []
    for t, c in tag_n.items():
        cur = attackshape.TAGS[t][0] if t in attackshape.TAGS else None
        mean = sum(tag_score[t]) / len(tag_score[t])
        low = sum(1 for x in tag_score[t] if x < 50) / len(tag_score[t])
        if cur is None:
            continue
        if low > 0.4 and c >= 5:
            suggestions.append({"tag": t, "current": cur, "suggest": max(5, cur - 10), "why": f"{low:.0%} of its sessions scored under 50 — it fires on benign sessions"})
        elif low == 0 and c >= 5 and cur < 35:
            suggestions.append({"tag": t, "current": cur, "suggest": min(45, cur + 10), "why": "only ever seen in high-score sessions"})
    return {
        "derived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sessions": len(sessions), "by_kind": dict(by_kind), "households": len({s["household"] for s in sessions}),
        "score_mean": round(sum(scores) / n, 1) if scores else 0,
        "tag_weights": {t: round(c / n, 4) for t, c in tag_n.most_common()},          # frequency, 0..1
        "tag_mean_score": {t: round(sum(v) / len(v), 1) for t, v in tag_score.items()},
        "pairs": pairs,
        "sequences": [{"sequence": s, "n": c} for s, c in seq_n.most_common(40)],
        "ngrams": [{"gram": g, "n": c} for g, c in gram_n.most_common(40)],
        "tools": [{"tool": t, "signer": sg, "n": c} for (t, sg), c in tools.most_common(30)],
        "unsigned_programs": [{"name": k, "n": v} for k, v in signers.most_common(30)],
        "weight_suggestions": suggestions,
        "notes": f"derived from {len(sessions)} sessions; no session content is included in this file",
    }


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--inbox", default=str(Path.home() / "guardian-analysis" / "inbox"))
    ap.add_argument("--key", default=str(Path.home() / "guardian-analysis" / "analysis.key"))
    ap.add_argument("--out", default=str(Path.home() / "guardian-analysis" / "derived"))
    a = ap.parse_args(argv)
    key = Path(a.key).expanduser().read_text().strip()
    sessions = open_inbox(Path(a.inbox).expanduser(), key)
    if not sessions:
        raise SystemExit("no envelopes opened")
    out = Path(a.out).expanduser()
    n = write_training_set(sessions, out)
    pat = derive(sessions)
    (out / "patterns.json").write_text(json.dumps(pat, indent=1))
    print(f"opened {n} sessions from {pat['households']} households -> {out / 'sessions.jsonl'}")
    print(f"patterns -> {out / 'patterns.json'}  ({len(pat['weight_suggestions'])} weight suggestions)")
    for s in pat["weight_suggestions"]:
        print(f"  {s['tag']}: {s['current']} -> {s['suggest']}  ({s['why']})")


if __name__ == "__main__":
    main()
