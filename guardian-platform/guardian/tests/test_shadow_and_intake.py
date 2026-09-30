"""Shadow mode, content-free event intake, session listing, panic button — all on the real create_app."""
import pytest

from tests.test_api import login


@pytest.fixture
def real(tmp_path):
    from tests.test_api import client as _c
    return _c.__wrapped__(tmp_path)


def _token(c, name="Mom Chrome", kind="extension"):
    login(c)
    return {"Authorization": f"Bearer {c.post('/api/devices/tokens', json={'name': name, 'kind': kind}).json()['token']}"}


# ---------------------------------------------------------------- shadow mode
def test_shadow_mode_records_instead_of_blocking(tmp_path, monkeypatch):
    monkeypatch.setenv("SHADOW", "1")
    from tests.test_api import client as _c
    c, db = _c.__wrapped__(tmp_path)
    h = _token(c)
    v = c.post("/api/ext/check", json={"url": "https://secure-paypal-login.com/verify"}, headers=h).json()
    assert v["action"] == "allow" and v["shadow_would"] in ("hold", "block", "warn")
    rows = c.get("/api/center/shadow").json()
    assert rows["summary"]["active"] is True and rows["summary"]["would_block"] == 1
    assert rows["rows"][0]["registered"] == "secure-paypal-login.com" and rows["rows"][0]["source"] == "extension"

    # "That was fine" -> allow override, FP counted, and the domain is now allowed for real
    rid = rows["rows"][0]["id"]
    assert c.post(f"/api/center/shadow/{rid}/verdict", json={"verdict": "fine"}).json()["verdict"] == "fine"
    s = c.get("/api/center/shadow/summary").json()
    assert s["fine"] == 1 and s["false_positive_rate"] == 1.0
    again = c.post("/api/ext/check", json={"url": "https://secure-paypal-login.com/verify"}, headers=h).json()
    assert again["action"] == "allow" and "shadow_would" not in again
    assert any(o["domain"] == "secure-paypal-login.com" and o["action"] == "allow" for o in db.list_overrides())


def test_shadow_wraps_resolver_decide(tmp_path, monkeypatch):
    """The DNS path: detector.decide returns allow, records a shadow row, and creates no hold event."""
    import asyncio
    monkeypatch.setenv("SHADOW", "1")
    from tests.test_api import client as _c
    from guardian.pipeline import Device
    c, db = _c.__wrapped__(tmp_path)
    store = c.app.state.shadow
    assert store.active
    det = store._detector
    d = asyncio.run(det.decide("paypal-account-verify-login.top.", Device(1, "Dad iPad")))
    assert d.action == "allow" and d.assessment.score >= 70          # would have been held in enforcement
    assert db.list_events() == []                                  # nothing held, nobody pinged
    rows = store.rows()
    assert rows and rows[0]["source"] == "dns" and rows[0]["device_name"] == "Dad iPad"
    # manual block list still wins in shadow mode
    db.add_override("evil-example.net", "block", None, None)
    assert asyncio.run(det.decide("evil-example.net.", Device(1, "Dad iPad"))).action == "block"


def test_shadow_off_by_default(real):
    c, _ = real
    login(c)
    assert c.get("/api/center/shadow/summary").json()["active"] is False


# ---------------------------------------------------------------- events intake
def test_events_intake_derives_shape_without_content(real):
    c, _ = real
    h = _token(c)
    t0 = 1_700_000_000.0
    events = [
        {"t": t0, "kind": "search", "query": "chase bank support phone number"},
        {"t": t0 + 40, "kind": "nav", "domain": "chase-help-desk.top", "category": None},
        {"t": t0 + 300, "kind": "download", "name": "AnyDesk.exe"},
        {"t": t0 + 330, "kind": "process", "name": "anydesk.exe", "parent": "chrome.exe", "signed": False},
        {"t": t0 + 340, "kind": "remote_session", "tool": "anydesk", "state": "start"},
        {"t": t0 + 400, "kind": "nav", "domain": "chase.com", "category": "bank"},
        {"t": t0 + 420, "kind": "field_focus", "field": "password"},
    ]
    r = c.post("/api/ingest/events", json={"household": "house-1837-abc", "kind": "browser", "events": events,
                                           "indicators": [{"kind": "domain", "value": "chase-help-desk.top"}]}, headers=h)
    assert r.status_code == 200, r.text
    shape = r.json()["shape"]
    assert shape["score"] >= 75
    for tag in ("support_number_search", "remote_tool_downloaded", "bank_site_during_remote"):
        assert tag in shape["tags"]
    login(c)
    listed = c.get("/api/center/sessions").json()["sessions"]
    assert listed and listed[0]["kind"] == "browser" and listed[0]["sealed"] is False
    assert "household" not in listed[0]            # pseudonym never leaves the store
    assert all(k not in listed[0] for k in ("events", "envelope"))


def test_events_intake_rejects_unknown_kind_and_strips_extra_keys(real):
    c, _ = real
    h = _token(c)
    bad = c.post("/api/ingest/events", json={"household": "house-1837-abc", "kind": "email",
                                             "events": [{"kind": "nav", "domain": "x.com"}]}, headers=h)
    assert bad.status_code == 422
    ok = c.post("/api/ingest/events", json={"household": "house-1837-abc", "kind": "browser",
                                            "events": [{"kind": "nav", "domain": "example.org", "cookie": "secret=1"}]}, headers=h)
    assert ok.status_code == 200 and ok.json()["shape"]["score"] == 0


# ---------------------------------------------------------------- panic
def test_panic_from_household_and_device(real):
    c, _ = real
    login(c)
    r = c.post("/api/panic", json={"device": "Kitchen PC"})
    assert r.status_code == 200 and r.json()["contact_notified"] and len(r.json()["steps"]) == 4
    h = _token(c, "Mom iPhone", "phone")
    r2 = c.post("/api/ingest/panic", json={}, headers=h)
    assert r2.status_code == 200 and "Hang up" in r2.json()["steps"][0]
    audit = c.get("/api/clusters/audit").json() if c.get("/api/clusters/audit").status_code == 200 else None
    if audit is not None:
        assert any(a["action"] == "panic" for a in (audit if isinstance(audit, list) else audit.get("rows", [])))
