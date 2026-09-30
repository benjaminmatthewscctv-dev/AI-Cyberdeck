"""Feed pullers for the accuracy harness.

Positives (real phishing / malware URLs):
    PhishTank  https://data.phishtank.com/data/online-valid.csv     (free; an app key raises rate limits)
    OpenPhish  https://openphish.com/feed.txt                          (community feed, refreshed ~12 h)
    URLhaus    https://urlhaus.abuse.ch/downloads/csv_recent/          (malware distribution URLs)
Negatives (legitimate sites):
    Tranco     https://tranco-list.eu/top-1m.csv.zip                   (research-grade popularity list)

Every feed is cached under corpus/data/<name>.<ext>; `pull` refreshes only what is older than
--max-age hours. Phishing URLs die in hours, so run `pull` right before `score` when you want live
page content. Everything else in the harness works from the cache with no network at all.
"""
from __future__ import annotations

import csv
import io
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

DATA = Path(__file__).resolve().parent / "data"
UA = "GuardianCorpusHarness/1.0 (+https://github.com/; research use)"


@dataclass
class Sample:
    url: str
    label: int            # 1 = phish/malware, 0 = legitimate
    source: str
    meta: dict


def _fresh(path: Path, max_age_h: float) -> bool:
    return path.exists() and (time.time() - path.stat().st_mtime) < max_age_h * 3600


def _get(client: httpx.Client, url: str, path: Path, **kw) -> bytes:
    r = client.get(url, headers={"User-Agent": UA}, follow_redirects=True, timeout=60, **kw)
    r.raise_for_status()
    path.write_bytes(r.content)
    return r.content


# ---------------------------------------------------------------- pull
def pull(names: list[str] | None = None, max_age_h: float = 6, phishtank_key: str | None = None) -> dict[str, str]:
    DATA.mkdir(parents=True, exist_ok=True)
    names = names or ["phishtank", "openphish", "urlhaus", "tranco"]
    status: dict[str, str] = {}
    with httpx.Client() as c:
        if "phishtank" in names:
            p = DATA / "phishtank.csv"
            if _fresh(p, max_age_h):
                status["phishtank"] = "cached"
            else:
                url = (f"https://data.phishtank.com/data/{phishtank_key}/online-valid.csv" if phishtank_key
                       else "https://data.phishtank.com/data/online-valid.csv")
                try:
                    _get(c, url, p)
                    status["phishtank"] = "downloaded"
                except httpx.HTTPError as e:
                    status["phishtank"] = f"failed: {e}"
        if "openphish" in names:
            p = DATA / "openphish.txt"
            if _fresh(p, max_age_h):
                status["openphish"] = "cached"
            else:
                try:
                    _get(c, "https://openphish.com/feed.txt", p)
                    status["openphish"] = "downloaded"
                except httpx.HTTPError as e:
                    status["openphish"] = f"failed: {e}"
        if "urlhaus" in names:
            p = DATA / "urlhaus.csv"
            if _fresh(p, max_age_h):
                status["urlhaus"] = "cached"
            else:
                try:
                    _get(c, "https://urlhaus.abuse.ch/downloads/csv_recent/", p)
                    status["urlhaus"] = "downloaded"
                except httpx.HTTPError as e:
                    status["urlhaus"] = f"failed: {e}"
        if "tranco" in names:
            p = DATA / "tranco.csv"
            if _fresh(p, 24 * 7):
                status["tranco"] = "cached"
            else:
                try:
                    raw = _get(c, "https://tranco-list.eu/top-1m.csv.zip", DATA / "tranco.zip")
                    with zipfile.ZipFile(io.BytesIO(raw)) as z:
                        name = next(n for n in z.namelist() if n.endswith(".csv"))
                        p.write_bytes(z.read(name))
                    status["tranco"] = "downloaded"
                except (httpx.HTTPError, zipfile.BadZipFile, StopIteration) as e:
                    status["tranco"] = f"failed: {e}"
    return status


# ---------------------------------------------------------------- load
def load_phishtank(path: Path = DATA / "phishtank.csv", limit: int | None = None) -> list[Sample]:
    if not path.exists():
        return []
    out = []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            if row.get("verified", "yes").lower() != "yes":
                continue
            out.append(Sample(row["url"], 1, "phishtank", {"target": row.get("target", ""), "id": row.get("phish_id", "")}))
            if limit and len(out) >= limit:
                break
    return out


def load_openphish(path: Path = DATA / "openphish.txt", limit: int | None = None) -> list[Sample]:
    if not path.exists():
        return []
    lines = [l.strip() for l in path.read_text(errors="replace").splitlines() if l.strip() and not l.startswith("#")]
    return [Sample(u, 1, "openphish", {}) for u in lines[:limit]]


def load_urlhaus(path: Path = DATA / "urlhaus.csv", limit: int | None = None) -> list[Sample]:
    if not path.exists():
        return []
    out = []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        rows = [l for l in f if not l.startswith("#")]
    for row in csv.reader(rows):
        if len(row) < 7 or row[0] == "id":
            continue
        # id,dateadded,url,url_status,last_online,threat,tags,urlhaus_link,reporter
        out.append(Sample(row[2], 1, "urlhaus", {"threat": row[5], "tags": row[6], "status": row[3]}))
        if limit and len(out) >= limit:
            break
    return out


def load_tranco(path: Path = DATA / "tranco.csv", top: int = 10000, skip: int = 0) -> list[Sample]:
    if not path.exists():
        return []
    out = []
    with path.open(newline="", encoding="utf-8", errors="replace") as f:
        for i, row in enumerate(csv.reader(f)):
            if i < skip or len(row) < 2:
                continue
            out.append(Sample("https://" + row[1].strip() + "/", 0, "tranco", {"rank": int(row[0])}))
            if len(out) >= top:
                break
    return out


def load_local(path: Path, label: int, source: str = "local") -> list[Sample]:
    """One URL per line, '#' comments. For your own held-out sets (e.g. bank sites your users actually visit)."""
    if not path.exists():
        return []
    return [Sample(l.strip(), label, source, {}) for l in path.read_text().splitlines()
            if l.strip() and not l.lstrip().startswith("#")]


def load_all(pos_limit: int | None = None, tranco_top: int = 10000, extra_pos: Path | None = None,
             extra_neg: Path | None = None) -> list[Sample]:
    samples = load_phishtank(limit=pos_limit) + load_openphish(limit=pos_limit) + load_urlhaus(limit=pos_limit)
    samples += load_tranco(top=tranco_top)
    if extra_pos:
        samples += load_local(extra_pos, 1, "local-phish")
    if extra_neg:
        samples += load_local(extra_neg, 0, "local-legit")
    # dedupe by URL, first source wins
    seen, out = set(), []
    for s in samples:
        if s.url not in seen:
            seen.add(s.url)
            out.append(s)
    return out
