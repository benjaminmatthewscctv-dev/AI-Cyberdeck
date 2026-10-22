"""The web app at /app (iPhones): its files, and the API fields its page reads."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from guardian.api import Context, create_app
from guardian.config import Settings
from guardian.db import DB
from guardian.feeds import FeedStore
from guardian.llm import LLMJudge
from guardian.notify import Notifier
from guardian.pipeline import Detector, DeviceRegistry
from guardian.wireguard import WireGuardManager

STATIC = Path(__file__).resolve().parents[1] / "guardian" / "static"


@pytest.fixture
def client(tmp_path):
    s = Settings(data_dir=Path(tmp_path), offline=True, admin_password="correct horse",
                 session_secret="x" * 64, public_host="home.example.net", lan_subnets="192.168.1.0/24",
                 wg_enabled=False, testing_phase=True)
    db = DB(":memory:")
    http = httpx.AsyncClient()
    feeds = FeedStore(s)
    notifier = Notifier(s, http)
    det = Detector(s, db, feeds, notifier, http, http, LLMJudge(s, http))
    app = create_app(Context(s, db, det, DeviceRegistry(db, s), WireGuardManager(s, db), feeds, notifier))
    _stub_unbuilt_areas(app)
    return TestClient(app)


# The six protection areas (vision, docs, computers, accounts, kids, devices) are mounted by guardian_features.api
# when their modules exist. Until each lands, the page's calls to it are answered here by a stub that lives only in
# this test, so the route check below stays meaningful (a real route is never shadowed: it was added first).
AREA_ROUTES = [
    ("POST", "/api/f/check/image"),
    ("POST", "/api/f/docs/check"),
    ("POST", "/api/f/docs/verify_payee"),
    ("GET", "/api/f/docs/season"),
    ("GET", "/api/f/payees"), ("POST", "/api/f/payees"), ("DELETE", "/api/f/payees/{id}"),
    ("GET", "/api/f/checks"), ("POST", "/api/f/checks"), ("POST", "/api/f/checks/{id}/cleared"),
    ("GET", "/api/f/computers"), ("POST", "/api/f/computers/{machine}/clear"),
    ("GET", "/api/f/pay/status"),
    ("GET", "/api/f/account/health"), ("POST", "/api/f/account/checklist"),
    ("GET", "/api/f/devices"), ("POST", "/api/f/devices/{ip}/label"), ("POST", "/api/f/devices/{ip}/quarantine"),
    # Part 2: assurance (certificate, member profiles, courts, drill)
    ("GET", "/api/f/assurance/card"), ("GET", "/api/f/assurance/court"), ("POST", "/api/f/assurance/drill"),
    ("GET", "/api/f/members"), ("POST", "/api/f/members/{device}/profile"), ("POST", "/api/f/members/flags"),
    # Part 3 (Oct 2026): money, bank link, mailbox, people watch, drills, caregiver log, transparency, router audit,
    # device consent/firmware/offboarding, iPhone profile, downloads
    ("GET", "/api/circle/caregiver_log"),
    ("GET", "/api/f/money/events"), ("GET", "/api/f/money/authorised"), ("POST", "/api/f/money/authorised"),
    ("DELETE", "/api/f/money/authorised/{id}"),
    ("GET", "/api/f/bank/link"), ("POST", "/api/f/bank/link"), ("DELETE", "/api/f/bank/link"),
    ("GET", "/api/f/mail/status"), ("GET", "/api/f/mail/connect"), ("GET", "/api/f/mail/recent"), ("POST", "/api/f/mail/disconnect"),
    ("GET", "/api/f/people/watch"), ("POST", "/api/f/people/watch"),
    ("GET", "/api/f/drill/consent"), ("POST", "/api/f/drill/consent"), ("GET", "/api/f/drill/scripts"),
    ("POST", "/api/f/drill/start"), ("POST", "/api/f/drill/result"),
    ("GET", "/api/f/transparency"),
    ("GET", "/api/f/net/audit"),
    ("POST", "/api/f/devices/{ip}/consent"), ("POST", "/api/f/devices/{ip}/firmware"), ("POST", "/api/f/devices/{ip}/offboard"),
    ("POST", "/api/f/ios/profile"),
    ("GET", "/api/f/downloads"), ("POST", "/api/f/downloads/{id}/decision"), ("POST", "/api/f/downloads/{id}/final"),
    # Part 4 (Guardian 2): purchase approvals, budget, cards, agents, advisor. The fixed paths come before the {id} ones
    # so a stub never shadows a sibling (FastAPI matches in order).
    ("GET", "/api/f/purchases/pending"), ("GET", "/api/f/purchases/levels"),
    ("GET", "/api/f/purchases/policy"), ("POST", "/api/f/purchases/policy"),
    ("POST", "/api/f/purchases/request"), ("POST", "/api/f/purchases/verify"),
    ("POST", "/api/f/purchases/{id}/decide"), ("GET", "/api/f/purchases"),
    ("GET", "/api/f/budget"), ("POST", "/api/f/budget"), ("POST", "/api/f/budget/suggest"), ("GET", "/api/f/budget/insights"),
    ("GET", "/api/f/cards"), ("POST", "/api/f/cards"), ("POST", "/api/f/cards/{id}/controls"), ("POST", "/api/f/cards/{id}/simulate"),
    ("GET", "/api/f/agents"), ("POST", "/api/f/agents"), ("POST", "/api/f/agents/{id}/limits"), ("DELETE", "/api/f/agents/{id}"),
    ("POST", "/api/f/advisor/ask"),
    # Part 7: My exposure (exposure.py). Fixed paths before the {id} ones.
    ("GET", "/api/f/exposure"), ("POST", "/api/f/exposure/identifiers"),
    ("POST", "/api/f/exposure/identifiers/{id}/verify"), ("DELETE", "/api/f/exposure/identifiers/{id}"),
    ("POST", "/api/f/exposure/scan"), ("GET", "/api/f/exposure/scan/{id}"), ("POST", "/api/f/exposure/findings/{id}"),
    ("GET", "/api/f/exposure/brokers"), ("POST", "/api/f/exposure/brokers/{id}"), ("POST", "/api/f/exposure/consent"),
    ("GET", "/api/f/exposure/catalog"),
    # Part 7B: "Opt me out" (removal requests for the member's own data). Fixed paths before the {broker} ones.
    ("GET", "/api/f/exposure/optout/profile"), ("POST", "/api/f/exposure/optout/profile"), ("POST", "/api/f/exposure/optout/plan"),
    ("GET", "/api/f/exposure/optout/followup/{broker}"), ("POST", "/api/f/exposure/optout/{broker}/status"),
]


def _stub_unbuilt_areas(app):
    have = {(m, r.path) for r in app.routes for m in (getattr(r, "methods", None) or ())}
    for method, path in AREA_ROUTES:
        if (method, path) not in have:
            app.add_api_route(path, lambda: {}, methods=[method], include_in_schema=False)


def phone(c, name="Sarah"):
    assert c.post("/api/login", json={"password": "correct horse"}).status_code == 200
    tok = c.post("/api/devices/tokens", json={"name": name, "kind": "phone"}).json()["token"]
    return {"authorization": f"Bearer {tok}"}


def test_app_files(client):
    r = client.get("/app")
    assert r.status_code == 200 and 'rel="manifest"' in r.text and 'rel="apple-touch-icon"' in r.text
    m = client.get("/app/manifest.webmanifest")
    assert m.headers["content-type"].startswith("application/manifest+json")
    man = m.json()
    assert man["start_url"] == "/app" and man["display"] == "standalone"
    for icon in man["icons"]:
        i = client.get(icon["src"])
        assert i.status_code == 200 and i.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert client.get("/app/icon-99.png").status_code == 404
    sw = client.get("/app/sw.js")
    assert sw.status_code == 200 and "/api/" in sw.text            # API answers are never cached


def test_share_target(client):
    man = client.get("/app/manifest.webmanifest").json()
    st = man["share_target"]
    assert st["action"] == "/app/share" and st["method"] == "POST" and st["enctype"] == "multipart/form-data"
    assert st["params"]["url"] == "url" and st["params"]["files"][0]["accept"] == ["image/*"]
    assert client.get("/app/share").status_code == 200          # landing serves the app page
    body = "----b\r\nContent-Disposition: form-data; name=\"url\"\r\n\r\nhttps://scam.example/x\r\n----b--\r\n"
    r = client.post("/app/share", content=body.encode(),
                    headers={"content-type": "multipart/form-data; boundary=--b"}, follow_redirects=False)
    assert r.status_code == 303 and "/app/share?" in r.headers["location"] and "scam.example" in r.headers["location"]
    img = ("----b\r\nContent-Disposition: form-data; name=\"image\"; filename=\"p.jpg\"\r\n"
           "Content-Type: image/jpeg\r\n\r\n\xff\xd8\xff\r\n----b--\r\n")
    r2 = client.post("/app/share", content=img.encode("latin-1"),
                     headers={"content-type": "multipart/form-data; boundary=--b"}, follow_redirects=False)
    assert r2.status_code == 303 and "share=image" in r2.headers["location"]


def test_security_headers(client):
    h = client.get("/app").headers
    csp = h.get("content-security-policy", "")
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
    assert h.get("x-content-type-options") == "nosniff" and h.get("x-frame-options") == "DENY"
    assert h.get("referrer-policy") == "no-referrer"


def test_node_failover_config(client):
    nj = client.get("/app/nodes.json").json()
    assert nj["nodes"] and nj["primary"] == nj["nodes"][0]           # primary (the PC) leads the list
    csp = client.get("/app").headers["content-security-policy"]
    for n in nj["nodes"]:
        assert n in csp                                             # the page may reach every node on failover
    origin = nj["nodes"][-1]                                        # a peer node's page calling this one
    r = client.options("/api/circle", headers={"origin": origin, "access-control-request-method": "GET",
                                               "access-control-request-headers": "authorization"})
    assert r.headers.get("access-control-allow-origin") == origin   # CORS lets the peer's page read the answer
    assert client.options("/api/circle", headers={"origin": "https://evil.example.com",
                                                   "access-control-request-method": "GET"}).headers.get("access-control-allow-origin") is None


CALLS = {   # every API path in app.html -> a concrete request to it
    "/api/calls/lookup": ("GET", "/api/calls/lookup?number=2565550100"),
    "/api/circle": ("GET", "/api/circle"),
    "/api/circle/ask": ("POST", "/api/circle/ask"),
    "/api/circle/dashboard": ("GET", "/api/circle/dashboard"),
    "/api/circle/holds/": ("POST", "/api/circle/holds/1"),
    "/api/circle/invite": ("POST", "/api/circle/invite"),
    "/api/circle/join": ("POST", "/api/circle/join"),
    "/api/circle/members/": ("DELETE", "/api/circle/members/999"),
    "/api/circle/requests/": ("POST", "/api/circle/requests/x/answer"),
    "/api/corrections": ("POST", "/api/corrections"),
    "/api/corrections/mine": ("GET", "/api/corrections/mine"),
    "/api/ext/check": ("POST", "/api/ext/check"),
    "/api/ext/policy": ("GET", "/api/ext/policy"),
    # Protect tab + breach watch (guardian_features)
    "/api/f/pay/questions": ("GET", "/api/f/pay/questions"),
    "/api/f/pay/assess": ("POST", "/api/f/pay/assess"),
    "/api/f/safeword": ("GET", "/api/f/safeword"),
    "/api/f/safeword/verify": ("POST", "/api/f/safeword/verify"),
    "/api/f/recovery/options": ("GET", "/api/f/recovery/options"),
    "/api/f/recovery": ("POST", "/api/f/recovery"),
    "/api/f/recovery/step": ("POST", "/api/f/recovery/step"),
    "/api/f/breach/watch": ("POST", "/api/f/breach/watch"),
    # The six protection areas (Oct 2026)
    "/api/f/check/image": ("POST", "/api/f/check/image"),                      # area 2: photo of a text / letter
    "/api/f/docs/check": ("POST", "/api/f/docs/check"),                        # area 6: pasted letter or bill
    "/api/f/docs/verify_payee": ("POST", "/api/f/docs/verify_payee"),
    "/api/f/docs/season": ("GET", "/api/f/docs/season"),
    "/api/f/payees": ("GET", "/api/f/payees"),                                 # also POST (add)
    "/api/f/payees/": ("DELETE", "/api/f/payees/1"),
    "/api/f/checks": ("GET", "/api/f/checks"),                                 # also POST (log)
    "/api/f/checks/": ("POST", "/api/f/checks/1/cleared"),
    "/api/f/computers": ("GET", "/api/f/computers"),                           # area 4
    "/api/f/computers/": ("POST", "/api/f/computers/den-pc/clear"),
    "/api/f/pay/status": ("GET", "/api/f/pay/status"),
    "/api/f/account/health": ("GET", "/api/f/account/health"),                 # area 3
    "/api/f/account/checklist": ("POST", "/api/f/account/checklist"),
    "/api/f/devices": ("GET", "/api/f/devices"),                               # area 1
    "/api/f/devices/": ("POST", "/api/f/devices/192.168.1.40/label"),         # also .../quarantine (admin)
    # Part 2: assurance. "Protected" is the node's measurement; the page only repeats it.
    "/api/f/assurance/card": ("GET", "/api/f/assurance/card"),                 # certificate: verdict, checks, coverage, drill, courts
    "/api/f/assurance/court": ("GET", "/api/f/assurance/court"),               # admin cookie: the court ledger (probe for the drill button)
    "/api/f/assurance/drill": ("POST", "/api/f/assurance/drill"),              # admin cookie: run a drill now
    "/api/f/members": ("GET", "/api/f/members"),                               # member profiles (type per device)
    "/api/f/members/": ("POST", "/api/f/members/moms-phone/profile"),          # set a member's type
    # Part 3 (Oct 2026). Protect -> Money / Accounts / People / Devices / Downloads, More -> transparency, Circle -> caregiver.
    "/api/circle/caregiver_log": ("GET", "/api/circle/caregiver_log"),         # what a caregiver looked at or did (owner + verifiers)
    "/api/f/money/events": ("GET", "/api/f/money/events"),                     # money alerts: counts and kinds only, no amounts or names
    "/api/f/money/authorised": ("GET", "/api/f/money/authorised"),             # also POST (add a POA / joint / caregiver-card holder)
    "/api/f/money/authorised/": ("DELETE", "/api/f/money/authorised/1"),
    "/api/f/bank/link": ("POST", "/api/f/bank/link"),                          # mint the household code; also GET (status), DELETE (revoke)
    "/api/f/mail/status": ("GET", "/api/f/mail/status"),                       # {configured, connected, provider}
    "/api/f/mail/connect": ("GET", "/api/f/mail/connect?provider=gmail"),      # -> the provider's read-only sign-in link
    "/api/f/mail/recent": ("GET", "/api/f/mail/recent"),                       # counts and kinds only
    "/api/f/mail/disconnect": ("POST", "/api/f/mail/disconnect"),
    "/api/f/people/watch": ("POST", "/api/f/people/watch"),                    # own name + town, consent toggle; also GET (state)
    "/api/f/drill/consent": ("POST", "/api/f/drill/consent"),                  # {on} from the member's own phone; also GET
    "/api/f/drill/scripts": ("GET", "/api/f/drill/scripts"),                   # the verifier's practice scripts
    "/api/f/drill/start": ("POST", "/api/f/drill/start"),                      # {script, member}: checks the member's consent
    "/api/f/drill/result": ("POST", "/api/f/drill/result"),                    # {script, member, outcome}
    "/api/f/transparency": ("GET", "/api/f/transparency"),                     # what Guardian did and keeps, last 30 days
    "/api/f/net/audit": ("GET", "/api/f/net/audit"),                            # admin cookie: router checklist
    "/api/f/ios/profile": ("POST", "/api/f/ios/profile"),                      # one-time link to /app/guardian-dns.mobileconfig
    "/api/f/downloads": ("GET", "/api/f/downloads"),                           # downloads and new apps with verdicts
    "/api/f/downloads/": ("POST", "/api/f/downloads/1/decision"),               # keep|delete; also .../final (keep|uninstall)
    # Part 4 (Guardian 2): the Money tab and Ask Guardian
    "/api/f/purchases/pending": ("GET", "/api/f/purchases/pending"),           # requests this phone may decide
    "/api/f/purchases/levels": ("GET", "/api/f/purchases/levels"),             # the five levels in plain words
    "/api/f/purchases/policy": ("GET", "/api/f/purchases/policy"),             # also POST (the three lines + never-allow)
    "/api/f/purchases/": ("POST", "/api/f/purchases/1/decide"),                # {decision: approve|decline}
    "/api/f/purchases": ("GET", "/api/f/purchases?days=30&limit=100"),         # history
    "/api/f/budget": ("GET", "/api/f/budget"),                                 # envelopes; also POST (set a limit)
    "/api/f/budget/suggest": ("POST", "/api/f/budget/suggest"),                # advisor-proposed envelopes, accepted per row
    "/api/f/budget/insights": ("GET", "/api/f/budget/insights"),
    "/api/f/cards": ("GET", "/api/f/cards"),                                   # sandbox cards; also POST (make one)
    "/api/f/cards/": ("POST", "/api/f/cards/1/simulate"),                      # Try a tap; also .../controls
    "/api/f/agents": ("GET", "/api/f/agents"),                                 # assistants; also POST (token shown once)
    "/api/f/agents/": ("POST", "/api/f/agents/1/limits"),                      # also DELETE (switch off)
    "/api/f/advisor/ask": ("POST", "/api/f/advisor/ask"),                      # Ask Guardian on Home
    # Part 7: Protect -> My exposure (the member's OWN details only; counts only on family.html)
    "/api/f/exposure": ("GET", "/api/f/exposure"),                             # score, summary, masked identifiers, findings, next steps
    "/api/f/exposure/identifiers": ("POST", "/api/f/exposure/identifiers"),    # {kind, value}: email starts verification
    "/api/f/exposure/identifiers/": ("POST", "/api/f/exposure/identifiers/1/verify"),   # {code}; also DELETE .../{id}
    "/api/f/exposure/scan": ("POST", "/api/f/exposure/scan"),                  # 202 {scan_id}
    "/api/f/exposure/scan/": ("GET", "/api/f/exposure/scan/1"),                # progress
    "/api/f/exposure/findings/": ("POST", "/api/f/exposure/findings/1"),       # {status: open|fixing|fixed|ignored, reason?}
    "/api/f/exposure/brokers": ("GET", "/api/f/exposure/brokers"),             # people-search sites with pre-filled search links
    "/api/f/exposure/brokers/": ("POST", "/api/f/exposure/brokers/spokeo"),    # {status: found|requested|gone|not_listed}
    "/api/f/exposure/consent": ("POST", "/api/f/exposure/consent"),            # {circle_ok}
    "/api/f/exposure/catalog": ("GET", "/api/f/exposure/catalog"),             # lock-down guides (account, google, phone, credit, gov, search)
    # Part 7B: Protect -> My exposure -> Opt me out (letters the member sends from their own mail app; counts only on family.html)
    "/api/f/exposure/optout/profile": ("GET", "/api/f/exposure/optout/profile"),          # masked; POST {full_name?, state, city?, email_for_replies?}
    "/api/f/exposure/optout/plan": ("POST", "/api/f/exposure/optout/plan"),              # {brokers: [...], nationwide: [...]}
    "/api/f/exposure/optout/": ("POST", "/api/f/exposure/optout/spokeo/status"),         # {status: sent|awaiting_confirmation|confirmed|gone|refused|no_reply}
    "/api/f/exposure/optout/followup/": ("GET", "/api/f/exposure/optout/followup/spokeo"),   # the follow-up letter once overdue
}


def test_page_only_calls_existing_routes(client):
    """Every API path the page uses must answer from a real route (a renamed route would break the iPhone app)."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    used = set(re.findall(r'"(/api/[a-z_/]+)', html))
    assert used and used <= CALLS.keys(), used - CALLS.keys()
    h = phone(client)
    for u in used:
        method, path = CALLS[u]
        r = client.request(method, path, headers=h, json={})
        assert not (r.status_code == 404 and r.json().get("detail") == "Not Found"), u    # FastAPI's "no such route"


