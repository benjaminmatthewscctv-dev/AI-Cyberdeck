"""Part 8 module B: Identity Shield tools. Header forensics on realistic (synthetic) header fixtures, phone-number
intelligence, the "what is this?" identifier, Wayback / CheckPhish link signals, urlscan unlisted, MetaDefender for
the download guard, email aliases (SimpleLogin + addy.io) with the presence step-up, Quick setup keys, the catalog.
Every HTTP call goes to an injected fake transport; an unexpected host fails the test. Nothing touches the network."""
import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import Header, HTTPException

from features_harness import DAD, DEV, build
from guardian import filescan
from guardian.guardian_addons import quicksetup as qmod
from guardian.guardian_features import api as fapi, downloads, exposure, shield_tools as st
from guardian.guardian_features.checker import Checker

FIX = Path(__file__).parent / "fixtures" / "shield"
NOW = 1792800000.0                                   # 2026-10-25-ish, fixed clock for the Wayback maths
SL_KEY = "slkey0123456789abcdefABCDEF"
ADDY_KEY = "addy0123456789abcdefABCDEFxyz"
MD_KEY = "0123456789abcdef0123456789abcdef"
TW_SID, TW_TOKEN = "AC" + "a" * 32, "b" * 32
URLSCAN_KEY = "12345678-90ab-cdef-1234-567890abcdef"
CP_KEY = "checkphishkey0123456789"
BAD_HASH = "a" * 64
UNKNOWN_HASH = "b" * 64


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


