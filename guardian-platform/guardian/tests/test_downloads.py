"""Download guard server half (#13): store a scan, decide, first-day watch, final; APK permission scoring."""
from features_harness import DAD, DEV, build
from guardian.guardian_features import downloads
from guardian.guardian_features.downloads import score_apk

ANALYZE_DANGER = {
    "name": "setup.exe", "size": 1234, "sha256": "a" * 64, "kind": "exe", "claimed": "exe", "score": 85,
    "verdict": "danger", "hard": True, "advice": "Delete it.",
    "findings": [{"what": "Not signed", "detail": "No publisher.", "weight": 30}],
    "expected_hosts": ["updates.vendor.example"], "ips": [], "machine": "DEN-PC",
    "origin_url": "https://downloads.vendor.example/setup.exe",
}
ANALYZE_SAFE = {"name": "tool.exe", "size": 2048, "sha256": "b" * 64, "kind": "exe", "score": 10, "verdict": "safe",
                "findings": [], "expected_hosts": ["vendor.example"], "advice": "Nothing stood out.",
                "machine": "DEN-PC", "origin_url": "https://downloads.vendor.example/tool.exe"}


def test_scan_danger_alerts_and_stores(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, downloads)
    r = c.post("/api/f/downloads/scan", json=ANALYZE_DANGER, headers=DEV).json()
    assert set(r) >= {"id", "verdict", "advice"} and r["verdict"] == "danger"
    assert sent and sent[-1][3] is True and "dangerous download" in sent[-1][2]            # circle alert, escalated
    row = c.get("/api/f/downloads", headers=DEV).json()["downloads"][0]
    assert row["name"] == "setup.exe" and row["kind"] == "exe" and row["verdict"] == "danger"
    assert {"id", "ts", "machine", "name", "kind", "score", "verdict", "findings", "advice", "decision",
            "watch_until", "flagged_hosts", "final"} <= set(row)


def test_decision_watch_observed_and_final(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, downloads)
    rid = c.post("/api/f/downloads/scan", json=ANALYZE_SAFE, headers=DEV).json()["id"]
    d = c.post(f"/api/f/downloads/{rid}/decision", json={"decision": "keep"}, headers=DEV).json()
    assert d["decision"] == "keep" and d["watch_until"]
    # an expected host (from the file) and the origin host raise no flag
    r = c.post(f"/api/f/downloads/{rid}/observed", json={"hosts": ["vendor.example"]}, headers=DEV).json()
    assert r["flagged_hosts"] == []
    # a host the file never mentioned -> flagged + escalated ask
    sent.clear()
    r = c.post(f"/api/f/downloads/{rid}/observed", json={"hosts": ["sketchy-c2.example", "1.2.3.4"]}, headers=DEV).json()
    assert set(r["flagged_hosts"]) == {"sketchy-c2.example", "1.2.3.4"} and r["ask"] is True
    assert sent and sent[-1][3] is True and "never mentioned" in sent[-1][2]
    # the same host again is not re-flagged
    assert c.post(f"/api/f/downloads/{rid}/observed", json={"hosts": ["sketchy-c2.example"]}, headers=DEV).json()["flagged_hosts"] == []
    fin = c.post(f"/api/f/downloads/{rid}/final", json={"decision": "uninstall"}, headers=DEV).json()
    assert fin["final"] == "uninstall"
    assert c.get("/api/f/downloads", headers=DEV).json()["downloads"][0]["watching"] is False


def test_origin_host_is_expected(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, downloads)
    rid = c.post("/api/f/downloads/scan", json=ANALYZE_DANGER, headers=DEV).json()["id"]
    c.post(f"/api/f/downloads/{rid}/decision", json={"decision": "keep"}, headers=DEV)
    # both the in-file expected host and the download origin are not flagged
    r = c.post(f"/api/f/downloads/{rid}/observed", json={"hosts": ["vendor.example"]}, headers=DEV).json()
    assert r["flagged_hosts"] == []


def test_apk_permission_scoring():
    v = score_apk("com.evil.app", ["android.permission.BIND_ACCESSIBILITY_SERVICE",
                                    "android.permission.SYSTEM_ALERT_WINDOW"], "com.android.packageinstaller", False)
    assert v["verdict"] == "danger" and v["kind"] == "apk"
    assert any("screen" in f["what"].lower() for f in v["findings"])
    v2 = score_apk("com.good.app", ["android.permission.INTERNET", "android.permission.CAMERA"],
                   "com.android.vending", True)
    assert v2["verdict"] == "safe"


def test_apk_scan_through_route(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, downloads)
    body = {"name": "com.sms.stealer", "kind": "apk", "machine": "moms-phone", "installer": "unknown",
            "signed_by_store": False,
            "permissions": ["android.permission.BIND_ACCESSIBILITY_SERVICE", "android.permission.READ_SMS"]}
    r = c.post("/api/f/downloads/scan", json=body, headers=DEV).json()
    assert r["verdict"] == "danger"
    row = c.get("/api/f/downloads", headers=DEV).json()["downloads"][0]
    assert row["kind"] == "apk" and row["machine"] == "moms-phone"
    s = downloads.summary(store, "home")["downloads"]
    assert s["quarantined"] >= 1