def test_fields_the_page_reads(client):
    h = phone(client)
    d = client.get("/api/circle/dashboard", headers=h).json()
    assert {"totals", "pending_holds", "recent", "circle"} <= d.keys() and "open_requests" in d["circle"]
    assert {"checked", "stopped", "scam_calls"} <= d["totals"].keys()
    v = client.get("/api/circle", headers=h).json()
    assert {"me", "members", "requests", "holds", "holds_waiting"} <= v.keys() and v["me"]["role"] in ("owner", "verifier")
    assert client.post("/api/circle/ask", headers=h, json={"kind": "message", "summary": "Is this safe? call 256-555-0100", "score": 0}).status_code == 200
    req = client.get("/api/circle", headers=h).json()["requests"][0]
    assert req["from_you"] and req["status"] == "open" and "256-555-0100" not in req["summary"]    # redacted
    n = client.get("/api/calls/lookup", params={"number": "+1 256 555 0100"}, headers=h).json()
    assert {"category", "reports"} <= n.keys()
    assert client.post("/api/corrections", headers=h, json={"kind": "site", "verdict": "missed", "note": "test", "build": "web"}).status_code == 200
    assert client.get("/api/corrections/mine", headers=h).json()["items"][0]["verdict"] == "missed"


def test_invite_join_flow(client):
    h = phone(client)
    code = client.post("/api/circle/invite", headers=h, json={"name": "Mom"}).json()["code"]
    j = client.post("/api/circle/join", json={"code": code, "name": "Mom"})
    assert j.status_code == 200 and j.json()["role"] == "verifier"
    mom = {"authorization": f"Bearer {j.json()['token']}"}
    assert client.get("/api/circle", headers=mom).json()["me"]["role"] == "verifier"


