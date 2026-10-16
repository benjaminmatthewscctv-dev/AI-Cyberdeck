"""Reach (#28, #10): the one-time iOS DoH profile link, the .mobileconfig, and the landline guide."""
from features_harness import DEV, build
from guardian.guardian_features import reach
from guardian.guardian_features.reach import mobileconfig


def test_mobileconfig_shape():
    xml = mobileconfig("laptop-r4uvue36.tail06adb8.ts.net", "gd_sometoken")
    assert "com.apple.dnsSettings.managed" in xml and "<string>HTTPS</string>" in xml
    assert "https://laptop-r4uvue36.tail06adb8.ts.net/dns-query/gd_sometoken" in xml
    assert "OnDemandRules" in xml and xml.startswith("<?xml")


def test_profile_mint_and_one_time_download(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, reach)
    assert c.post("/api/f/ios/profile").status_code == 401                         # device token required
    r = c.post("/api/f/ios/profile", headers=DEV).json()
    assert r["url"].startswith("/app/guardian-dns.mobileconfig?t=") and r["expires"] > 0
    url = r["url"]
    first = c.get(url)
    assert first.status_code == 200 and first.headers["content-type"].startswith("application/x-apple-aspen-config")
    assert "/dns-query/" in first.text and "OnDemandRules" in first.text
    assert c.get(url).status_code == 410                                           # one-time: already used
    assert c.get("/app/guardian-dns.mobileconfig?t=iop_nope").status_code == 404   # unknown token


def test_landline_guide(tmp_path):
    c, admin, store, sent, deps, _ = build(tmp_path, reach)
    g = c.get("/api/f/reach/landline", headers=DEV).json()
    assert g["steps"] and any("Google Voice" in s["text"] for s in g["steps"])
    assert any(i["id"] == "landline_covered" for i in g["checklist"])
    assert admin.get("/api/f/reach/landline").status_code == 200
    assert reach.summary(store, "home")["reach"]["ios_profiles_installed"] == 0
