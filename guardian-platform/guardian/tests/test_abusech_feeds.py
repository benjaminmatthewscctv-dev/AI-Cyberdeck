"""abuse.ch feeds (URLhaus, ThreatFox) after the 2025 change: every download needs the account's Auth-Key. Without
a key they are skipped quietly; with one, URLhaus comes from the keyed CSV export and ThreatFox from the API. The key
never reaches the logs or the saved feed pins. No network: an httpx mock transport."""
import asyncio
import json
import logging
from types import SimpleNamespace

import httpx

from guardian.feeds import FeedStore, urlhaus_hosts_from_csv


def ours(caplog) -> str:
    """Guardian's own log lines (main.py keeps httpx's request log at WARNING, so its URLs never reach the log)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("guardian"))


KEY = "abc123secretkey456"
CSV = ("# URLhaus recent\n# id,dateadded,url,url_status,last_online,threat,tags,urlhaus_link,reporter\n"
       + "".join(f'"{i}","2026-11-08 10:00:00","http://bad{i}.example/x.exe","online","","malware_download","",'
                 f'"https://urlhaus.abuse.ch/url/{i}/","r"\n' for i in range(12))
       + '"99","2026-11-08","http://203.0.113.9/a","online","","x","","",""\n')


def store(tmp_path, handler):
    s = SimpleNamespace(data_dir=tmp_path, offline=False, tranco_top_n=10)
    fs = FeedStore(s, httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    (fs.dir / "tranco.txt").write_text("example.com\n")         # fresh: no Tranco download in these tests
    return fs


def test_csv_parsing_keeps_hosts_not_ips():
    hosts = urlhaus_hosts_from_csv(CSV)
    assert "bad3.example" in hosts and len(hosts) == 12 and not any(h.startswith("203.") for h in hosts)


def test_without_a_key_urlhaus_is_skipped(tmp_path, monkeypatch):
    monkeypatch.delenv("ABUSECH_AUTH_KEY", raising=False)
    monkeypatch.delenv("MALWAREBAZAAR_KEY", raising=False)
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, text="https://phish.example/login\n" * 3)
    asyncio.run(store(tmp_path, handler).refresh())
    assert not any("abuse.ch" in u for u in seen)


def test_with_a_key_urlhaus_loads_and_the_key_stays_secret(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("MALWAREBAZAAR_KEY", KEY)
    seen = []

    def handler(req):
        seen.append(str(req.url))
        if "urlhaus-api.abuse.ch" in str(req.url):
            return httpx.Response(200, text=CSV)
        return httpx.Response(503)                                # openphish down: logged without its URL
    fs = store(tmp_path, handler)
    with caplog.at_level(logging.INFO):
        asyncio.run(fs.refresh())
    assert any(f"/exports/{KEY}/recent.csv" in u for u in seen)
    assert "bad5.example" in (fs.dir / "urlhaus.txt").read_text()
    fs.reload() if hasattr(fs, "reload") else fs._load_threats()
    assert "bad5.example" in fs.bad_hosts
    assert KEY not in ours(caplog)
    assert KEY not in json.dumps(fs.pins) and any("<key>" in u for u in fs.pins)
    # a refused download (wrong key) logs the status only
    caplog.clear()
    fs2 = store(tmp_path / "b", lambda req: httpx.Response(401, text="unauthorised"))
    with caplog.at_level(logging.WARNING):
        asyncio.run(fs2.refresh())
    assert "HTTP 401" in ours(caplog) and KEY not in ours(caplog)