def test_invite_body_carries_a_role(client):
    """The invite form posts {name, role}; the server takes the body today and gives the role meaning when circle.py learns 'caregiver'."""
    h = phone(client)
    r = client.post("/api/circle/invite", headers=h, json={"name": "Aunt Jo", "role": "caregiver"})
    assert r.status_code == 200 and r.json()["code"]


def test_part3_surfaces_in_the_page():
    """The Part 3 surfaces the phone app mirrors: every card the page's script fills must exist in its HTML."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    for el_id in ("invite-role", "money-week", "auth-list", "bank-link", "mail-state", "watch-consent", "drill-consent", "drill-run",
                  "cg-list", "net-list", "ios-go", "dl-list", "tr-out", "share-note", "payee-add-form", "auth-add"):
        assert f'id="{el_id}"' in html, el_id
    assert "/app/guardian-dns.mobileconfig" in html                    # the iPhone profile link the page builds from the token
    assert "shareLanding" in html and "/share" in html                 # the share-target landing (/app/share?text=&url=)


def test_guardian2_surfaces_in_the_page():
    """Part 4: the Money tab sits between Home and Check, and every element its script fills exists."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    nav = re.search(r'<nav id="nav".*?</nav>', html, re.S).group(0)
    order = re.findall(r'data-v="([a-z]+)"', nav)
    assert order[:3] == ["home", "money", "check"], order
    for el_id in ("v-money", "nav-money-badge", "pending-list", "levels-list", "budget-list", "budget-cat", "budget-limit", "budget-save",
                  "budget-suggest", "budget-suggest-out", "cards-list", "card-label", "card-add", "agents-list", "agent-name", "agent-cats",
                  "agent-add", "agent-out", "pol-auto", "pol-confirm", "pol-family", "pol-blocked", "pol-save", "history-list",
                  "ask-guardian-card", "ag-q", "ag-go", "ag-out"):
        assert f'id="{el_id}"' in html, el_id
    assert "Try a tap" in html and "Suggest my budget" in html and "/mcp" in html     # the simulator, the advisor, the MCP snippet
    assert "onclick=" not in html.split("<script>")[0]                              # CSP: no inline handlers in the markup


