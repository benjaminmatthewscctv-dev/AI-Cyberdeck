"""Part 9 P1: HTTPS for the app without Tailscale. A fake ACME directory and a fake DuckDNS behind httpx.MockTransport
(no network), split-horizon DNS answers per client, the TLS server on a local port, Quick setup and /pair."""
import asyncio
import base64
import datetime as dt
import hashlib
import json
import socket
import ssl
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.x509.oid import NameOID
from dnslib import QTYPE, RR, A, DNSRecord

from features_harness import DEV, build
from guardian.config import Settings
from guardian.db import DB
from guardian.dns_server import DNSHandler
from guardian.guardian_features import certs as cmod
from guardian.pipeline import DeviceRegistry

BASE = "https://acme.test"
NAME = "app.smith-home.duckdns.org"          # the app's HTTPS host
BARE = "smith-home.duckdns.org"              # the DuckDNS name itself: the WireGuard endpoint
CERT_NAME = "*.smith-home.duckdns.org"
TOKEN = "duck-token-123"


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _pub_from_jwk(j: dict) -> ec.EllipticCurvePublicKey:
    assert j["kty"] == "EC" and j["crv"] == "P-256"
    return ec.EllipticCurvePublicNumbers(int.from_bytes(_b64d(j["x"]), "big"), int.from_bytes(_b64d(j["y"]), "big"),
                                         ec.SECP256R1()).public_key()


