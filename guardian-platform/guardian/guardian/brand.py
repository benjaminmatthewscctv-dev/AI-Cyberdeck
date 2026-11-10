"""Product names and the household's apps, in one place.

Names come from guardian-platform/brand.json ({"platform", "security", "money"}); env BRAND_SECURITY / BRAND_MONEY /
BRAND_PLATFORM override it (a Docker image that ships without the file). The phone apps are built with the same file
(mobile/build.ps1), so the node and the apps always agree on what each app is called.

Renaming an app is a source change, done once by tools/rebrand.py: it rewrites the name everywhere people read it
(app screens, notifications, web pages, this file's defaults) and updates brand.json. What never changes is each
app's id and Android package: "security" is com.guardian.securitycenter whatever it is called, so a renamed app still
updates in place on every phone.

Which apps a household runs (its tier) is the GUARDIAN_APPS setting: "both" (default), "security" or "money".
Each app works on its own; the node only offers releases of the apps that are switched on, and each app hides its
pointers to one that is off.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULTS = {"platform": "Guardian", "security": "Security Center", "money": "Guardian Money"}

# app id -> what never changes about it
APPS: dict[str, dict[str, str]] = {
    "security": {"package": "com.guardian.securitycenter", "file": "SecurityCenter",
                 "about": "Calls, messages, links, identity, devices and family safety"},
    "money": {"package": "com.guardian.money", "file": "GuardianMoney",
              "about": "Purchase approvals, budget, cards and assistants"},
}
APP_IDS = tuple(APPS)
DEFAULT_APP = "security"
TIERS = ("both", "security", "money")


def _file() -> dict:
    for up in (2, 1):                                   # guardian-platform/brand.json, or next to the package
        p = Path(__file__).resolve().parents[up] / "brand.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            continue
    return {}


def names() -> dict[str, str]:
    """{"platform", "security", "money"} -> the name people see. Read fresh each call (cheap; tests change the env)."""
    f = _file()
    out = {}
    for k, default in DEFAULTS.items():
        v = os.environ.get(f"BRAND_{k.upper()}", "") or f.get(k) or default
        v = " ".join(str(v).split())[:40]
        out[k] = v or default
    return out


def name(app: str) -> str:
    return names().get(app, DEFAULTS.get(app, app))


def file_stem(app: str) -> str:
    """The download's file name: the app's name without spaces ("SecurityCenter"), letters and digits only."""
    stem = "".join(ch for ch in name(app) if ch.isalnum())
    return stem or APPS.get(app, APPS[DEFAULT_APP])["file"]


def tier() -> str:
    v = (os.environ.get("GUARDIAN_APPS") or "both").strip().lower()
    return v if v in TIERS else "both"


def enabled_apps() -> tuple[str, ...]:
    """The apps this household runs. An unknown value means both: a typo must never switch protection off."""
    t = tier()
    return APP_IDS if t == "both" else (t,)


def enabled(app: str) -> bool:
    return app in enabled_apps()