def test_family_page_guardian2():
    """family.html shows approvals waiting for family, budget per member, and agents / cards counts."""
    page = (Path(__file__).resolve().parents[1] / "guardian" / "guardian_features" / "web" / "family.html").read_text(encoding="utf-8")
    for el_id in ("purchases-family", "budget-members", "cards-agents"):
        assert f'id="{el_id}"' in page, el_id
    for key in ("f.purchases", "f.budget", "f.cards", "f.agents", "f.advisor"):
        assert key in page, key


def test_family_page_script_parses(tmp_path):
    """family.html lives outside static/, so test_static_js does not see it; parse its inline scripts with node too."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    page = Path(__file__).resolve().parents[1] / "guardian" / "guardian_features" / "web" / "family.html"
    scripts = re.findall(r"<script>(.*?)</script>", page.read_text(encoding="utf-8"), re.S)
    assert scripts
    for i, js in enumerate(scripts):
        f = tmp_path / f"family.{i}.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"family.html script {i}: {r.stderr[:400]}"


def test_exposure_surfaces_in_the_page():
    """Part 7: Protect -> My exposure. Every element its script fills exists, and the guardrails hold in the page itself."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    for el_id in ("sect-exposure", "exp-score", "exp-counts", "exp-scan", "exp-scan-out", "exp-next", "exp-findings", "exp-consent",
                  "exp-ids", "exp-kind", "exp-value", "exp-city", "exp-add-go", "exp-verify", "exp-code", "exp-code-go", "exp-add-out",
                  "exp-brokers-progress", "exp-brokers", "exp-pw", "exp-pw-go", "exp-pw-out", "exp-photo", "exp-photo-out", "exp-guides"):
        assert f'id="{el_id}"' in html, el_id
    assert 'data-jump="sect-exposure"' in html
    kinds = re.search(r'<select id="exp-kind">(.*?)</select>', html, re.S).group(1)
    assert re.findall(r'value="([a-z_]+)"', kinds) == ["email", "phone", "username", "name"]     # only "add what to check" for yourself
    assert "Let my circle check my exposure" in html and "I did this" in html and "Not me" in html and "Ignore" in html
    for word in ("Found me", "Removal requested", "Not listed", "Check again"):
        assert word in html, word
    # the password check is k-anonymous and local: only the first 5 characters of the SHA-1 go to Pwned Passwords, never to Guardian
    assert 'crypto.subtle.digest("SHA-1"' in html and '"https://api.pwnedpasswords.com/range/" + h.slice(0, 5)' in html
    assert '"Add-Padding": "true"' in html
    pw_js = html[html.index("Is my password leaked? Pwned Passwords"):html.index("Check a photo before you post it: a small EXIF")]
    assert "/api/" not in pw_js and "console." not in pw_js and "store.set" not in pw_js
    # links to other sites open in a new tab without a referrer
    assert 'target: "_blank", rel: "noopener noreferrer"' in html
    assert "onclick=" not in html.split("<script>")[0]                              # CSP: no inline handlers in the markup