def _thumb(j: dict) -> str:
    raw = json.dumps({k: j[k] for k in ("crv", "kty", "x", "y")}, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(hashlib.sha256(raw).digest()).rstrip(b"=").decode()


class FakeAcme:
    """An RFC 8555 server in miniature: checks every JWS signature, nonce and url, validates dns-01 against the TXT
    value the fake DuckDNS holds, and signs the CSR with its own test CA."""

    def __init__(self, days=90):
        self.days = days
        self.nonces: set[str] = set()
        self.accounts: dict[str, dict] = {}
        self.txt = None
        self.duck_calls: list[dict] = []
        self.counts = {"new-acct": 0, "new-order": 0, "finalize": 0}
        self.fail_validation = False
        self.bad_nonce_once = False
        self.order_lag = 0              # order GETs that still say "pending" after the authorization turned valid
        self.not_ready_once = False     # the first finalize is refused with orderNotReady (seen live at Let's Encrypt)
        self.ca_key = ec.generate_private_key(ec.SECP256R1())
        now = dt.datetime.now(dt.timezone.utc)
        subj = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Fake Test CA")])
        self.ca_cert = (x509.CertificateBuilder().subject_name(subj).issuer_name(subj).public_key(self.ca_key.public_key())
                        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
                        .not_valid_after(now + dt.timedelta(days=3650))
                        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
                        .sign(self.ca_key, hashes.SHA256()))
        self._reset_order()
        self.issued: list[x509.Certificate] = []

    def _reset_order(self):
        self.order = {"status": "pending", "identifiers": [], "authorizations": [f"{BASE}/authz/1"],
                      "finalize": f"{BASE}/finalize/1"}
        self.authz = {"status": "pending", "identifier": None,
                      "challenges": [{"type": "http-01", "url": f"{BASE}/chall/0", "token": "httptok", "status": "pending"},
                                     {"type": "dns-01", "url": f"{BASE}/chall/1", "token": "dnstok-" + str(time.time_ns()),
                                      "status": "pending"}]}
        self.pem = b""

    def _nonce(self) -> str:
        n = base64.urlsafe_b64encode(hashlib.sha256(str(time.time_ns()).encode() + bytes(len(self.nonces))).digest()[:12]).decode().rstrip("=")
        self.nonces.add(n)
        return n

    def _reply(self, status=200, body=None, headers=None, content=None, ctype="application/json"):
        h = {"Replay-Nonce": self._nonce(), "Content-Type": ctype, **(headers or {})}
        if content is not None:
            return httpx.Response(status, content=content, headers=h)
        return httpx.Response(status, json=body if body is not None else {}, headers=h)

    def _problem(self, status, kind, detail):
        return self._reply(status, {"type": f"urn:ietf:params:acme:error:{kind}", "detail": detail},
                           ctype="application/problem+json")

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.host == "www.duckdns.org":
            q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            self.duck_calls.append(q)
            if q.get("token") != TOKEN or q.get("domains") != "smith-home":
                return httpx.Response(200, text="KO")
            self.txt = None if q.get("clear") == "true" else q.get("txt")
            return httpx.Response(200, text="OK")
        assert request.url.host == "acme.test", url
        path = request.url.path
        if request.method == "GET" and path == "/directory":
            return httpx.Response(200, json={"newNonce": f"{BASE}/new-nonce", "newAccount": f"{BASE}/new-acct",
                                             "newOrder": f"{BASE}/new-order"})
        if request.method == "HEAD" and path == "/new-nonce":
            return httpx.Response(200, headers={"Replay-Nonce": self._nonce()})
        assert request.method == "POST" and request.headers["content-type"] == "application/jose+json"
        jws = json.loads(request.content)
        protected = json.loads(_b64d(jws["protected"]))
        assert protected["alg"] == "ES256" and protected["url"] == url
        if self.bad_nonce_once:
            self.bad_nonce_once = False
            return self._problem(400, "badNonce", "stale nonce")
        if protected["nonce"] not in self.nonces:
            return self._problem(400, "badNonce", "unknown nonce")
        self.nonces.discard(protected["nonce"])
        if "jwk" in protected:
            assert path == "/new-acct", "only newAccount may be signed with the jwk"
            account_jwk = protected["jwk"]
        else:
            account_jwk = self.accounts[protected["kid"]]
        sig = _b64d(jws["signature"])
        assert len(sig) == 64
        _pub_from_jwk(account_jwk).verify(encode_dss_signature(int.from_bytes(sig[:32], "big"), int.from_bytes(sig[32:], "big")),
                                          f"{jws['protected']}.{jws['payload']}".encode(), ec.ECDSA(hashes.SHA256()))
        payload = json.loads(_b64d(jws["payload"])) if jws["payload"] else None
        if path == "/new-acct":
            assert payload == {"termsOfServiceAgreed": True}
            self.counts["new-acct"] += 1
            kid = f"{BASE}/acct/{_thumb(account_jwk)[:8]}"
            self.accounts[kid] = account_jwk
            return self._reply(201, {"status": "valid"}, {"Location": kid})
        if path == "/new-order":
            self.counts["new-order"] += 1
            self._reset_order()
            self.order["identifiers"] = payload["identifiers"]
            self.authz["identifier"] = payload["identifiers"][0]
            self.order_kid = protected["kid"]
            return self._reply(201, self.order, {"Location": f"{BASE}/order/1"})
        if path == "/authz/1":
            assert payload is None
            return self._reply(200, self.authz)
        if path == "/chall/1":
            assert payload == {}
            ch = self.authz["challenges"][1]
            want = base64.urlsafe_b64encode(hashlib.sha256(
                f"{ch['token']}.{_thumb(self.accounts[protected['kid']])}".encode()).digest()).rstrip(b"=").decode()
            ok = self.txt == want and not self.fail_validation
            ch["status"] = "valid" if ok else "invalid"
            self.authz["status"] = "valid" if ok else "invalid"
            if not ok:
                ch["error"] = {"type": "urn:ietf:params:acme:error:unauthorized", "detail": "Incorrect TXT record found"}
                self.order["status"] = "invalid"
            else:
                self.order["status"] = "ready"
            return self._reply(200, ch)
        if path == "/order/1":
            if self.order_lag > 0 and self.order["status"] == "ready":
                self.order_lag -= 1
                return self._reply(200, {**self.order, "status": "pending"})
            return self._reply(200, self.order)
        if path == "/finalize/1":
            self.counts["finalize"] += 1
            if self.not_ready_once:
                self.not_ready_once = False
                return self._problem(403, "orderNotReady", 'Order\'s status ("pending") is not acceptable for finalization')
            assert self.order["status"] == "ready"
            csr = x509.load_der_x509_csr(_b64d(payload["csr"]))
            assert csr.is_signature_valid
            names = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
            assert names == [i["value"] for i in self.order["identifiers"]]
            now = dt.datetime.now(dt.timezone.utc)
            leaf = (x509.CertificateBuilder().subject_name(csr.subject).issuer_name(self.ca_cert.subject)
                    .public_key(csr.public_key()).serial_number(x509.random_serial_number())
                    .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=self.days))
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
                    .sign(self.ca_key, hashes.SHA256()))
            self.issued.append(leaf)
            self.pem = leaf.public_bytes(serialization.Encoding.PEM) + self.ca_cert.public_bytes(serialization.Encoding.PEM)
            self.order["status"] = "valid"
            self.order["certificate"] = f"{BASE}/cert/1"
            return self._reply(200, self.order)
        if path == "/cert/1":
            assert request.headers.get("accept") == "application/pem-certificate-chain"
            return self._reply(200, content=self.pem, ctype="application/pem-certificate-chain")
        raise AssertionError(f"unexpected {request.method} {url}")


