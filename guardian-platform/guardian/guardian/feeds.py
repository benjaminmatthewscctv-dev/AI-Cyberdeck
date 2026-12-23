"""Threat intelligence feeds (known-bad) and the popular-site list (known-fine).

Files live in DATA_DIR/feeds so the resolver starts instantly from the last download and keeps
working if a feed site is down. Add your own entries to DATA_DIR/feeds/custom_block.txt and
custom_allow.txt, one domain per line.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from . import domains

log = logging.getLogger("guardian.feeds")

THREAT_FEEDS = {
    "urlhaus": "https://urlhaus-api.abuse.ch/v2/files/exports/{key}/recent.csv",   # needs the abuse.ch key
    "openphish": "https://openphish.com/feed.txt",
}
# Since 2025 every abuse.ch download needs the account's free Auth-Key (auth.abuse.ch), carried in the URL path for
# exports. One key serves MalwareBazaar, URLhaus and ThreatFox: Quick setup's MALWAREBAZAAR_KEY ("abuse.ch key").
# The key never reaches logs or the feed pins (pinned under the URL with the key replaced).


def abusech_key() -> str:
    return (os.environ.get("ABUSECH_AUTH_KEY") or os.environ.get("MALWAREBAZAAR_KEY") or "").strip()


def urlhaus_hosts_from_csv(text: str) -> set[str]:
    """URLhaus recent.csv (# comments, then id,dateadded,url,url_status,...) -> the hosts of the listed URLs."""
    out = set()
    rows = csv.reader(line for line in text.splitlines() if line and not line.startswith("#"))
    for row in rows:
        if len(row) < 3:
            continue
        host = urlparse(row[2]).hostname or ""
        if host and "." in host and not domains.is_ip(host):
            out.add(domains.normalize(host))
    return out
TRANCO_URL = "https://tranco-list.eu/top-1m.csv.zip"

# Used only until the first Tranco download succeeds.
FALLBACK_POPULAR = """
google.com youtube.com facebook.com instagram.com whatsapp.com apple.com icloud.com microsoft.com
live.com office.com outlook.com bing.com windows.com windowsupdate.com amazon.com amazonaws.com
netflix.com wikipedia.org yahoo.com reddit.com twitter.com x.com tiktok.com linkedin.com paypal.com
chase.com bankofamerica.com wellsfargo.com capitalone.com citi.com usbank.com ebay.com walmart.com
target.com costco.com bestbuy.com cloudflare.com akamaihd.net akamaized.net fastly.net gstatic.com
googleapis.com googleusercontent.com doubleclick.net googlevideo.com fbcdn.net cdninstagram.com
spotify.com zoom.us github.com irs.gov ssa.gov medicare.gov usps.com ups.com fedex.com weather.com
espn.com cnn.com foxnews.com nytimes.com msn.com adobe.com dropbox.com hulu.com disneyplus.com
""".split()


# #31 hash-pinning: the node's own lifelines, and the "refuse a poisoned update" thresholds.
FEED_ESSENTIAL = {"raw.githubusercontent.com", "api.ui.com", "controlplane.tailscale.com", "login.tailscale.com",
                  "log.tailscale.io", "openphish.com", "urlhaus.abuse.ch", "urlhaus-api.abuse.ch",
                  "threatfox-api.abuse.ch", "tranco-list.eu"}
PIN_DROP_FRACTION = 0.30


class FeedStore:
    def __init__(self, settings, client: httpx.AsyncClient | None = None):
        self.s = settings
        self.client = client
        self.dir = Path(settings.data_dir) / "feeds"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.bad_hosts: set[str] = set()
        self.bad_source: dict[str, str] = {}
        self.popular: set[str] = set(FALLBACK_POPULAR)
        self.custom_allow: set[str] = set()
        self.updated_at: float = 0.0
        self.guarded = 0                  # feed entries dropped because they would block a popular site
        self.pins: dict[str, dict] = self._load_pins()   # url -> {sha256, entries, ts, refused, reason}

    # -- lookups --------------------------------------------------------
    def known_bad(self, host: str, registered: str) -> str | None:
        for cand in domains.parents(host, registered):
            if cand in self.bad_hosts:
                return self.bad_source.get(cand, "threat feed")
        return None

    def is_popular(self, host: str, registered: str) -> bool:
        if registered in domains.SHARED_HOSTING:
            return False
        if any(c in self.custom_allow for c in domains.parents(host, registered)):
            return True
        return registered in self.popular

    # -- parsing --------------------------------------------------------
    @staticmethod
    def parse_hosts(text: str) -> set[str]:
        out = set()
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            host = parts[1] if len(parts) >= 2 else parts[0]
            host = domains.normalize(host)
            if "." in host and not domains.is_ip(host):
                out.add(host)
        return out

    @staticmethod
    def parse_urls(text: str) -> set[str]:
        out = set()
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            host = urlparse(line if "://" in line else f"http://{line}").hostname
            if host and not domains.is_ip(host):
                out.add(domains.normalize(host))
        return out

    def _guarded(self, host: str) -> bool:
        """True when a downloaded feed must not block this host: its registered domain is a popular site
        (phishing pages on sites.google.com or docs.google.com are path-level; a DNS block would take down
        every Google Site). Shared-hosting domains are exempt: there each subdomain is a different customer."""
        reg = domains.registered_domain(host)
        return reg in self.popular and reg not in domains.SHARED_HOSTING

    def _load_threats(self) -> None:
        bad, source = set(), {}
        self.guarded = 0
        for name in THREAT_FEEDS:
            path = self.dir / f"{name}.txt"
            if path.exists():
                text = path.read_text(errors="replace")
                hosts = self.parse_urls(text) if name == "openphish" else self.parse_hosts(text)
                for h in hosts:
                    if self._guarded(h):
                        self.guarded += 1
                        continue
                    bad.add(h)
                    source[h] = name
        # threat-intel domain lists (guardian_addons/intel.py). A feed mistake must never block a popular
        # site: entries whose registered domain is on the popular list are dropped (shared hosting excepted,
        # where every subdomain is a different customer).
        for path in sorted(self.dir.glob("intel_*.txt")):
            label = path.stem[6:].replace("_", " ")
            for h in self.parse_hosts(path.read_text(errors="replace")):
                if self._guarded(h):
                    self.guarded += 1
                    continue
                if h not in bad:
                    bad.add(h)
                    source[h] = label
        custom = self.dir / "custom_block.txt"
        if custom.exists():
            hosts = self.parse_hosts(custom.read_text(errors="replace"))
            bad |= hosts
            source.update({h: "your block list" for h in hosts})
        self.bad_hosts, self.bad_source = bad, source

    def _load_popular(self) -> None:
        path = self.dir / "tranco.txt"
        if path.exists():
            popular = {line.strip() for line in path.read_text().splitlines() if line.strip()}
            if popular:
                self.popular = popular | set(FALLBACK_POPULAR)
        allow = self.dir / "custom_allow.txt"
        self.custom_allow = self.parse_hosts(allow.read_text()) if allow.exists() else set()

    def load_local(self) -> None:
        self._load_popular()
        self._load_threats()
        log.info("Feeds loaded: %d known-bad hosts, %d popular domains", len(self.bad_hosts), len(self.popular))

    # -- hash pinning (#31) ---------------------------------------------
    def _pins_path(self) -> Path:
        return self.dir / "list_pins.json"

    def _load_pins(self) -> dict[str, dict]:
        import json
        try:
            return json.loads(self._pins_path().read_text())
        except (OSError, ValueError):
            return {}

    def _save_pins(self) -> None:
        import json
        try:
            self._pins_path().write_text(json.dumps(self.pins))
        except OSError:
            log.warning("could not write feed pins")

    def accept_list(self, url: str, text: str, hosts: set[str]) -> tuple[bool, str]:
        """#31: accept a downloaded list unless its hash changed AND it either lost more than
        PIN_DROP_FRACTION of its entries or now contains a host the node itself must reach. On refusal the
        previous copy is kept and the refusal is recorded. Pins update on acceptance."""
        import hashlib
        sha = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
        count = len(hosts)
        pin = self.pins.get(url)
        if pin and pin.get("sha256") != sha:
            essential = sorted(hosts & FEED_ESSENTIAL)
            dropped = count < pin.get("entries", 0) * (1 - PIN_DROP_FRACTION)
            if essential or dropped:
                reason = (f"contains hosts the node needs ({', '.join(essential[:3])})" if essential
                          else f"entry count fell from {pin.get('entries')} to {count}")
                log.warning("feed %s REFUSED and previous copy kept: %s", url, reason)
                self.pins[url] = {**pin, "refused": True, "reason": reason, "refused_ts": time.time()}
                self._save_pins()
                return False, reason
        self.pins[url] = {"sha256": sha, "entries": count, "ts": time.time(), "refused": False, "reason": ""}
        self._save_pins()
        return True, ""

    def pin_view(self) -> list[dict]:
        """For the admin lists view: each pinned feed's short hash, entry count and whether it was refused."""
        return [{"url": u, "sha256": p.get("sha256", "")[:16], "entries": p.get("entries"),
                 "ts": p.get("ts"), "refused": bool(p.get("refused")), "reason": p.get("reason", "")}
                for u, p in self.pins.items()]

    # -- downloading ----------------------------------------------------
    async def refresh(self) -> None:
        if self.s.offline or self.client is None:
            return
        for name, url in THREAT_FEEDS.items():
            pin_url = url
            if "{key}" in url:
                key = abusech_key()
                if not key:
                    log.info("%s skipped: it needs the free abuse.ch key (Quick setup: abuse.ch key)", name)
                    continue
                pin_url, url = url.replace("{key}", "<key>"), url.replace("{key}", key)
            try:
                r = await self.client.get(url, timeout=60, follow_redirects=True)
                r.raise_for_status()
                if name == "urlhaus":
                    hosts = urlhaus_hosts_from_csv(r.text)
                    body = "\n".join(sorted(hosts)) + "\n"          # stored one host per line (parse_hosts reads it)
                else:
                    hosts = self.parse_urls(r.text) if name == "openphish" else self.parse_hosts(r.text)
                    body = r.text
                ok, reason = self.accept_list(pin_url, body, hosts)
                if ok:
                    (self.dir / f"{name}.txt").write_text(body)
                else:
                    log.warning("Kept previous %s list: %s", name, reason)
            except httpx.HTTPStatusError as exc:     # never the URL: for abuse.ch it carries the key
                log.warning("Could not download %s: HTTP %s", name, exc.response.status_code)
            except httpx.HTTPError as exc:
                log.warning("Could not download %s: %s", name, type(exc).__name__)
        tranco = self.dir / "tranco.txt"
        if not tranco.exists() or time.time() - tranco.stat().st_mtime > 7 * 86400:
            try:
                r = await self.client.get(TRANCO_URL, timeout=120, follow_redirects=True)
                r.raise_for_status()
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    raw = z.read(z.namelist()[0]).decode()
                top = [row[1].strip().lower() for row, _ in
                       zip(csv.reader(io.StringIO(raw)), range(self.s.tranco_top_n)) if len(row) > 1]
                body = "\n".join(d for d in top if d not in domains.SHARED_HOSTING)
                ok, reason = self.accept_list(TRANCO_URL, body, set(top))
                if ok:
                    tranco.write_text(body)
                else:
                    log.warning("Kept previous popular-site list: %s", reason)
            except (httpx.HTTPError, zipfile.BadZipFile, IndexError) as exc:
                log.warning("Could not download the popular-site list: %s", exc)
        await asyncio.to_thread(self.load_local)
        self.updated_at = time.time()

    async def refresh_loop(self, on_refresh=None) -> None:
        while True:
            await self.refresh()
            if on_refresh:
                on_refresh()
            await asyncio.sleep(self.s.feeds_refresh_hours * 3600)