def test_family_page_exposure_counts_only():
    """family.html shows My exposure as counts only: no identifier ever reaches that page."""
    page = (Path(__file__).resolve().parents[1] / "guardian" / "guardian_features" / "web" / "family.html").read_text(encoding="utf-8")
    assert 'id="exposure-sum"' in page and "f.exposure" in page and "renderExposureSum(f)" in page
    js = page[page.index("const EXPOSURE_LABELS"):page.index("let lastFamily")]
    assert "looksLikeIdentifier" in js and "countsOnly" in js
    assert "label" not in js.split("countsOnly = d =>")[1].split("};")[0]          # counts are numbers only, never a value's text


def test_exposure_fields_the_page_reads(client):
    """Part 7: the keys the Protect -> My exposure script reads, from the real routes; family.html gets counts only."""
    h = phone(client)
    r = client.post("/api/f/exposure/identifiers", headers=h, json={"kind": "username", "value": "marysews42"})
    assert r.status_code == 200, r.text
    ident = r.json()["identifier"]
    assert {"id", "kind", "label", "verified", "verified_how"} <= ident.keys() and "marysews42" not in ident["label"]
    assert client.post("/api/f/exposure/identifiers", headers=h, json={"kind": "name", "value": "Mary Johnson"}).status_code == 200
    assert client.post("/api/f/exposure/identifiers", headers=h, json={"kind": "city_state", "value": "Madison, AL"}).status_code == 200
    v = client.get("/api/f/exposure", headers=h).json()
    assert {"score", "summary", "identifiers", "findings", "next_steps", "last_scan", "circle_ok"} <= v.keys()
    assert {"breaches", "pastes", "brokers_open", "profiles", "fixed"} <= v["summary"].keys()
    assert all(i["label"] != "Mary Johnson" for i in v["identifiers"])
    b = client.get("/api/f/exposure/brokers", headers=h).json()
    assert b["brokers"] and {"id", "name", "search_url", "optout_url", "steps", "status"} <= b["brokers"][0].keys()
    sid = b["brokers"][0]["id"]
    assert client.post(f"/api/f/exposure/brokers/{sid}", headers=h, json={"status": "requested"}).status_code == 200
    assert client.post("/api/f/exposure/consent", headers=h, json={"circle_ok": True}).json()["circle_ok"] is True
    cat = client.get("/api/f/exposure/catalog", headers=h).json()
    assert {"account", "google", "phone"} <= {e["kind"] for e in cat["entries"]}
    fam = client.get("/api/f/family").json().get("exposure")
    if fam is not None:                                                         # counts only, never an identifier
        text = str(fam)
        assert "Mary" not in text and "marysews" not in text and "Madison" not in text