async def _no_sleep(_s):
    return None


def manager(tmp_path, fake=None, env=None, now=None):
    env = {"DUCKDNS_DOMAIN": "smith-home", "DUCKDNS_TOKEN": TOKEN, "ACME_DIRECTORY": f"{BASE}/directory", **(env or {})}
    fake = fake or FakeAcme()
    m = cmod.CertManager(tmp_path / "certs", env=lambda k: env.get(k, ""),
                         http_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler)))
    m.sleep = _no_sleep
    m.dns_wait_s = 0
    m.poll_every = 0
    hardened = []
    m.harden = lambda p: hardened.append(p.name)
    if now is not None:
        m.now = now
    return m, fake, hardened


# ---------------------------------------------------------------- the ACME flow
async def test_issue_on_a_fake_directory(tmp_path):
    m, fake, hardened = manager(tmp_path)
    seen = []
    m.listeners.append(lambda: seen.append(1))
    assert m.configured() and not m.active() and m.public_url() is None and m.split_name() is None
    st = await m.ensure()
    assert st["active"] and st["error"] is None and seen == [1]
    assert m.public_url() == f"https://{NAME}:8443" and m.split_name() == NAME
    assert fake.counts == {"new-acct": 1, "new-order": 1, "finalize": 1}
    assert fake.order["identifiers"] == [{"type": "dns", "value": CERT_NAME}]
    # the TXT record was set for the check and cleared afterwards
    assert [c.get("clear") for c in fake.duck_calls] == [None, "true"] and fake.txt is None
    # files are where the docs say, every one tightened to owner-only (temp file and final file)
    d = tmp_path / "certs"
    for f in ("account.key", "account.json", "privkey.pem", "fullchain.pem", "state.json"):
        assert (d / f).exists(), f
        assert f in hardened, f
    assert json.loads((d / "account.json").read_text())["kid"].startswith(f"{BASE}/acct/")
    # the DuckDNS token is never written anywhere
    for f in d.iterdir():
        assert TOKEN not in f.read_text(errors="replace")
    info = m.cert_info()
    assert info["names"] == [CERT_NAME] and 89 < m.days_left() <= 90
    # a second check with plenty of days left does nothing
    await m.ensure()
    assert fake.counts["new-order"] == 1


