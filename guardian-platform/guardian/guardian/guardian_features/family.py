"""Family protection dashboard — what the worried adult child sees.

Per protected device: is it online and protected, what kinds of threats were
stopped this week (categories, never sites or numbers), any out-of-the-ordinary
activity, payment pauses that said 'stop', an open recovery plan, and whether
the family safe word is set.
"""
from __future__ import annotations

import time

from . import safeword


def summary(store, habits, household: str, devices: list[str] | None = None) -> dict:
    now = int(time.time())
    week = now - 7 * 86400
    if devices is None:
        devices = [r["device"] for r in store.q("SELECT device FROM device_meta ORDER BY last_seen DESC")]
    members = []
    for d in devices:
        meta = store.q("SELECT label, last_seen, region FROM device_meta WHERE device=?", (d,))
        m = meta[0] if meta else None
        cats = store.q("""SELECT category, COUNT(*) n FROM checks WHERE device=? AND ts>=? AND score>=40
                          AND category NOT IN ('none','') GROUP BY category ORDER BY n DESC""", (d, week))
        stops = store.q("""SELECT COUNT(*) n FROM checks WHERE device=? AND ts>=? AND feature='payment_pause'
                           AND level='stop'""", (d, week))[0]["n"]
        rec = store.q("SELECT playbook, done FROM recovery WHERE device=? ORDER BY started DESC LIMIT 1", (d,))
        anomalies = habits.recent_anomalies(d)
        last = m["last_seen"] if m else None
        status = ("attention" if any(a["score"] >= 70 for a in anomalies) or stops else
                  "offline" if not last or now - last > 2 * 86400 else "protected")
        members.append({
            "device": d, "label": (m["label"] if m and m["label"] else d), "status": status,
            "last_seen": last, "region": m["region"] if m else None,
            "stopped_this_week": [{"category": c["category"], "count": c["n"]} for c in cats],
            "payment_stops": stops, "anomalies": anomalies[:5],
            "recovery_open": bool(rec), "habits": habits.profile(d),
        })
    return {"household": household, "safe_word": safeword.status(store, household), "members": members,
            "generated": now}