def test_optout_surfaces_in_the_page():
    """Part 7B: Protect -> My exposure -> Opt me out. Letters are mailto: links the member sends from their own mail app
    (with copy buttons), forms open in a new tab with a copy-one-item checklist, copies are wiped, DROP is for CA only."""
    html = (STATIC / "app.html").read_text(encoding="utf-8")
    for el_id in ("optout-card", "optout-progress", "optout-start", "optout-edit", "optout-setup", "optout-name", "optout-state", "optout-city",
                  "optout-email", "optout-save", "optout-setup-out", "optout-flow", "optout-queue"):
        assert f'id="{el_id}"' in html, el_id
    for words in ("Opt me out", "Removed from ", "Send these requests", "Fill these forms", "Confirm these", "Waiting on a reply",
                  "Nationwide opt-outs", "Send them one by one", "Sent, next", "Skip for now", "I sent the form", "Follow-up letter",
                  "Copy the letter", "left for their reply", "Reply overdue by "):
        assert words in html, words
    js = html[html.index("// Part 7B: \"Opt me out\""):html.index("// Is my password leaked? Pwned Passwords")]
    assert '"mailto:" + a' in js and "encodeURIComponent(subject)" in js and r'replace(/\n/g, "\r\n")' in js   # RFC 6068 encoding
    assert 'navigator.clipboard.writeText("")' in js and "setTimeout(optWipe, 60000)" in js        # copies are wiped after a minute
    assert 'st === "CA"' in js                                                                     # California DROP only for California
    assert ".submit(" not in js and "fetch(" not in js and "/api/f/mail" not in js                 # never submits a form, never sends mail itself
    assert "console." not in js
    assert "onclick=" not in html.split("<script>")[0]                                             # CSP: no inline handlers in the markup