async def test_renews_with_less_than_30_days_left_and_keeps_the_account(tmp_path):
    clock = {"t": time.time()}
    m, fake, _ = manager(tmp_path, now=lambda: clock["t"])
    await m.ensure()
    first_serial = fake.issued[-1].serial_number
    clock["t"] += 59 * 86400                       # 31 days left: not yet
    assert not m.needs_renewal()
    await m.ensure()
    assert fake.counts["new-order"] == 1
    clock["t"] += 2 * 86400                        # 29 days left: renew
    assert m.needs_renewal() and m.active()
    await m.ensure()
    assert fake.counts == {"new-acct": 1, "new-order": 2, "finalize": 2}
    leaf = x509.load_pem_x509_certificates((tmp_path / "certs" / "fullchain.pem").read_bytes())[0]
    assert leaf.serial_number != first_serial and leaf.serial_number == fake.issued[-1].serial_number
    # an expired certificate is not active and is replaced
    clock["t"] += 200 * 86400
    assert not m.active() and m.public_url() is None and m.split_name() is None


async def test_off_until_both_duckdns_settings_exist(tmp_path):
    def boom(request):
        raise AssertionError("no request may be made while HTTPS is off")
    for env in ({"DUCKDNS_TOKEN": ""}, {"DUCKDNS_DOMAIN": ""}, {"DUCKDNS_DOMAIN": "not a name!"}):
        m, _, _ = manager(tmp_path, env=env)
        m.http_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(boom))
        assert not m.configured() and m.name() is None
        st = await m.ensure(force=True)
        assert st["configured"] is False and st["active"] is False
    m, _, _ = manager(tmp_path, env={"DUCKDNS_TOKEN": ""})
    item = m.quick_item({})
    assert item["id"] == "https" and item["ok"] is None and item["action"] == {"kind": "settings", "key": "DUCKDNS_TOKEN", "label": "Add it"}
    # saved in server.env but not loaded yet: restart
    item = m.quick_item({"DUCKDNS_DOMAIN": "smith-home", "DUCKDNS_TOKEN": "x"})
    assert item["ok"] is False and item["action"]["kind"] == "restart"


async def test_failed_check_backs_off_and_still_clears_the_txt_record(tmp_path):
    clock = {"t": time.time()}
    m, fake, _ = manager(tmp_path, now=lambda: clock["t"])
    fake.fail_validation = True
    st = await m.ensure()
    assert not st["active"] and "Incorrect TXT record" in st["error"]
    assert st["next_try"] == pytest.approx(clock["t"] + cmod.RETRY_AFTER_FAIL_S)
    assert fake.txt is None and fake.duck_calls[-1].get("clear") == "true"
    assert 6 * 3600 - 5 <= m.next_delay() <= 6 * 3600
    item = m.quick_item({})
    assert item["ok"] is False and "No certificate yet" in item["detail"] and "tries again" in item["detail"]
    fake.fail_validation = False
    st = await m.ensure()
    assert st["active"] and st["error"] is None and m.next_delay() == cmod.CHECK_EVERY_S


async def test_bad_nonce_is_retried_once(tmp_path):
    m, fake, _ = manager(tmp_path)
    fake.bad_nonce_once = True
    assert (await m.ensure())["active"]


async def test_duckdns_refusal_is_plain_and_never_shows_the_token(tmp_path):
    m, fake, _ = manager(tmp_path, env={"DUCKDNS_TOKEN": "wrong-token-xyz"})
    st = await m.ensure()
    assert not st["active"] and "DuckDNS refused" in st["error"]
    assert "wrong-token-xyz" not in json.dumps(st) and "wrong-token-xyz" not in (tmp_path / "certs" / "state.json").read_text()


def test_settings_parsing(tmp_path):
    m, _, _ = manager(tmp_path, env={"DUCKDNS_DOMAIN": "Smith-Home.duckdns.org", "HTTPS_PORT": "443", "ACME_DIRECTORY": "staging"})
    assert m.name() == NAME and m.https_port() == 443 and m.directory_url() == cmod.DIRECTORIES["staging"]
    m, _, _ = manager(tmp_path, env={"HTTPS_PORT": "nope", "ACME_DIRECTORY": "http://plain.example/dir"})
    assert m.https_port() == 8443 and m.directory_url() == cmod.DIRECTORIES["production"]
    m, _, _ = manager(tmp_path, env={"ACME_DIRECTORY": ""})
    assert m.directory_url() == cmod.DIRECTORIES["production"]