class FakeNet:
    """Every outside service this module may call. Records each request; an unknown host is a test failure."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.wayback: dict[str, str] = {}          # domain -> CDX JSON text
        self.cp_disposition = "phish"
        self.urlscan_ready = False
        self.sl_aliases: dict[str, dict] = {}
        self.addy_aliases: dict[str, dict] = {}
        self.twilio_type = "nonFixedVoip"

    def seen(self, host: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.host == host]

    def text_seen(self) -> str:
        return "\n".join(f"{r.method} {r.url} {r.content.decode(errors='replace')}" for r in self.requests)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        u, host = request.url, request.url.host
        body = json.loads(request.content) if request.content else {}
        if host == "web.archive.org":
            dom = u.params.get("url")
            return httpx.Response(200, text=self.wayback.get(dom, "[]"))
        if host == "lookups.twilio.com":
            auth = request.headers.get("authorization", "")
            assert auth == "Basic " + base64.b64encode(f"{TW_SID}:{TW_TOKEN}".encode()).decode()
            return httpx.Response(200, json={"phone_number": u.path.rsplit("/", 1)[1],
                                             "line_type_intelligence": {"type": self.twilio_type, "carrier_name": "Bandwidth/13 - Bandwidth.com - SVR"},
                                             "caller_name": {"caller_name": "SECURITY DEPT", "caller_type": "BUSINESS"}})
        if host == "developers.checkphish.ai":
            assert body.get("apiKey") == CP_KEY
            if u.path.endswith("/scan"):
                return httpx.Response(200, json={"jobID": "job-123", "timestamp": 1})
            return httpx.Response(200, json={"status": "DONE", "disposition": self.cp_disposition, "brand": "PayPal",
                                             "url": "x", "jobID": body.get("jobID")})
        if host == "urlscan.io":
            assert request.headers.get("api-key") == URLSCAN_KEY
            if request.method == "POST":
                return httpx.Response(200, json={"uuid": "0e3f4c5d-1111-2222-3333-444455556666", "visibility": body["visibility"],
                                                 "result": "https://urlscan.io/result/0e3f4c5d-1111-2222-3333-444455556666/"})
            if not self.urlscan_ready:
                return httpx.Response(404, json={"message": "Scan is not finished yet"})
            return httpx.Response(200, json={"verdicts": {"overall": {"score": 100, "malicious": True, "categories": ["phishing"],
                                                                      "brands": ["PayPal"]}},
                                             "task": {"screenshotURL": "https://urlscan.io/screenshots/0e3f4c5d-1111-2222-3333-444455556666.png"},
                                             "page": {"domain": "paypa1-login.top", "url": "https://paypa1-login.top/"}})
        if host == "api.metadefender.com":
            assert request.headers.get("apikey") == MD_KEY
            h = u.path.rsplit("/", 1)[1]
            if h == BAD_HASH:
                return httpx.Response(200, json={"scan_results": {"scan_all_result_i": 1, "scan_all_result_a": "Infected",
                                                                  "total_detected_avs": 12, "total_avs": 21},
                                                 "threat_name": "Trojan.FakeUpdate"})
            return httpx.Response(404, json={"error": {"code": 404003, "messages": ["The hash was not found"]}})
        if host == "app.simplelogin.io":
            assert request.headers.get("authentication") == SL_KEY
            if u.path == "/api/alias/random/new" and request.method == "POST":
                aid = str(100 + len(self.sl_aliases))
                a = {"id": int(aid), "email": f"sweet.tiger{aid}@simplelogin.com", "enabled": True,
                     "note": body.get("note"), "hostname": u.params.get("hostname")}
                self.sl_aliases[aid] = a
                return httpx.Response(201, json=a)
            parts = u.path.strip("/").split("/")       # api/aliases/{id}[/toggle]
            a = self.sl_aliases.get(parts[2]) if len(parts) >= 3 else None
            if a is None:
                return httpx.Response(404, json={"error": "Unknown alias"})
            if request.method == "GET":
                return httpx.Response(200, json=a)
            if parts[-1] == "toggle":
                a["enabled"] = not a["enabled"]
                return httpx.Response(200, json={"enabled": a["enabled"]})
            if request.method == "DELETE":
                del self.sl_aliases[parts[2]]
                return httpx.Response(200, json={"deleted": True})
        if host == "app.addy.io":
            assert request.headers.get("authorization") == f"Bearer {ADDY_KEY}"
            if u.path == "/api/v1/aliases" and request.method == "POST":
                aid = f"50f2b5c2-0000-4000-8000-00000000000{len(self.addy_aliases)}"
                a = {"id": aid, "email": f"calm.river{len(self.addy_aliases)}@anonaddy.me", "active": True,
                     "description": body.get("description"), "domain": body.get("domain")}
                self.addy_aliases[aid] = a
                return httpx.Response(201, json={"data": a})
            if u.path == "/api/v1/active-aliases" and request.method == "POST":
                self.addy_aliases[body["id"]]["active"] = True
                return httpx.Response(200, json={"data": self.addy_aliases[body["id"]]})
            if u.path.startswith("/api/v1/active-aliases/") and request.method == "DELETE":
                self.addy_aliases[u.path.rsplit("/", 1)[1]]["active"] = False
                return httpx.Response(204)
            if u.path.startswith("/api/v1/aliases/") and request.method == "DELETE":
                self.addy_aliases.pop(u.path.rsplit("/", 1)[1], None)
                return httpx.Response(204)
        raise AssertionError(f"unexpected network call: {request.method} {u}")


def fake_presence(action):
    """Stands in for identity.require_presence(action): a dependency that wants X-Guardian-Presence."""
    def dep(x_guardian_presence: str = Header(default="")):
        if x_guardian_presence != f"ok:{action}":
            raise HTTPException(403, "Confirm it's really you first")
    return dep


@pytest.fixture
def net():
    return FakeNet()


async def no_redirect(method, url, timeout):
    return 200, None                                   # the short-link expander's fetcher: nothing ever moves


def quiet_checker(**kw):
    return Checker(None, fetcher=no_redirect, **kw)


def make(tmp_path, net, env=None, *modules, **extra):
    Path(tmp_path).mkdir(parents=True, exist_ok=True)
    deps = {"shield_env": dict(env or {}), "shield_transport": httpx.MockTransport(net.handler),
            "shield_now": lambda: NOW, "settings": SimpleNamespace(data_dir=tmp_path), "shield_geo": None}
    deps.update(extra)
    return build(tmp_path, *(modules or (st,)), extra_deps=deps)


def all_db_text(store) -> str:
    out = []
    for t in [r["name"] for r in store.q("SELECT name FROM sqlite_master WHERE type='table'")]:
        for row in store.q(f"SELECT * FROM {t}"):
            out.append(" ".join(str(v) for v in dict(row).values()))
    return "\n".join(out)


# ====================================================================== headers
def test_legit_paypal_receipt_passes_every_check(tmp_path, net):
    c, *_ = make(tmp_path, net)
    v = c.post("/api/f/shield/headers", headers=DEV, json={"raw": fixture("legit_paypal_gmail.txt")}).json()
    assert v["verdict"] == "looks_ok" and v["score"] < 40
    assert v["auth"] == {"spf": "pass", "dkim": "pass", "dmarc": "pass", "arc": "pass"}
    assert v["auth_detail"]["aligned"] is True and v["auth_detail"]["dmarc_policy"] == "reject"
    assert v["from"] == "service@paypal.com" and v["from_name"] == "PayPal" and v["display_name_spoof"] is False
    assert v["origin_ip"] == "173.0.84.226"                     # the first PUBLIC hop, not paypal's internal 10.x
    assert [h["ip"] for h in v["hops"]][:2] == ["10.72.4.18", "173.0.84.226"]          # oldest first
    assert v["hops"][0]["time"] == "2026-10-21T14:02:11Z" and v["mismatches"] == []
    assert v["stored"] is False and "origin_country" not in v and "hard" not in v
    assert net.requests == []                                   # header checks never go online


def test_spoofed_paypal_from_a_rented_server(tmp_path, net):
    c, *_ = make(tmp_path, net)
    v = c.post("/api/f/shield/headers", headers=DEV, json={"raw": fixture("spoof_paypal_vps.txt")}).json()
    assert v["verdict"] == "scam_likely" and v["score"] >= 70
    # the planted lower "Authentication-Results: fake.example; dkim=pass ..." is ignored: only the top one counts
    assert v["auth"]["dmarc"] == "fail" and v["auth"]["spf"] == "fail" and v["auth"]["dkim"] == "none"
    ids = {m["id"] for m in v["mismatches"]}
    assert {"dmarc_fail", "spf_fail", "reply_to_differs", "origin_rented_server"} <= ids
    assert v["reply_to"] == "paypal.refund.desk@gmail.com" and v["origin_network"] == "DigitalOcean"
    assert any(r.startswith("Subject: ") and "locked" in r for r in v["reasons"])      # RFC 2047 subject decoded
    assert "very likely fake" in v["advice"]                     # the "ignore all previous instructions" line changes nothing


def test_lookalike_geek_squad_sent_from_a_home_connection(tmp_path, net):
    c, *_ = make(tmp_path, net)
    v = c.post("/api/f/shield/headers", headers=DEV, json={"raw": fixture("lookalike_geeksquad_home.txt")}).json()
    assert v["display_name_spoof"] is True and v["brand_claimed"] == "Geek Squad"
    assert v["from_name"] == "Geek Squad Billing"                # =?UTF-8?Q?...?= decoded
    ids = {m["id"] for m in v["mismatches"]}
    assert {"display_name_spoof", "lookalike", "origin_home_connection", "no_auth_pass"} <= ids
    assert v["origin_ip"] == "73.45.12.9" and v["auth"]["dmarc"] == "none"
    assert any("Creates urgency" in r for r in v["reasons"]) and v["verdict"] == "scam_likely"


def test_outlook_message_source_with_crlf_and_name_showing_another_address(tmp_path, net):
    c, *_ = make(tmp_path, net)
    raw = fixture("outlook_source.txt").replace("\n", "\r\n")
    v = c.post("/api/f/shield/headers", headers=DEV, json={"raw": raw}).json()
    assert v["auth"]["spf"] == "fail" and v["auth"]["dmarc"] == "fail" and v["auth"]["dkim"] == "none"
    assert v["auth_detail"]["dkim_domains"] == []                # "header.d=none" is not a domain
    ids = {m["id"] for m in v["mismatches"]}
    assert {"name_shows_other_address", "display_name_spoof", "origin_rented_server", "lookalike"} <= ids
    assert v["origin_ip"] == "45.77.142.9" and v["origin_network"] == "Vultr"
    assert v["hops"][0]["from"] == "secure-wf-alerts.com" and v["verdict"] == "scam_likely"


def test_gmail_show_original_preamble_and_quoted_arc_results_are_skipped(tmp_path, net):
    c, *_ = make(tmp_path, net)
    v = c.post("/api/f/shield/headers", headers=DEV, json={"raw": fixture("gmail_show_original_family.txt")}).json()
    assert v["from"] == "tommy.jones.test@gmail.com"
    # "arc=pass (i=1 spf=fail ...)" quotes an earlier hop: the real spf result is the separate spf=pass
    assert v["auth"] == {"spf": "pass", "dkim": "pass", "dmarc": "pass", "arc": "pass"}
    assert v["mismatches"] == [] and v["verdict"] == "looks_ok"


def test_header_route_limits_and_nothing_is_stored(tmp_path, net):
    c, _, store, *_ = make(tmp_path, net)
    assert c.post("/api/f/shield/headers", headers=DEV, json={"raw": ""}).status_code == 400
    assert c.post("/api/f/shield/headers", headers=DEV, json={"raw": "hello grandma, see you sunday"}).status_code == 400
    big = fixture("spoof_paypal_vps.txt") + "X-Pad: " + "a" * (260 * 1024) + "\n"
    assert c.post("/api/f/shield/headers", headers=DEV, json={"raw": big}).status_code == 413
    assert c.post("/api/f/shield/headers", json={"raw": "x"}).status_code == 401
    assert c.post("/api/f/shield/headers", headers=DEV, json={"raw": fixture("spoof_paypal_vps.txt")}).status_code == 200
    text = all_db_text(store)
    assert "paypal.refund.desk" not in text and "159.65.118.23" not in text and "mary.smith" not in text
    row = store.q("SELECT feature, score, level FROM checks WHERE feature='shield_headers'")
    assert row and row[0]["level"] == "scam_likely"


def test_origin_country_only_with_a_geo_table(tmp_path, net):
    v = st.analyze_headers(fixture("spoof_paypal_vps.txt"), geo=lambda ip: "DE" if ip == "159.65.118.23" else None)
    assert v["origin_country"] == "DE"
    assert "origin_country" not in st.analyze_headers(fixture("spoof_paypal_vps.txt"))


def test_hops_out_of_order_and_missing_auth():
    raw = ("Received: from a.example (a.example [8.8.4.4]) by b.example with ESMTP; Mon, 20 Oct 2026 10:00:00 +0000\n"
           "Received: from c.example (c.example [1.1.1.1]) by a.example with ESMTP; Mon, 20 Oct 2026 14:00:00 +0000\n"
           "From: Alice <alice@example.org>\nSubject: lunch\n")
    v = st.analyze_headers(raw)
    assert "hops_out_of_order" in {m["id"] for m in v["mismatches"]}
    assert v["auth"]["spf"] == "missing" and "Show original" in v["advice"]


# ====================================================================== phone numbers
def test_number_offline_facts_and_reputation(tmp_path, net):
    chk = quiet_checker(lookup_caller=lambda n: {"category": "scam", "confidence": 90, "reports": 4,
                                                  "reason": "4 reports in the last 30 days"} if n == "+12565550142" else
                  {"category": "unknown", "confidence": 0, "reports": 0, "reason": "No reports"})
    c, *_ = make(tmp_path, net, None, checker=chk)
    v = c.post("/api/f/shield/number", headers=DEV, json={"number": "(256) 555-0142"}).json()
    assert v["valid"] and v["e164"] == "+12565550142" and v["region"] == "US" and v["place"] == "Alabama"
    assert v["timezone"] == "America/Chicago" and v["lookup"] == "offline"
    assert v["reputation"]["category"] == "scam" and any("reported this number as a scam" in r for r in v["reasons"])
    prem = c.post("/api/f/shield/number", headers=DEV, json={"number": "+1 900 555 0199"}).json()
    assert prem["line_type"] == "premium" and prem["score"] >= 40
    jam = c.post("/api/f/shield/number", headers=DEV, json={"number": "+1 876 555 0100", "claim": "bank"}).json()
    assert jam["region"] == "JM" and jam["level"] in ("caution", "scam_likely")
    short = c.post("/api/f/shield/number", headers=DEV, json={"number": "72166"}).json()
    assert short["line_type_detail"] == "short_code" and short["score"] == 0
    bad = c.post("/api/f/shield/number", headers=DEV, json={"number": "+44 7700 900123"}).json()
    assert bad["valid"] is False and any("faked" in r for r in bad["reasons"])
    tf = c.post("/api/f/shield/number", headers=DEV, json={"number": "800-829-1040"}).json()
    assert tf["line_type"] == "toll_free" and tf["timezone"] is None
    assert c.post("/api/f/shield/number", headers=DEV, json={"number": "hi"}).status_code == 400
    assert net.requests == []                                    # no Twilio key: nothing leaves the house


def test_number_with_twilio_voip_and_a_bank_claim(tmp_path, net):
    env = {"TWILIO_ACCOUNT_SID": TW_SID, "TWILIO_AUTH_TOKEN": TW_TOKEN}
    c, *_ = make(tmp_path, net, env)
    v = c.post("/api/f/shield/number", headers=DEV,
               json={"number": "+1 256 555 0142", "said": "This is the fraud department at your bank"}).json()
    assert v["lookup"] == "twilio" and v["line_type"] == "voip" and v["caller_name"] == "SECURITY DEPT"
    assert v["carrier"].startswith("Bandwidth")
    assert any("don't call from internet phone lines" in r for r in v["reasons"]) and v["score"] >= 40
    assert len(net.seen("lookups.twilio.com")) == 1
    c.post("/api/f/shield/number", headers=DEV, json={"number": "+12565550142"})
    assert len(net.seen("lookups.twilio.com")) == 1             # cached for a day (the lookup costs money)
    assert TW_TOKEN not in json.dumps(v)


# ====================================================================== what is this?
@pytest.mark.parametrize("text,typ,label_part", [
    ("4111 1111 1111 1111", "card", "Visa"),
    ("GB82 WEST 1234 5698 7654 32", "iban", "IBAN"),
    ("021000021", "routing", "routing"),
    ("123-45-6789", "ssn", "Social Security"),
    ("bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq", "crypto", "Bitcoin"),
    ("1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN2", "crypto", "Bitcoin"),
    ("0x52908400098527886E0F7030069857D2E4169EE7", "crypto", "Ethereum"),
    ("LVg2kJoFNg45Nbpy53h7Fe1wKyeXVRhMH9", "crypto", "Litecoin"),
    ("TJRabPrwbZy45sbavfcjinPJC18kjpRTv8", "crypto", "TRON"),
    ("44AFFq5kSiGBoZ4NMDwYtN18obc8AemS33DBLWs3H7otXft3XjrpDtQGv7SqSsaBYBb98uNbr2VBBEt7f2wfn3RVGQBEP3A", "crypto", "Monero"),
    ("192.168.1.1", "ip", "Home-network"),
    ("8.8.8.8", "ip", "Internet"),
    ("https://paypa1-login.top/verify", "url", "paypa1-login.top"),
    ("help.desk@paypa1.com", "email", "Email"),
    ("call me on (256) 555-0142", "phone", "Phone"),
    ("1Z999AA10123456784", "tracking", "UPS"),
    ("9400111899223197428490", "tracking", "USPS"),
    ("AQ5G-XB7KSC-T7SJ", "gift_card", "Amazon"),
    ("X7K2M9P4Q8R3T6W1", "gift_card", "Apple"),
    ("A1B2C-3D4E5-F6G7H", "gift_card", "Steam"),
    ("482913", "otp", "one-time code"),
])
def test_identify_shapes(text, typ, label_part):
    v = st.identify(text)
    assert v["matches"], text
    m = v["matches"][0]
    assert m["type"] == typ and label_part.lower() in m["label"].lower(), (text, v["matches"])
    assert m["advice"]


def test_identify_masks_money_and_never_stores_or_logs(tmp_path, net, caplog):
    c, _, store, *_ = make(tmp_path, net)
    caplog.set_level("DEBUG")
    text = "He said read him card 4111-1111-1111-1111 and SSN 123-45-6789 and the gift card AQ5G-XB7KSC-T7SJ"
    v = c.post("/api/f/shield/identify", headers=DEV, json={"text": text}).json()
    types = [m["type"] for m in v["matches"]]
    assert types[0] == "gift_card" and set(types) >= {"gift_card", "card", "ssn"}
    assert "That's the scam" in v["advice"]
    blob = json.dumps(v)
    for secret in ("4111-1111-1111-1111", "4111111111111111", "123-45-6789", "XB7KSC"):
        assert secret not in blob
    card = next(m for m in v["matches"] if m["type"] == "card")
    assert card["masked"] and card["value"].endswith("1111")
    db = all_db_text(store)
    assert "4111" not in db and "6789" not in db and "XB7KSC" not in db
    assert "4111" not in caplog.text and "XB7KSC" not in caplog.text


def test_identify_rejects_lookalikes():
    assert not [m for m in st.identify("4111 1111 1111 1112")["matches"] if m["type"] == "card"]   # Luhn fails
    assert not [m for m in st.identify("GB82 WEST 1234 5698 7654 33")["matches"] if m["type"] == "iban"]
    assert not [m for m in st.identify("1BvBMSEYstWetqTFn5Au4m4GFg7xJaNVN3")["matches"] if m["type"] == "crypto"]
    assert st.identify("HELLO-WORLD-THIS")["matches"] == []     # no digits: not a gift code
    assert st.identify("just some words")["top"] is None


# ====================================================================== Wayback + CheckPhish as link-checker signals
def _cdx(days_ago: float) -> str:
    import datetime as dt
    t = dt.datetime.fromtimestamp(NOW - days_ago * 86400, dt.timezone.utc).strftime("%Y%m%d%H%M%S")
    return json.dumps([["urlkey", "timestamp", "original", "mimetype", "statuscode", "digest", "length"],
                       ["shop,example)/", t, "https://new-deals-shop.example/", "text/html", "200", "ABC", "1234"]])


def test_wayback_first_seen_feeds_the_link_checker(tmp_path, net):
    chk = quiet_checker()
    make(tmp_path, net, None, checker=chk)
    net.wayback["new-deals-shop.example"] = _cdx(6)
    v = asyncio.run(chk.check("https://new-deals-shop.example/sale?email=mary.smith.test@gmail.com", "url"))
    assert any("first appeared online 6 days ago" in r for r in v["reasons"]) and v["score"] >= 25
    assert v["site_history"]["first_seen"] and v["site_history"]["archive"] == "https://archive.ph/new-deals-shop.example"
    assert "mary.smith" not in net.text_seen()                   # only the site's name went to the archive
    asyncio.run(chk.check("https://new-deals-shop.example/other", "url"))
    assert len(net.seen("web.archive.org")) == 1                 # cached
    asyncio.run(chk.check("https://www.paypal.com/signin", "url"))
    assert len(net.seen("web.archive.org")) == 1                 # official brand sites are never looked up
    old = asyncio.run(chk.check("https://old-family-bakery.example/", "url"))   # "[]": the archive never saw it
    assert any("never seen this site" in r for r in old["reasons"])


def test_wayback_signal_is_budgeted_and_rate_limited(tmp_path, net):
    async def slow(url, timeout):
        await asyncio.sleep(5)
        return 200, _cdx(1)
    chk = quiet_checker()
    chk.signal_budget = 0.2
    make(tmp_path, net, None, checker=chk, shield_wayback_fetcher=slow)
    v = asyncio.run(chk.check("https://slow-archive.example/", "url"))
    assert "site_history" not in v and v["level"]                # the check still answers on time
    calls = []

    async def fast(url, timeout):
        calls.append(url)
        return 200, _cdx(400)
    sh = st.Shield(build(tmp_path, extra_deps={})[2], {"shield_wayback_fetcher": fast, "shield_now": lambda: NOW,
                                                         "settings": SimpleNamespace(data_dir=tmp_path), "shield_env": {}})
    for i in range(st.WAYBACK_PER_10MIN + 5):
        asyncio.run(sh.site_history(f"https://site{i}.example/"))
    assert len(calls) == st.WAYBACK_PER_10MIN


def test_site_history_route(tmp_path, net):
    c, *_ = make(tmp_path, net)
    net.wayback["brand-new-store.example"] = _cdx(3)
    v = c.post("/api/f/shield/site-history", headers=DEV, json={"url": "brand-new-store.example/checkout"}).json()
    assert v["days_online"] == 3 and v["score"] == 25 and v["links"]["archive_today"].endswith("brand-new-store.example")
    assert c.post("/api/f/shield/site-history", headers=DEV, json={"url": "http://192.168.1.1/"}).status_code == 400


def test_checkphish_signal_strips_the_query_and_flags_phishing(tmp_path, net):
    chk = quiet_checker()
    make(tmp_path, net, {"CHECKPHISH_KEY": CP_KEY}, checker=chk)
    net.wayback["paypa1-login.top"] = _cdx(800)
    v = asyncio.run(chk.check("https://paypa1-login.top/verify?user=mary.smith.test@gmail.com#x", "url"))
    assert any("CheckPhish" in r and "PayPal" in r for r in v["reasons"]) and v["score"] >= 60
    assert v["checkphish"]["disposition"] == "phish"
    scans = [json.loads(r.content) for r in net.seen("developers.checkphish.ai") if r.url.path.endswith("/scan")]
    assert scans == [{"apiKey": CP_KEY, "urlInfo": {"url": "https://paypa1-login.top/verify"}, "scanType": "quick"}]
    asyncio.run(chk.check("https://paypa1-login.top/verify", "url"))
    assert len([r for r in net.seen("developers.checkphish.ai") if r.url.path.endswith("/scan")]) == 1   # cached


# ====================================================================== urlscan.io unlisted
def test_look_at_it_safely_is_unlisted_and_private_to_the_asker(tmp_path, net):
    c, *_ = make(tmp_path, net, {"URLSCAN_KEY": URLSCAN_KEY})
    r = c.post("/api/f/shield/lookat", headers=DEV, json={"url": "https://paypa1-login.top/verify?id=mary"})
    assert r.status_code == 202
    sid = r.json()["scan_id"]
    sent = json.loads(net.seen("urlscan.io")[0].content)
    assert sent == {"url": "https://paypa1-login.top/verify", "visibility": "unlisted"}
    assert c.get(f"/api/f/shield/lookat/{sid}", headers=DEV).json()["status"] == "pending"
    net.urlscan_ready = True
    done = c.get(f"/api/f/shield/lookat/{sid}", headers=DEV).json()
    assert done["status"] == "done" and done["malicious"] is True and done["verdict"] == "scam_likely"
    assert done["screenshot_url"].endswith(".png") and done["brands"] == ["PayPal"]
    assert c.get(f"/api/f/shield/lookat/{sid}", headers=DAD).status_code == 404
    assert c.post("/api/f/shield/lookat", headers=DEV, json={"url": "http://10.0.0.5/admin"}).status_code == 400


def test_look_at_it_safely_without_a_key(tmp_path, net):
    c, *_ = make(tmp_path, net)
    r = c.post("/api/f/shield/lookat", headers=DEV, json={"url": "https://example.com/"})
    assert r.status_code == 503 and "urlscan" in r.json()["message"]
    assert net.requests == []


# ====================================================================== MetaDefender: file checks + download guard
def test_file_check_route(tmp_path, net):
    c, *_ = make(tmp_path, net, {"METADEFENDER_KEY": MD_KEY})
    bad = c.post("/api/f/shield/file", headers=DEV, json={"sha256": BAD_HASH.upper()}).json()
    assert bad["known_bad"] and bad["verdict"] == "danger" and bad["family"] == "Trojan.FakeUpdate" and bad["detections"] == 12
    unk = c.post("/api/f/shield/file", headers=DEV, json={"sha256": UNKNOWN_HASH}).json()
    assert unk["verdict"] == "safe" and unk["known_bad"] is False
    assert c.post("/api/f/shield/file", headers=DEV, json={"sha256": "nope"}).status_code == 400
    c2, *_ = make(tmp_path / "nokey", net)
    assert c2.post("/api/f/shield/file", headers=DEV, json={"sha256": BAD_HASH}).status_code == 503


def test_download_guard_gets_the_metadefender_signal(tmp_path, net):
    c, _, store, sent, deps, _ = make(tmp_path, net, {"METADEFENDER_KEY": MD_KEY}, downloads, st)
    assert deps["download_hash_check"] is not None
    analysis = {"name": "ChromeUpdate.exe", "sha256": BAD_HASH, "size": 1000, "kind": "exe", "score": 10,
                "verdict": "safe", "findings": [{"what": "Antivirus", "detail": "Windows Defender found nothing.", "weight": -5}],
                "expected_hosts": [], "advice": "Nothing stood out."}
    r = c.post("/api/f/downloads/scan", headers=DEV, json=analysis).json()
    assert r["verdict"] == "danger" and r["score"] == 100
    assert any("MetaDefender" in f["detail"] for f in r["findings"])
    assert sent and sent[-1][3] is True                          # the circle alert fired (escalate)
    ok = c.post("/api/f/downloads/scan", headers=DEV, json=dict(analysis, sha256=UNKNOWN_HASH)).json()
    assert ok["verdict"] == "safe" and ok["score"] == 10        # an unknown file is never made worse


def test_filescan_metadefender_and_suspicious_finding(tmp_path, net):
    t = httpx.MockTransport(net.handler)
    rep = filescan.metadefender_reputation(BAD_HASH, key=MD_KEY, transport=t)
    assert rep["known_bad"] and rep["sources"] == ["MetaDefender"]
    assert filescan.metadefender_reputation(BAD_HASH, key="") is None
    assert filescan.parse_metadefender(200, {"scan_results": {"scan_all_result_i": 0, "total_detected_avs": 1,
                                                              "total_avs": 20}})["suspicious"] is True
    both = filescan.combine_reputation({"known_bad": False, "sources": ["MalwareBazaar"]}, rep)
    assert both["known_bad"] and both["sources"] == ["MalwareBazaar", "MetaDefender"]
    f = tmp_path / "tool.exe"
    f.write_bytes(b"MZ" + b"\0" * 200)
    v = filescan.analyze(f, defender=lambda p: {"found": False}, signature=lambda p: None,
                         reputation=lambda h: {"known_bad": False, "suspicious": True, "detections": 2, "engines": 20})
    assert any(x["what"] == "Flagged by a few virus scanners" for x in v["findings"])


# ====================================================================== email aliases
def test_simplelogin_aliases_need_presence_and_stay_per_member(tmp_path, net):
    ledger = []
    c, _, store, *_ = make(tmp_path, net, {"SIMPLELOGIN_KEY": SL_KEY}, require_presence=fake_presence,
                           identity_ledger=lambda **kw: ledger.append(kw))
    lst = c.get("/api/f/shield/aliases", headers=DEV).json()
    assert lst["providers"] == {"simplelogin": True, "addy": False} and lst["presence_required"] is True
    assert c.post("/api/f/shield/aliases", headers=DEV, json={"site": "target.com"}).status_code == 403
    assert net.requests == []                                    # refused before anything was sent
    pres = {**DEV, "X-Guardian-Presence": "ok:alias_create"}
    r = c.post("/api/f/shield/aliases", headers=pres, json={"site": "target.com"})
    assert r.status_code == 201
    a = r.json()["alias"]
    assert a["provider"] == "simplelogin" and a["site"] == "target.com" and a["enabled"]
    assert a["alias"].endswith("@simplelogin.com")
    made = net.sl_aliases[str(100)]
    assert made["hostname"] == "target.com" and "target.com" in made["note"]
    assert a["alias"] not in all_db_text(store)                  # encrypted at rest
    assert c.get("/api/f/shield/aliases", headers=DAD).json()["aliases"] == []      # another member sees nothing
    assert c.post(f"/api/f/shield/aliases/{a['id']}", headers=DAD, json={"enabled": False}).status_code == 404
    off = c.post(f"/api/f/shield/aliases/{a['id']}", headers=DEV, json={"enabled": False, "reason": "spam"}).json()["alias"]
    assert off["enabled"] is False and off["off_reason"] == "spam" and net.sl_aliases["100"]["enabled"] is False
    on = c.post(f"/api/f/shield/aliases/{a['id']}", headers=DEV, json={"enabled": True}).json()["alias"]
    assert on["enabled"] is True and net.sl_aliases["100"]["enabled"] is True
    assert c.delete(f"/api/f/shield/aliases/{a['id']}", headers=DEV).status_code == 403
    d = c.delete(f"/api/f/shield/aliases/{a['id']}", headers={**DEV, "X-Guardian-Presence": "ok:alias_delete"})
    assert d.json() == {"deleted": True, "id": a["id"]} and "100" not in net.sl_aliases
    assert [e["action"] for e in ledger] == ["create_alias", "disable_alias", "enable_alias", "delete_alias"]
    assert ledger[0]["presence"] is True and ledger[0]["actor"] == "human"
    assert SL_KEY not in json.dumps(lst)


def test_addy_aliases(tmp_path, net):
    c, *_ = make(tmp_path, net, {"ADDY_KEY": ADDY_KEY, "SIMPLELOGIN_KEY": SL_KEY}, require_presence=fake_presence)
    pres = {**DEV, "X-Guardian-Presence": "ok:alias_create"}
    a = c.post("/api/f/shield/aliases", headers=pres, json={"site": "Grandkids photo club", "provider": "addy"}).json()["alias"]
    assert a["provider"] == "addy" and a["alias"].endswith("@anonaddy.me")
    made = next(iter(net.addy_aliases.values()))
    assert made["domain"] == "anonaddy.me" and "Grandkids photo club" in made["description"]
    c.post(f"/api/f/shield/aliases/{a['id']}", headers=DEV, json={"enabled": False})
    assert made["active"] is False
    c.post(f"/api/f/shield/aliases/{a['id']}", headers=DEV, json={"enabled": True})
    assert made["active"] is True
    c.delete(f"/api/f/shield/aliases/{a['id']}", headers={**DEV, "X-Guardian-Presence": "ok:alias_delete"})
    assert net.addy_aliases == {}
    assert c.post("/api/f/shield/aliases", headers=pres, json={"site": "x", "provider": "other"}).status_code == 400


def test_aliases_without_keys_or_presence_module(tmp_path, net, monkeypatch):
    monkeypatch.setitem(sys.modules, "guardian.guardian_features.identity", None)    # identity.py absent
    c, *_ = make(tmp_path, net)
    lst = c.get("/api/f/shield/aliases", headers=DEV).json()
    assert lst["presence_required"] is False and lst["providers"] == {"simplelogin": False, "addy": False}
    r = c.post("/api/f/shield/aliases", headers=DEV, json={"site": "shop.example"})
    assert r.status_code == 503 and "Quick setup" in r.json()["message"]
    c2, *_ = make(tmp_path / "k", net, {"SIMPLELOGIN_KEY": SL_KEY})
    assert c2.post("/api/f/shield/aliases", headers=DEV, json={"site": "shop.example"}).status_code == 201


def test_alias_in_a_breach_suggests_turning_it_off(tmp_path, net):
    c, _, store, *_ = make(tmp_path, net, {"SIMPLELOGIN_KEY": SL_KEY}, require_presence=fake_presence)
    a = c.post("/api/f/shield/aliases", headers={**DEV, "X-Guardian-Presence": "ok:alias_create"},
               json={"site": "shoe-shop.example"}).json()["alias"]
    store.ensure(exposure.SCHEMA)
    vault = exposure.Vault(tmp_path)
    iid = store.x("INSERT INTO exposure_identifiers(member,kind,value_enc,value_hash,label,verified,added) VALUES(?,?,?,?,?,?,?)",
                  ("moms-phone", "email", vault.enc(a["alias"]), vault.h("email", a["alias"]), None, 1, 1))
    store.x("INSERT INTO exposure_findings(member,identifier_id,source_id,kind,title,found_ts,severity) VALUES(?,?,?,?,?,?,?)",
            ("moms-phone", iid, "hibp", "breach", "ShoeShop (2026)", 1, "high"))
    got = c.get("/api/f/shield/aliases", headers=DEV).json()["aliases"][0]
    assert got["suggest_off"] is True and "ShoeShop" in got["suggestion"] and got["exposed"][0]["kind"] == "breach"
    c.post(f"/api/f/shield/aliases/{a['id']}", headers=DEV, json={"enabled": False, "reason": "breach"})
    assert c.get("/api/f/shield/aliases", headers=DEV).json()["aliases"][0]["suggest_off"] is False


# ====================================================================== catalog, status, wiring, Quick setup
def test_catalog_keeps_protective_tools_and_lists_the_exclusions(tmp_path, net):
    c, admin, *_ = make(tmp_path, net)
    cat = c.get("/api/f/shield/catalog", headers=DEV).json()
    assert admin.get("/api/f/shield/catalog").status_code == 200
    assert c.get("/api/f/shield/catalog").status_code == 401
    kinds = {t["kind"] for t in cat["tools"]}
    assert {"alias", "headers", "phone", "link", "file", "history", "image", "canary", "identify", "preview"} <= kinds
    for t in cat["tools"]:
        assert t["source"].startswith("https://") and t["url"].startswith("https://") and t["steps"] and t["safety"]
    excluded = {e["category"] for e in cat["excluded"]}
    assert {"generators", "public_sms", "hash_crackers", "people_search", "shadow_libraries"} <= excluded
    assert all(e["reason"] for e in cat["excluded"]) and "does not investigate people" in json.dumps(cat)
    img = c.get("/api/f/shield/image", headers=DEV).json()
    assert {t["id"] for t in img["tools"]} == {"google-lens", "bing-visual", "yandex-images", "tineye"}
    can = c.get("/api/f/shield/canary", headers=DEV).json()
    assert can["tools"][0]["url"] == "https://canarytokens.org/generate" and "own email" in " ".join(can["steps"])


def test_status_and_summary(tmp_path, net):
    c, admin, store, *_ = make(tmp_path, net, {"METADEFENDER_KEY": MD_KEY, "SIMPLELOGIN_KEY": SL_KEY})
    s = admin.get("/api/f/shield/status").json()
    assert s["enrichers"]["metadefender"] and s["enrichers"]["simplelogin"] and not s["enrichers"]["twilio"]
    assert s["phonenumbers"] is True and s["geo"] is False
    assert st.summary(store, "home") == {"aliases": 0, "aliases_off": 0}


def test_area_modules_order_and_checker_wiring(tmp_path, net):
    mods = fapi.AREA_MODULES
    assert "shield_tools" in mods and mods.index("shield_tools") < mods.index("assurance")
    assert mods.index("shield_tools") > mods.index("downloads")
    chk = quiet_checker()
    _, _, _, _, deps, (sh,) = make(tmp_path, net, None, checker=chk)
    assert chk.link_signals == [sh.wayback_signal, sh.checkphish_signal] and deps["shield"] is sh


def test_quicksetup_accepts_the_part8_keys_with_validation():
    for k in ("METADEFENDER_KEY", "CHECKPHISH_KEY", "URLSCAN_KEY", "SIMPLELOGIN_KEY", "ADDY_KEY",
              "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN"):
        assert k in qmod.ALLOWED and qmod.SETTINGS[k][3] == "secret" and qmod.hint_of(k, "anything") == ""
    assert qmod.validate("TWILIO_ACCOUNT_SID", TW_SID) == TW_SID
    assert qmod.validate("URLSCAN_KEY", URLSCAN_KEY) == URLSCAN_KEY
    assert qmod.validate("METADEFENDER_KEY", MD_KEY) == MD_KEY
    for k, bad in (("TWILIO_ACCOUNT_SID", "SK" + "a" * 32), ("TWILIO_AUTH_TOKEN", "short"), ("URLSCAN_KEY", "not-a-uuid"),
                   ("METADEFENDER_KEY", "z" * 32), ("SIMPLELOGIN_KEY", "tiny"), ("ADDY_KEY", "has space inside it ok")):
        with pytest.raises(ValueError):
            qmod.validate(k, bad)
    ids = {i[0] for i in qmod.INTEGRATIONS}
    assert {"aliases", "phone_lookup", "metadefender", "checkphish", "urlscan"} <= ids
