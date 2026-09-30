"""Domain registration age via RDAP (the modern replacement for WHOIS)."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import httpx

log = logging.getLogger("guardian.rdap")
_cache: dict[str, tuple[float, int | None]] = {}
TTL = 7 * 24 * 3600


async def domain_age_days(client: httpx.AsyncClient, registered: str, timeout: float = 1.5) -> int | None:
    hit = _cache.get(registered)
    if hit and hit[0] > time.time():
        return hit[1]
    age: int | None = None
    try:
        r = await client.get(f"https://rdap.org/domain/{registered}", timeout=timeout, follow_redirects=True,
                             headers={"Accept": "application/rdap+json"})
        if r.status_code == 200:
            for event in r.json().get("events", []):
                if event.get("eventAction") == "registration" and event.get("eventDate"):
                    created = datetime.fromisoformat(event["eventDate"].replace("Z", "+00:00"))
                    if created.tzinfo is None:
                        created = created.replace(tzinfo=timezone.utc)
                    age = max(0, (datetime.now(timezone.utc) - created).days)
                    break
    except (httpx.HTTPError, ValueError) as exc:
        log.debug("RDAP lookup failed for %s: %s", registered, exc)
        return None  # don't cache failures
    _cache[registered] = (time.time() + TTL, age)
    if len(_cache) > 50_000:
        _cache.clear()
    return age


def age_points(age: int | None) -> tuple[int, str | None]:
    if age is None:
        return 0, None
    if age < 14:
        return 35, f"Address was registered only {age} day{'s' if age != 1 else ''} ago"
    if age < 60:
        return 25, f"Address was registered {age} days ago"
    if age < 365:
        return 8, "Address is less than a year old"
    return 0, None