def test_dns01_value_matches_rfc8555(tmp_path):
    key = cmod.new_key()
    thumb = _thumb(cmod.jwk(key))
    assert cmod.thumbprint(key) == thumb
    want = base64.urlsafe_b64encode(hashlib.sha256(f"tok.{thumb}".encode()).digest()).rstrip(b"=").decode()
    assert cmod.dns01_value(key, "tok") == want


# ---------------------------------------------------------------- split-horizon DNS
class _Det:
    async def decide(self, qname, device):
        return None

    def _cache_get(self, host):
        return None


def _handler(name=NAME):
    s = Settings(data_dir=Path("."), offline=True, lan_subnets="192.168.1.0/24", dns_binds=["192.168.1.32", "127.0.0.1"],
                 dns_bind="192.168.1.32")
    db = DB(":memory:")
    h = DNSHandler(s, _Det(), DeviceRegistry(db, s), db)
    h.split_name = lambda: name
    forwarded = []

    async def forward(data, over_tcp):
        req = DNSRecord.parse(data)
        forwarded.append(str(req.q.qname).rstrip("."))
        reply = req.reply()
        if req.q.qtype == QTYPE.A:
            reply.add_answer(RR(req.q.qname, QTYPE.A, rdata=A("81.2.69.142"), ttl=60))
        return reply.pack()
    h.forward = forward
    return h, forwarded


async def _ask(h, qname, client, qtype="A"):
    return DNSRecord.parse(await h.handle(DNSRecord.question(qname, qtype).pack(), client))


async def test_split_horizon_answers_per_client():
    h, fwd = _handler()
    lan = await _ask(h, NAME, "192.168.1.40")
    assert [str(r.rdata) for r in lan.rr] == ["192.168.1.32"] and lan.rr[0].ttl == 60
    tun = await _ask(h, NAME.upper() + ".", "10.66.66.2")
    assert [str(r.rdata) for r in tun.rr] == ["10.66.66.1"]
    sub = await _ask(h, "www." + NAME, "10.66.66.7")
    assert [str(r.rdata) for r in sub.rr] == ["10.66.66.1"]
    mapped = await _ask(h, NAME, "::ffff:192.168.1.50")
    assert [str(r.rdata) for r in mapped.rr] == ["192.168.1.32"]
    assert fwd == []
    # no IPv6 / HTTPS-record answer that could point a home client at the public side
    for qtype in ("AAAA", "HTTPS"):
        r = await _ask(h, NAME, "192.168.1.40", qtype)
        assert r.header.rcode == 0 and not r.rr
    assert fwd == []
    # other record types (the ACME TXT check, CAA) resolve normally
    await _ask(h, "_acme-challenge." + NAME, "192.168.1.40", "TXT")
    assert fwd == ["_acme-challenge." + NAME]
    # other private clients (not the home network, not the tunnel), loopback, and look-alike names: the public answer
    for qname, client in ((NAME, "172.16.0.5"), (NAME, "127.0.0.1"), ("evil" + NAME, "192.168.1.40"),
                          (BARE, "192.168.1.40"), (BARE, "10.66.66.2"),        # the tunnel endpoint stays public
                          ("smith-home.duckdns.org.evil.example", "192.168.1.40")):
        r = await _ask(h, qname, client)
        assert [str(x.rdata) for x in r.rr] == ["81.2.69.142"], (qname, client)
    # public clients are still refused (never an open resolver)
    assert (await _ask(h, NAME, "8.8.8.8")).header.rcode == 5


