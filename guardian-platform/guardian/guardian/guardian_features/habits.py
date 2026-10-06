"""Habit learning & out-of-the-ordinary detection.

Each protected device builds a private baseline of *when* and *how often* it does
risk-relevant things — opening payment apps or sites, calls from unknown numbers,
blocked or warned pages, gift-card or crypto sites, remote-control tools.

What is stored: per device, per category, hourly counts and a small statistical
summary. What is never stored: which site, which app, which number, what was said.
The detail that something happened lives for two hours (for sequence detection),
as a category and a timestamp only.

Signals (scored, then summed):
  sequence   — unknown/flagged call, then money or remote-control within 45 min.
               This is how most phone scams actually unfold, so it weighs most.
  after_warn — a warned/blocked page, then a payment within 30 min.
  first_ever — a high-risk category this device has never touched (after warm-up).
  odd_hour   — risky activity at an hour this device is almost never active.
  surge      — far more of one category today than this device's normal.

Warm-up: 7 days of baseline before first_ever / odd_hour / surge can fire.
Sequence signals work from day one because they don't depend on habits.
"""
from __future__ import annotations

import json
import math
import time

KINDS = {
    "payment",        # bank / payment app or site opened
    "gift_card",      # gift card purchase or balance sites
    "crypto",         # exchanges, crypto ATM locators
    "wire",           # wire / money transfer services
    "remote_access",  # AnyDesk, TeamViewer etc. (download, site, or app launch)
    "call_unknown",   # incoming call, not in contacts
    "call_flagged",   # incoming call, number has bad reputation
    "warned",         # Guardian warned on a page
    "blocked",        # Guardian blocked/held a page
    "new_domain",     # visited a domain registered in the last 30 days
    "activity",       # any traffic at all (one tick per active hour) — drives the hour profile
}
MONEY = {"payment", "gift_card", "crypto", "wire"}
FIRST_EVER = {"remote_access": 45, "crypto": 35, "gift_card": 30, "wire": 30}
WARMUP_DAYS = 7
ALPHA = 0.15             # EWMA weight for daily counts
HOUR_DECAY = 0.97        # per-day decay of the hour-of-day profile
ALERT_AT = 50
DEDUPE_SECONDS = 6 * 3600

PLAIN = {
    "sequence": "{what} right after a call from {caller}",
    "after_warn": "{what} shortly after Guardian warned about a website",
    "first_ever": "{what} for the first time on this device",
    "odd_hour": "{what} at {hour}, when this device is usually quiet",
    "surge": "a lot more {what_plural} than usual today",
}
WHAT = {"payment": "Opened a payment app or banking site", "gift_card": "Visited a gift card site",
        "crypto": "Visited a crypto or Bitcoin ATM site", "wire": "Visited a money transfer site",
        "remote_access": "Started remote-control software"}
WHAT_PLURAL = {"payment": "payments", "gift_card": "gift card visits", "crypto": "crypto visits",
               "wire": "money transfers", "remote_access": "remote-control sessions",
               "blocked": "blocked pages", "warned": "warnings", "call_unknown": "unknown calls",
               "new_domain": "brand-new websites"}


def _fresh() -> dict:
    return {"mean": 0.0, "var": 0.0, "hours": [0.0] * 24, "day": None, "today": 0, "total": 0,
            "days_seen": 0}