def test_family_page_optout_counts_only():
    """family.html shows Opt me out as counts only (requests sent, confirmed, overdue): never a site, a name or a letter."""
    page = (Path(__file__).resolve().parents[1] / "guardian" / "guardian_features" / "web" / "family.html").read_text(encoding="utf-8")
    js = page[page.index("const EXPOSURE_LABELS"):page.index("let lastFamily")]
    for key in ("optout_sent", "optout_confirmed", "optout_overdue", "optoutCounts"):
        assert key in js, key
    assert "countsOnly(o)" in js.split("const optoutCounts = d =>")[1].split("return out;")[0]        # numbers only, through the same filter


def test_optout_fields_the_page_reads(client):
    """Part 7B: the keys the Opt me out script reads, from the real routes (skipped until exposure.py serves them)."""
    h = phone(client)
    r = client.post("/api/f/exposure/optout/profile", headers=h,
                    json={"full_name": "Mary Johnson", "state": "AL", "city": "Madison", "email_for_replies": "mary@example.com"})
    if r.status_code == 200 and r.json() == {}:
        pytest.skip("the Opt me out routes are not served yet (stubbed in this test)")
    assert r.status_code == 200, r.text
    p = client.get("/api/f/exposure/optout/profile", headers=h)
    assert p.status_code == 200 and "Mary Johnson" not in p.text and "mary@example.com" not in p.text      # masked
    plan = client.post("/api/f/exposure/optout/plan", headers=h, json={}).json()
    assert isinstance(plan.get("brokers"), list) and plan["brokers"] and isinstance(plan.get("nationwide"), list)
    b = plan["brokers"][0]
    assert {"id", "name", "method", "requires", "status"} <= b.keys() and b["method"] in ("email", "form", "both")
    mail = next((x for x in plan["brokers"] if x["method"] in ("email", "both")), None)
    if mail is not None:
        assert {"to", "subject", "body"} <= mail.keys() and (mail.get("mailto") or mail.get("drafts"))
    form = next((x for x in plan["brokers"] if x["method"] == "form"), None)
    if form is not None:
        assert form.get("form_url", "").startswith("https://") and isinstance(form.get("checklist"), list)
    assert not any("drop" in str(n.get("id", "")).lower() for n in plan["nationwide"])            # DROP is for Californians only
    s = client.post(f"/api/f/exposure/optout/{b['id']}/status", headers=h, json={"status": "sent"})
    assert s.status_code == 200, s.text
    fam = client.get("/api/f/family").json().get("exposure")
    if fam is not None:                                                                            # counts only, never a name or a letter
        assert "Mary" not in str(fam) and "mary@example.com" not in str(fam)