async def test_split_horizon_off_without_a_certificate_and_never_breaks_a_lookup():
    h, fwd = _handler(name=None)
    r = await _ask(h, NAME, "192.168.1.40")
    assert [str(x.rdata) for x in r.rr] == ["81.2.69.142"] and fwd == [NAME]

    def broken():
        raise RuntimeError("boom")
    h.split_name = broken
    r = await _ask(h, NAME, "10.66.66.2")
    assert [str(x.rdata) for x in r.rr] == ["81.2.69.142"]
    # no LAN address known (DNS bound to 0.0.0.0 only): home clients get the public answer, the tunnel still works
    h, fwd = _handler()
    h.s.dns_binds, h.s.dns_bind = ["0.0.0.0"], "0.0.0.0"
    assert [str(x.rdata) for x in (await _ask(h, NAME, "192.168.1.40")).rr] == ["81.2.69.142"]
    assert [str(x.rdata) for x in (await _ask(h, NAME, "10.66.66.2")).rr] == ["10.66.66.1"]


async def test_split_horizon_follows_the_manager(tmp_path):
    m, _, _ = manager(tmp_path)
    h, fwd = _handler()
    h.split_name = m.split_name
    assert [str(x.rdata) for x in (await _ask(h, NAME, "192.168.1.40")).rr] == ["81.2.69.142"]
    await m.ensure()
    assert [str(x.rdata) for x in (await _ask(h, NAME, "192.168.1.40")).rr] == ["192.168.1.32"]


# ---------------------------------------------------------------- the TLS server
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _https_get(port: int, ca_pem: bytes, path: str = "/ping") -> tuple[str, int]:
    ctx = ssl.create_default_context(cadata=ca_pem.decode())
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port, ssl=ctx, server_hostname=NAME), 5)
    try:
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
        writer.write(f"GET {path} HTTP/1.1\r\nHost: {NAME}:{port}\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()
    return data.decode(errors="replace"), x509.load_der_x509_certificate(der).serial_number


async def test_tls_server_starts_on_the_certificate_and_reloads_on_renewal(tmp_path):
    from fastapi import FastAPI
    app = FastAPI()
    started = []

    @app.on_event("startup")
    async def _s():
        started.append(1)

    @app.get("/ping")
    async def ping():
        return {"pong": True}

    port = _free_port()
    m, fake, _ = manager(tmp_path, env={"HTTPS_PORT": str(port)})
    srv = cmod.HttpsServer(app, m, host="127.0.0.1")
    srv.start()
    try:
        await asyncio.sleep(0.2)
        assert not m.listening                      # no certificate yet: nothing listens
        await m.ensure()
        for _ in range(50):
            if m.listening:
                break
            await asyncio.sleep(0.1)
        assert m.listening and m.serving_url() == f"https://{NAME}:{port}"
        await asyncio.sleep(0.2)
        ca = fake.ca_cert.public_bytes(serialization.Encoding.PEM)
        text, serial = await _https_get(port, ca)
        assert "200 OK" in text and '"pong":true' in text and serial == fake.issued[0].serial_number
        await m.ensure(force=True)                  # renewal: the running server picks up the new certificate
        text, serial = await _https_get(port, ca)
        assert "200 OK" in text and serial == fake.issued[1].serial_number != fake.issued[0].serial_number
        assert started == []                        # lifespan off: the app's startup work runs once, on :8080
    finally:
        await srv.stop()
    assert not m.listening


async def test_tls_server_reports_a_busy_port(tmp_path, monkeypatch):
    from fastapi import FastAPI
    monkeypatch.setattr(cmod, "LISTEN_RETRY_S", 0.05)
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    try:
        m, fake, _ = manager(tmp_path, env={"HTTPS_PORT": str(port)})
        await m.ensure()
        srv = cmod.HttpsServer(FastAPI(), m, host="127.0.0.1")
        srv.start()
        await asyncio.sleep(0.2)
        assert not m.listening and f"Port {port}" in m.listen_error and m.serving_url() is None
        m.listening = False
        item = m.quick_item({})
        assert item["ok"] is False and "not running" in item["detail"]
        await srv.stop()
    finally:
        blocker.close()


# ---------------------------------------------------------------- routes, Quick setup, /pair
async def test_node_route_tells_the_app_its_https_address(tmp_path):
    c, admin, store, sent, deps, res = build(tmp_path, cmod, extra_deps={"settings": SimpleNamespace(data_dir=tmp_path)})
    m = deps["app"].state.certs
    fake = FakeAcme()
    env = {"DUCKDNS_DOMAIN": "smith-home", "DUCKDNS_TOKEN": TOKEN, "ACME_DIRECTORY": f"{BASE}/directory"}
    m.env = lambda k: env.get(k, "")
    m.http_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(fake.handler))
    m.sleep, m.dns_wait_s, m.poll_every, m.harden = _no_sleep, 0, 0, (lambda p: None)
    assert c.get("/api/f/node").status_code == 401
    r = c.get("/api/f/node", headers=DEV)
    assert r.json() == {"https_url": None, "name": None} and r.headers["cache-control"] == "no-store"
    await m.ensure()
    assert c.get("/api/f/node", headers=DEV).json()["https_url"] is None      # not served yet
    m.listening = True
    assert c.get("/api/f/node", headers=DEV).json() == {"https_url": f"https://{NAME}:8443", "name": NAME}
    assert c.get("/api/admin/certs").status_code == 401
    st = admin.get("/api/admin/certs").json()
    assert st["active"] and st["listening"] and TOKEN not in json.dumps(st)
    item = m.quick_item({})
    assert item["ok"] is True and f"https://{NAME}:8443" in item["detail"]