class Habits:
    def __init__(self, store, tz_offset_hours: int = -6):
        self.store = store
        self.tz = tz_offset_hours  # default Central; per-device override via record(tz=...)

    # --- state -----------------------------------------------------------------------------
    def _load(self, device, kind) -> dict:
        r = self.store.q("SELECT state FROM habit_baseline WHERE device=? AND kind=?", (device, kind))
        return json.loads(r[0]["state"]) if r else _fresh()

    def _save(self, device, kind, st):
        self.store.x("INSERT OR REPLACE INTO habit_baseline(device,kind,state) VALUES(?,?,?)",
                     (device, kind, json.dumps(st)))

    def _age_days(self, device, now) -> float:
        r = self.store.q("SELECT first_seen FROM device_meta WHERE device=?", (device,))
        return (now - r[0]["first_seen"]) / 86400 if r and r[0]["first_seen"] else 0.0

    @staticmethod
    def _roll(st: dict, day: int):
        """Fold finished days (including empty ones) into the EWMA."""
        if st["day"] is None:
            st["day"] = day
            return
        gap = day - st["day"]
        for i in range(max(0, gap)):
            x = st["today"] if i == 0 else 0
            d = x - st["mean"]
            st["mean"] += ALPHA * d
            st["var"] = (1 - ALPHA) * (st["var"] + ALPHA * d * d)
            st["hours"] = [h * HOUR_DECAY for h in st["hours"]]
            st["days_seen"] += 1
        if gap > 0:
            st["today"] = 0
            st["day"] = day

    # --- ingest ----------------------------------------------------------------------------
    def record(self, device: str, kind: str, ts: int | None = None, tz: int | None = None) -> dict | None:
        """Record one event. Returns an anomaly dict if this event is out of the ordinary."""
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind}")
        now = int(ts or time.time())
        local = now + 3600 * (self.tz if tz is None else tz)
        day, hour = local // 86400, (local // 3600) % 24
        meta = self.store.q("SELECT 1 FROM device_meta WHERE device=?", (device,))
        if not meta:
            self.store.x("INSERT INTO device_meta(device,first_seen,last_seen) VALUES(?,?,?)", (device, now, now))
        else:
            self.store.x("UPDATE device_meta SET last_seen=? WHERE device=?", (now, device))

        st = self._load(device, kind)
        self._roll(st, day)
        signals = self._score(device, kind, st, now, hour)

        st["today"] += 1
        st["total"] += 1
        st["hours"][hour] += 1
        self._save(device, kind, st)
        hour_ts = now - now % 3600
        self.store.x("""INSERT INTO habit_counts(device,kind,hour_ts,n) VALUES(?,?,?,1)
                        ON CONFLICT(device,kind,hour_ts) DO UPDATE SET n=n+1""", (device, kind, hour_ts))
        self.store.x("INSERT INTO recent_events(device,kind,ts) VALUES(?,?,?)", (device, kind, now))
        self.store.x("DELETE FROM recent_events WHERE ts<?", (now - 7200,))
        self.store.x("DELETE FROM habit_counts WHERE hour_ts<?", (now - 90 * 86400,))
        return self._maybe_alert(device, kind, signals, now, hour)

    def _score(self, device, kind, st, now, hour) -> list[tuple[str, int, dict]]:
        out = []
        warm = self._age_days(device, now) >= WARMUP_DAYS
        if kind in MONEY or kind == "remote_access":
            calls = self.store.q("SELECT kind, MAX(ts) t FROM recent_events WHERE device=? AND ts>=? "
                                 "AND kind IN ('call_unknown','call_flagged') GROUP BY kind",
                                 (device, now - 45 * 60))
            got = {r["kind"] for r in calls}
            if got:
                flagged = "call_flagged" in got
                # Opening a bank app after a call is often innocent (paying the dentist);
                # gift cards, crypto, wires and remote control after a call almost never are.
                w = (65 if flagged else 55) if kind != "payment" else (55 if flagged else 40)
                out.append(("sequence", w,
                            {"caller": "a number other people reported as a scam" if flagged else "an unknown number"}))
            warn = self.store.q("SELECT 1 FROM recent_events WHERE device=? AND ts>=? AND kind IN ('warned','blocked') LIMIT 1",
                                (device, now - 30 * 60))
            if warn and kind in MONEY:
                out.append(("after_warn", 30, {}))
        if warm and kind in FIRST_EVER and st["total"] == 0:
            out.append(("first_ever", FIRST_EVER[kind], {}))
        if warm and (kind in MONEY or kind == "remote_access"):
            act = self._load(device, "activity")
            tot = sum(act["hours"])
            if tot >= 20 and act["hours"][hour] / tot < 0.015:
                out.append(("odd_hour", 25, {"hour": _clock(hour)}))
        if warm and kind != "activity" and st["days_seen"] >= WARMUP_DAYS:
            sd = math.sqrt(max(st["var"], st["mean"], 0.5))
            if st["today"] + 1 >= 3 and st["today"] + 1 > st["mean"] + 4 * sd:
                out.append(("surge", 20 if kind in ("new_domain", "call_unknown") else 25, {}))
        return out

    def _maybe_alert(self, device, kind, signals, now, hour) -> dict | None:
        if not signals:
            return None
        score = min(100, sum(w for _, w, _ in signals))
        if score < ALERT_AT:
            return None
        key = ",".join(sorted(s for s, _, _ in signals)) + ":" + kind
        prev = self.store.q("SELECT ts FROM alert_dedupe WHERE device=? AND reason=?", (device, key))
        if prev and now - prev[0]["ts"] < DEDUPE_SECONDS:
            return None
        self.store.x("INSERT OR REPLACE INTO alert_dedupe(device,reason,ts) VALUES(?,?,?)", (device, key, now))
        reasons = [_phrase(s, kind, ctx) for s, _, ctx in signals]
        aid = self.store.x("INSERT INTO anomalies(device,ts,score,kind,reasons) VALUES(?,?,?,?,?)",
                           (device, now, score, kind, json.dumps(reasons)))
        return {"id": aid, "device": device, "score": score, "kind": kind, "reasons": reasons,
                "signals": [s for s, _, _ in signals]}

    # --- read side ---------------------------------------------------------------------------
    def profile(self, device: str) -> dict:
        """What the family dashboard shows: the learned rhythm, no specifics."""
        act = self._load(device, "activity")
        tot = sum(act["hours"]) or 1
        usual = [h for h in range(24) if act["hours"][h] / tot >= 0.04]
        rows = self.store.q("SELECT kind, state FROM habit_baseline WHERE device=?", (device,))
        typical = {r["kind"]: round(json.loads(r["state"])["mean"], 1) for r in rows if r["kind"] != "activity"}
        return {"device": device, "learning": self._age_days(device, time.time()) < WARMUP_DAYS,
                "usual_hours": _ranges(usual), "typical_per_day": typical}

    def recent_anomalies(self, device: str | None = None, days: int = 7) -> list[dict]:
        since = int(time.time()) - days * 86400
        sql = "SELECT * FROM anomalies WHERE ts>=?" + (" AND device=?" if device else "") + " ORDER BY ts DESC LIMIT 50"
        rows = self.store.q(sql, (since, device) if device else (since,))
        return [{"id": r["id"], "device": r["device"], "ts": r["ts"], "score": r["score"], "kind": r["kind"],
                 "reasons": json.loads(r["reasons"]), "explained": r["explained"]} for r in rows]


def _clock(h: int) -> str:
    return f"{(h % 12) or 12} {'am' if h < 12 else 'pm'}"


def _phrase(sig, kind, ctx) -> str:
    what = WHAT.get(kind, kind.replace("_", " "))
    return PLAIN[sig].format(what=what, what_plural=WHAT_PLURAL.get(kind, kind), **ctx)


def _ranges(hours: list[int]) -> list[str]:
    if not hours:
        return []
    out, start, prev = [], hours[0], hours[0]
    for h in hours[1:] + [None]:
        if h is not None and h == prev + 1:
            prev = h
            continue
        out.append(f"{_clock(start)}–{_clock((prev + 1) % 24)}")
        if h is not None:
            start = prev = h
    return out
