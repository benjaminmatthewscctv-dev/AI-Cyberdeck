"""Breach & identity alerts.

* Email watch uses the Have I Been Pwned v3 API (needs a paid HIBP key; set HIBP_API_KEY).
  A daily job re-checks each watched email and alerts only on *new* breaches.
* Password check uses Pwned Passwords k-anonymity: only the first 5 characters of the
  SHA-1 hash leave the server, never the password. Free, no key.
* Phone numbers: HIBP's API doesn't search by phone, so phone alerts are left as a
  provider slot (see README) rather than faked.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from urllib.parse import quote

import httpx

HIBP = "https://haveibeenpwned.com/api/v3"
UA = {"user-agent": "Guardian-Security-Center"}

WHAT_TO_DO = {
    "Passwords": "Change this password anywhere you used it, and turn on 2-step sign-in.",
    "Phone numbers": "Expect more scam texts and calls. Never share codes sent to your phone.",
    "Physical addresses": "Watch for fake package and toll texts that use your real address.",
    "Dates of birth": "Consider a free credit freeze at all three credit bureaus.",
    "Social security numbers": "Freeze your credit now at Equifax, Experian and TransUnion.",
    "Credit cards": "Call your card company and ask for a new card number.",
}


def advice_for(data_classes: list[str]) -> list[str]:
    out = [WHAT_TO_DO[c] for c in WHAT_TO_DO if c in data_classes]
    return out or ["Change the password for that site and watch for emails pretending to be them."]


class BreachWatch:
    def __init__(self, store, api_key: str | None = None, client: httpx.AsyncClient | None = None):
        self.store = store
        self.key = api_key if api_key is not None else os.getenv("HIBP_API_KEY", "")
        self._client = client

    def _c(self):
        return self._client or httpx.AsyncClient(timeout=15)

    def watch(self, device: str, email: str):
        self.store.x("INSERT OR IGNORE INTO breach_watch(email,device) VALUES(?,?)", (email.strip().lower(), device))

    def unwatch(self, email: str):
        self.store.x("DELETE FROM breach_watch WHERE email=?", (email.strip().lower(),))

    async def lookup(self, email: str) -> list[dict] | None:
        if not self.key:
            return None
        c = self._c()
        try:
            r = await c.get(f"{HIBP}/breachedaccount/{quote(email)}?truncateResponse=false",
                            headers={**UA, "hibp-api-key": self.key})
        finally:
            if c is not self._client:
                await c.aclose()
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return [{"name": b["Name"], "title": b.get("Title", b["Name"]), "date": b.get("BreachDate"),
                 "data": b.get("DataClasses", []), "advice": advice_for(b.get("DataClasses", [])),
                 "domain": b.get("Domain") or None}
                for b in r.json()]

    async def lookup_pastes(self, email: str) -> list[dict] | None:
        """Pastes (Pastebin and similar dumps) that list this email. None without an API key, [] when none.
        Only the paste's source, id, title and date come back — never what the paste contained."""
        if not self.key:
            return None
        c = self._c()
        try:
            r = await c.get(f"{HIBP}/pasteaccount/{quote(email)}", headers={**UA, "hibp-api-key": self.key})
        finally:
            if c is not self._client:
                await c.aclose()
        if r.status_code == 404:
            return []
        r.raise_for_status()
        return [{"source": p.get("Source") or "paste", "id": str(p.get("Id") or ""), "title": p.get("Title") or None,
                 "date": p.get("Date"), "emails": p.get("EmailCount")} for p in (r.json() or [])]

    async def run_once(self, notify=None) -> list[dict]:
        """Re-check every watched email; return (and notify) only new breaches."""
        alerts = []
        for row in self.store.q("SELECT email, device, known, last_check FROM breach_watch"):
            try:
                found = await self.lookup(row["email"])
            except httpx.HTTPError:
                continue
            if found is None:  # no API key configured
                break
            known = set(json.loads(row["known"]))
            first_run = row["last_check"] == 0  # person already saw existing breaches when they signed up
            new = [] if first_run else [b for b in found if b["name"] not in known]
            self.store.x("UPDATE breach_watch SET known=?, last_check=? WHERE email=?",
                         (json.dumps(sorted(known | {b["name"] for b in found})), int(time.time()), row["email"]))
            for b in new:
                alerts.append({"device": row["device"], "breach": b})
                if notify:
                    await notify(row["device"], "breach",
                                 f"Your email showed up in a new data leak ({b['title']}). Open Guardian for what to do.")
        return alerts


async def password_seen(password: str, client: httpx.AsyncClient | None = None) -> int:
    """How many times this password appears in known leaks (0 = not found)."""
    h = hashlib.sha1(password.encode()).hexdigest().upper()
    c = client or httpx.AsyncClient(timeout=10)
    try:
        r = await c.get(f"https://api.pwnedpasswords.com/range/{h[:5]}", headers={**UA, "Add-Padding": "true"})
    finally:
        if client is None:
            await c.aclose()
    r.raise_for_status()
    for line in r.text.splitlines():
        suffix, _, count = line.partition(":")
        if suffix.strip() == h[5:]:
            return int(count)
    return 0