def test_quick_setup_lists_https_for_the_app(tmp_path, monkeypatch):
    from tests.test_quicksetup import env as _env_fixture
    env = _env_fixture.__wrapped__(tmp_path, monkeypatch)
    env.login(env.c)
    by = {i["id"]: i for i in env.c.get("/api/admin/quick/status").json()}
    assert by["https"]["ok"] is None and by["https"]["title"] == "HTTPS for the app"
    assert by["https"]["action"] == {"kind": "settings", "key": "DUCKDNS_DOMAIN", "label": "Add it"}
    assert env.c.post("/api/admin/quick/settings", json={"key": "DUCKDNS_DOMAIN", "value": "smith-home"}).status_code == 200
    assert env.c.post("/api/admin/quick/settings", json={"key": "DUCKDNS_TOKEN", "value": TOKEN}).status_code == 200
    by = {i["id"]: i for i in env.c.get("/api/admin/quick/status").json()}
    assert by["https"]["ok"] is False and by["https"]["action"]["kind"] == "restart"
    assert TOKEN not in env.c.get("/api/admin/quick/status").text


def test_pair_link_carries_the_https_name(tmp_path):
    import os
    os.environ["GUARDIAN_NODE_NAME"] = f"node-{tmp_path.name}"
    from tests.test_api import client as _c
    c, _ = _c.__wrapped__(tmp_path)

    def script(r):
        return r.text.split("<script>")[1].split("</script>")[0]
    assert "server=http%3A%2F%2Ftestserver" in script(c.get("/pair/ABCDE-23456"))
    c.app.state.certs = SimpleNamespace(serving_url=lambda: f"https://{NAME}:8443")
    s = script(c.get("/pair/ABCDE-23456", params={"name": "Ben"}))
    assert f"server=https%3A%2F%2F{NAME}%3A8443" in s and "backup=" not in s and "name=Ben" in s
    s = script(c.get("https://laptop.example.ts.net/pair/ABCDE-23456"))
    assert f"server=https%3A%2F%2F{NAME}%3A8443" in s and "backup=https%3A%2F%2Flaptop.example.ts.net" in s



async def test_order_still_pending_after_the_check_is_waited_out(tmp_path):
    m, fake, _ = manager(tmp_path)
    fake.order_lag = 3                 # Let's Encrypt still says "pending" for a few reads
    fake.not_ready_once = True         # and refuses the first finalize anyway
    st = await m.ensure()
    assert st["active"] and st["error"] is None
    assert fake.counts["finalize"] == 2
