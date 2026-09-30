import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "guardian"))

from guardian.guardian_addons import sealed  # noqa: E402
from sentinel.baseline import Baseline  # noqa: E402
from sentinel.collector import NavFeed  # noqa: E402
from sentinel.config import Config  # noqa: E402
from sentinel.rules import RuleState, categorize  # noqa: E402
from sentinel.session import Session, Submitter, build_submission  # noqa: E402


def test_categorize_money_sites():
    assert categorize("www.regions.com") == "bank"
    assert categorize("secure.chase.com") == "bank"
    assert categorize("www.coinbase.com") == "crypto"
    assert categorize("www.paypal.com") == "payment"
    assert categorize("www.amazon.com", "https://www.amazon.com/gift-cards/b/") == "gift"
    assert categorize("www.amazon.com", "https://www.amazon.com/dp/B0") is None
    assert categorize("redstonefcu.org") == "bank"
    assert categorize("www.wikipedia.org") is None


def test_hard_rules_fire_regardless_of_baseline():
    b = Baseline(started=0)                          # learning window long over
    r = RuleState(b)
    ev, trig = r.evaluate({"t": 1, "kind": "process", "pid": 9, "name": "anydesk.exe", "path": "C:/dl/AnyDesk.exe",
                           "parent": "chrome.exe", "signed": False})
    assert trig == "open" and ev[0]["rule"] == "H1+H3" and any(e.get("unsigned") for e in ev)
    assert r.remote_active()
    ev, trig = r.evaluate({"t": 2, "kind": "nav", "domain": "www.regions.com", "url": "https://www.regions.com/"})
    assert trig == "danger" and any(e.get("rule") == "H4" for e in ev)
    assert r.capture_candidate({"kind": "process", "name": "anydesk.exe", "signed": False}) == "anydesk"


def test_usual_remote_tool_is_quiet_but_bank_rule_still_fires():
    b = Baseline(started=time.time())                # learning now
    for _ in range(3):
        b.observe({"t": time.time(), "kind": "process", "name": "teamviewer.exe", "signed": True, "signer": "TeamViewer"})
    r = RuleState(b)
    _, trig = r.evaluate({"t": 1, "kind": "process", "pid": 1, "name": "teamviewer.exe", "parent": "explorer.exe", "signed": True})
    assert trig is None                              # their IT uses it: no session on its own
    assert r.capture_candidate({"kind": "process", "name": "teamviewer.exe", "signed": True}) is None
    _, trig = r.evaluate({"t": 2, "kind": "nav", "domain": "www.chase.com"})
    assert trig == "danger"                          # ...but bank during remote is never normal


def test_baseline_learns_then_flags_new_unsigned_program():
    b = Baseline(started=time.time(), learn_days=14)
    assert b.observe({"t": time.time(), "kind": "process", "name": "notepad.exe", "signed": True}) == []
    b.started = 0                                    # learning over
    assert b.observe({"t": time.time(), "kind": "process", "name": "notepad.exe", "signed": True}) == []
    a = b.observe({"t": time.time(), "kind": "process", "name": "svchost32.exe", "signed": False})
    assert a and a[0]["what"] == "new_program" and a[0]["severity"] == "high"
    a = b.observe({"t": time.time(), "kind": "nav", "domain": "www.coinbase.com", "category": "crypto"})
    assert a and a[0]["what"] == "new_money_site"
    assert b.summary()["unsigned_apps"] == 1


def test_session_builds_sealed_submission(tmp_path, monkeypatch):
    priv, pub = sealed.generate_keypair()
    cfg = Config(server="https://box.test", token="gd_x", analysis_public_key=pub, analysis_key_fp=sealed.fingerprint(pub))
    s = Session(opened=1000.0)
    for e in [{"t": 1000, "kind": "search", "query": "norton refund phone number 256-555-0199", "rule": "H7"},
              {"t": 1100, "kind": "download", "name": "UltraViewer_setup.exe", "rule": "H5"},
              {"t": 1150, "kind": "process", "name": "ultraviewer_desktop.exe", "path": "C:/Users/mom/Downloads/UltraViewer_setup.exe",
               "parent": "msedge.exe", "signed": False, "rule": "H1+H3", "cmdline": "ultraviewer --id 4111111111111111"},
              {"t": 1300, "kind": "nav", "domain": "www.regions.com", "category": "bank", "rule": "H4"}]:
        s.add(e)
    s.capture = b"\xff\xd8fakejpeg"
    sub = build_submission(cfg, s)
    assert sub.score >= 75 and "bank_site_during_remote" in sub.tags and "remote_tool_unsigned" in sub.tags
    assert {"kind": "tool", "value": "ultraviewer"} in sub.indicators
    body = sub.body()
    assert body["envelope"] and body["envelope_fp"] == sealed.fingerprint(pub)
    import base64
    inner = json.loads(sealed.open_sealed(priv, base64.b64decode(body["envelope"])))
    assert inner["capture_jpeg_b64"] and inner["shape"]["score"] == sub.score
    joined = json.dumps(inner["events"])
    assert "4111111111111111" not in joined and "256-555-0199" not in joined     # redacted before sealing
    assert "[CARD]" in joined and "[PHONE]" in joined


