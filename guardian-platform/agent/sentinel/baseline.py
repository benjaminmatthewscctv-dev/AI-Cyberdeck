"""Baseline — learn the person's normal, then notice deviations.

For the first `learn_days` the agent only learns: which programs run, who signed them, at what hours,
which sites are visited. After that, a deviation is a low-weight *anomaly* event — new unsigned
program, known program at an hour it has never run, first visit to a bank/crypto site.

The baseline lowers the noise. It never suppresses a hard rule (see rules.py): a person who uses
remote support for work still gets the bank-during-remote rule. Everything here is counts and
names; no content.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from guardian import domains
from guardian.guardian_addons.attackshape import REMOTE_TOOLS


@dataclass
class Baseline:
    started: float = field(default_factory=time.time)
    learn_days: int = 14
    apps: dict[str, dict] = field(default_factory=dict)      # name -> {signer, signed, count, hours[24], first, last}
    sites: dict[str, dict] = field(default_factory=dict)     # registered domain -> {count, hours[24], first, last}
    remote_tools: dict[str, int] = field(default_factory=dict)  # tools this person legitimately uses (learned in window)

    @property
    def learning(self) -> bool:
        return time.time() < self.started + self.learn_days * 86400

    # ---------------------------------------------------------------- persistence
    @classmethod
    def load(cls, path: Path, learn_days: int = 14) -> "Baseline":
        if path.exists():
            try:
                d = json.loads(path.read_text())
                b = cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
                b.learn_days = learn_days
                return b
            except (ValueError, TypeError):
                pass
        return cls(learn_days=learn_days)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.__dict__))

    # ---------------------------------------------------------------- learning
    def _touch(self, table: dict, key: str, ts: float, extra: dict | None = None) -> dict:
        h = time.localtime(ts).tm_hour
        row = table.get(key)
        if not row:
            row = table[key] = {"count": 0, "hours": [0] * 24, "first": ts, "last": ts}
            if extra:
                row.update(extra)
        row["count"] += 1
        row["hours"][h] += 1
        row["last"] = ts
        return row

    def observe(self, event: dict) -> list[dict]:
        """Update the baseline with an event and return anomaly events (empty while learning)."""
        k, ts = event.get("kind"), float(event.get("t", time.time()))
        anomalies: list[dict] = []
        if k == "process":
            name = event.get("name") or ""
            if not name:
                return []
            known = name in self.apps
            row = self._touch(self.apps, name, ts, {"signer": event.get("signer"), "signed": event.get("signed")})
            if REMOTE_TOOLS.search(name) and self.learning:
                self.remote_tools[name] = self.remote_tools.get(name, 0) + 1
            if self.learning:
                return []
            if not known:
                sev = "high" if event.get("signed") is False else "low"
                anomalies.append(_anom(ts, "new_program", sev, f"{name} has never run on this PC before"
                                       + (" and is unsigned" if event.get("signed") is False else "")))
            elif row["count"] > 20 and row["hours"][time.localtime(ts).tm_hour] == 1:
                anomalies.append(_anom(ts, "unusual_hour", "low", f"{name} never runs at this hour"))
            if known and event.get("signer") and row.get("signer") and event["signer"] != row["signer"]:
                anomalies.append(_anom(ts, "signer_changed", "high", f"{name} is now signed by someone else"))
        elif k == "nav":
            reg = domains.registered_domain(event.get("domain") or "")
            if not reg:
                return []
            known = reg in self.sites
            self._touch(self.sites, reg, ts)
            if self.learning:
                return []
            cat = event.get("category")
            if not known and cat in ("bank", "crypto", "gift", "payment"):
                anomalies.append(_anom(ts, "new_money_site", "medium", f"first visit to a {cat} site: {reg}"))
        return anomalies

    def usual_remote_tool(self, name: str) -> bool:
        """True if this person used the tool during the learning window (e.g. work IT support)."""
        return self.remote_tools.get(name, 0) >= 3

    def summary(self) -> dict:
        return {"learning": self.learning, "days_left": max(0, round((self.started + self.learn_days * 86400 - time.time()) / 86400, 1)),
                "apps": len(self.apps), "sites": len(self.sites),
                "unsigned_apps": sum(1 for a in self.apps.values() if a.get("signed") is False),
                "usual_remote_tools": [n for n in self.remote_tools if self.usual_remote_tool(n)]}


def _anom(ts: float, what: str, severity: str, note: str) -> dict:
    return {"t": ts, "kind": "anomaly", "what": what, "severity": severity, "note": note}