def test_submitter_shadow_logs_and_enforce_spools_on_failure(tmp_path):
    cfg = Config(server="https://127.0.0.1:9", token="gd_x", mode="shadow")
    s = Session(opened=1.0); s.add({"t": 1, "kind": "download", "name": "AnyDesk.exe", "rule": "H5"})
    sub = build_submission(cfg, s)
    st = Submitter(cfg, tmp_path)
    assert st.submit(sub) == {"ok": True, "shadow": True}
    rec = json.loads((tmp_path / "sessions.log").read_text().splitlines()[0])
    assert "envelope" not in rec and rec["tags"] == ["remote_tool_downloaded"]
    cfg.mode = "enforce"
    r = st.submit(sub)
    assert r["ok"] is False and "spooled" in r and list((tmp_path / "spool").glob("*.json"))
    assert st.flush_spool() == 0                      # still unreachable, stays spooled


def test_navfeed_normalizes_and_redacts():
    ev = NavFeed.normalize({"kind": "nav", "url": "https://bad.example/login?ssn=412-55-6789", "title": "Sign in - John Smith"})
    assert ev["domain"] == "bad.example" and "412-55-6789" not in ev["url"]
    assert NavFeed.normalize({"kind": "field_focus", "field": "password"})["field"] == "password"
    assert NavFeed.normalize({"kind": "field_focus", "field": "email"})["field"] == "other"
    assert NavFeed.normalize({"kind": "bogus"}) is None


def test_navfeed_listener_roundtrip():
    import httpx
    got = []
    f = NavFeed(18377, got.append, "s3cret-hook")
    f.start()
    try:
        h = {"X-Guardian-Hook": "s3cret-hook"}
        r = httpx.post("http://127.0.0.1:18377/event", json={"kind": "search", "query": "microsoft support number"}, headers=h)
        assert r.status_code == 204 and got[0]["kind"] == "search"
        assert httpx.post("http://127.0.0.1:18377/other", json={}, headers=h).status_code == 404
        # a web page on this PC has no secret, and a text/plain form post cannot smuggle JSON either
        assert httpx.post("http://127.0.0.1:18377/event", json={"kind": "download", "name": "AnyDesk.exe"}).status_code == 403
        assert httpx.post("http://127.0.0.1:18377/event", content='{"kind":"search","query":"x"}',
                          headers={**h, "content-type": "text/plain"}).status_code == 403
        assert httpx.options("http://127.0.0.1:18377/event").status_code == 404
        assert "access-control-allow-origin" not in httpx.options("http://127.0.0.1:18377/event").headers
        assert len(got) == 1
    finally:
        f.stop()


def test_support_search_alone_does_not_open_a_session():
    b = Baseline(started=0)
    r = RuleState(b)
    ev, trig = r.evaluate({"t": 1, "kind": "search", "query": "cancel netflix"})
    assert trig is None and ev[0].get("rule") == "H7"
    r.evaluate({"t": 2, "kind": "process", "pid": 9, "name": "anydesk.exe", "path": "C:/dl/AnyDesk.exe", "parent": "explorer.exe", "signed": True})
    _, trig = r.evaluate({"t": 3, "kind": "search", "query": "microsoft support phone number"})
    assert trig == "open"                            # ...but with a remote tool live it does


def test_spool_flush_never_duplicates(tmp_path):
    cfg = Config(server="https://127.0.0.1:9", token="gd_x", mode="enforce")
    st = Submitter(cfg, tmp_path)
    (tmp_path / "spool" / "1.json").write_text(json.dumps({"household": "h_x", "kind": "desktop", "tags": [], "score": 1}))
    assert st.flush_spool() == 0
    assert [p.name for p in (tmp_path / "spool").glob("*")] == ["1.json"]
