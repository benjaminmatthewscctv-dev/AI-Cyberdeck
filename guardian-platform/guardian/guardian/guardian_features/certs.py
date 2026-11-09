"""HTTPS for the app without Tailscale (Part 9, module P1).

Family phones reach Guardian at https://app.<name>.duckdns.org:9443 with a real certificate, so a production app build
(no plain http) works at home and through Guardian's own WireGuard tunnel, and nobody needs Tailscale on their phone.

How it works
    * Certificate: ACME v2 (RFC 8555, Let's Encrypt) with the DNS-01 challenge. Guardian puts the challenge value in
      the DuckDNS name's TXT record (https://www.duckdns.org/update?domains=<sub>&token=<t>&txt=<v>), Let's Encrypt
      reads it, and the TXT record is cleared afterwards. Nothing has to be reachable from the internet: no port
      forward for 9443, no web server on port 80.
    * The client is the small one below (cryptography + httpx). The `acme` package was not used: installing it would
      upgrade the pinned cryptography (46.0.6 -> 50.x) through pyOpenSSL.
    * Off until both DUCKDNS_DOMAIN and DUCKDNS_TOKEN are set (Quick setup, Home network). By turning it on the owner
      accepts the Let's Encrypt Subscriber Agreement (the account is made with termsOfServiceAgreed).
    * Checked once a day (and a minute after start): a certificate with fewer than 30 days left is renewed; a failed
      try waits 6 hours before the next one (Let's Encrypt limits failed validations).
    * main.py serves the same API + web app over TLS on HTTPS_PORT (default 9443) with this certificate, next to the
      plain http :8080 (kept for localhost, the tunnel address and older app builds). A renewed certificate is loaded
      into the running TLS server; nothing restarts.
    * Split-horizon DNS (dns_server.DNSHandler.split_answer): while the certificate is active, Guardian's resolver
      answers the DuckDNS name (and *.name) with the PC's home-network address for home-network clients and with
      10.66.66.1 for phones in the tunnel; everyone else gets the public answer.

Files (DATA_DIR/certs, every file owner-only: chmod 0600 and, on Windows, an ACL for this account, SYSTEM and
Administrators only)
    account.key     the ACME account key (EC P-256, PEM)
    account.json    {"directory", "kid"}: which ACME server the account belongs to and its account URL
    privkey.pem     the certificate's private key (EC P-256, new for every certificate)
    fullchain.pem   the certificate followed by its chain, as Let's Encrypt sent it
    state.json      {"last_try", "last_ok", "error", "next_try"}: what the checklist shows

Settings (environment / server.env)
    DUCKDNS_DOMAIN   the DuckDNS sub-name (tunnel.clean_duckdns_domain)       required
    DUCKDNS_TOKEN    the DuckDNS account token                                required, never logged or returned
    HTTPS_PORT       TLS port for the app, default 9443
    ACME_DIRECTORY   "production" (default), "staging", or a full https:// directory URL

Routes
    GET  /api/f/node             device   -> {https_url: "https://<name>:9443" | null, name}   (the app's migration)
    GET  /api/admin/certs        admin    -> status()
    POST /api/admin/certs/renew  admin    -> {started: true} (tries now, in the background)
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import secrets
import socket
import ssl
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import NameOID
from fastapi import Depends
from fastapi.responses import JSONResponse

log = logging.getLogger("guardian.certs")

DIRECTORIES = {
    "production": "https://acme-v02.api.letsencrypt.org/directory",
    "staging": "https://acme-staging-v02.api.letsencrypt.org/directory",
}
DUCKDNS_UPDATE = "https://www.duckdns.org/update"
DUCKDNS_SUFFIX = ".duckdns.org"
# The app's HTTPS name is a label UNDER the DuckDNS name (app.<sub>.duckdns.org), covered by a wildcard certificate
# (*.<sub>.duckdns.org, validated at _acme-challenge.<sub>.duckdns.org: DuckDNS's one TXT record). Only that name gets
# Guardian's split-horizon answer; the bare DuckDNS name stays public, because it is also the WireGuard endpoint and
# must never resolve to the tunnel's own address or the LAN while a phone re-dials.
APP_LABEL = "app"
DEFAULT_HTTPS_PORT = 9443          # not 8443: `tailscale serve` commonly holds 8443 on the tailnet address (seen live)
RENEW_DAYS = 30
FIRST_CHECK_S = 60
CHECK_EVERY_S = 86400
RETRY_AFTER_FAIL_S = 6 * 3600
DNS_WAIT_S = 120                      # DuckDNS's name servers usually change within seconds; Let's Encrypt asks several
POLL_EVERY_S = 3.0
POLL_TRIES = 60
LISTEN_RETRY_S = 300


class AcmeError(Exception):
    """A plain-words reason; never carries the DuckDNS token or a URL with it."""


# ---------------------------------------------------------------- small helpers
def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode("utf-8")


def new_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(ec.SECP256R1())


def key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())


def load_key(data: bytes) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(data, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("not an EC key")
    return key


def jwk(key: ec.EllipticCurvePrivateKey) -> dict:
    n = key.public_key().public_numbers()
    return {"crv": "P-256", "kty": "EC", "x": b64u(n.x.to_bytes(32, "big")), "y": b64u(n.y.to_bytes(32, "big"))}


def thumbprint(key: ec.EllipticCurvePrivateKey) -> str:
    """RFC 7638 JWK thumbprint (the required members in lexical order, no whitespace)."""
    return b64u(hashlib.sha256(_json_bytes(jwk(key))).digest())


def es256(key: ec.EllipticCurvePrivateKey, data: bytes) -> bytes:
    r, s = decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def dns01_value(key: ec.EllipticCurvePrivateKey, token: str) -> str:
    """The TXT value for a dns-01 challenge: base64url(SHA-256(token "." thumbprint))."""
    return b64u(hashlib.sha256(f"{token}.{thumbprint(key)}".encode("ascii")).digest())


def make_csr(key: ec.EllipticCurvePrivateKey, names: list[str]) -> bytes:
    csr = (x509.CertificateSigningRequestBuilder()
           .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, names[0])]))
           .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in names]), critical=False)
           .sign(key, hashes.SHA256()))
    return csr.public_bytes(serialization.Encoding.DER)


def cert_names(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        return [n.lower() for n in san.get_values_for_type(x509.DNSName)]
    except x509.ExtensionNotFound:
        return []


def restrict(path: Path) -> None:
    """Owner-only: chmod 0600 everywhere; on Windows also replace the inherited ACL with this account, SYSTEM and
    Administrators (chmod alone only toggles the read-only flag there). Best effort: never fails a save."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if os.name != "nt":
        return
    try:
        sid = _my_sid()
        grants = [f"*{sid}:F"] if sid else []
        grants += ["*S-1-5-18:F", "*S-1-5-32-544:F"]          # SYSTEM, Administrators
        args = ["icacls", str(path), "/inheritance:r"]
        for g in grants:
            args += ["/grant:r", g]
        subprocess.run(args, capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        log.debug("Could not tighten the permissions of %s", path.name, exc_info=True)


_sid_cache: list[str | None] = []


def _my_sid() -> str | None:
    if not _sid_cache:
        sid = None
        try:
            out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, timeout=10,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
            last = out.strip().split(",")[-1].strip().strip('"')
            sid = last if last.startswith("S-1-") else None
        except (OSError, subprocess.SubprocessError):
            sid = None
        _sid_cache.append(sid)
    return _sid_cache[0]


def clean_domain(value: str) -> str | None:
    try:
        from .tunnel import clean_duckdns_domain
        return clean_duckdns_domain(value)
    except ValueError:
        return None


# ---------------------------------------------------------------- ACME v2 client
class AcmeClient:
    """Just enough RFC 8555 for one DNS-01 certificate: account, order, authorizations, finalize, download."""

    def __init__(self, http: httpx.AsyncClient, directory_url: str, account_key: ec.EllipticCurvePrivateKey,
                 kid: str | None = None, sleep: Callable[[float], Any] = asyncio.sleep,
                 poll_every: float = POLL_EVERY_S, poll_tries: int = POLL_TRIES):
        self.http, self.directory_url, self.key, self.kid = http, directory_url, account_key, kid
        self.sleep, self.poll_every, self.poll_tries = sleep, poll_every, poll_tries
        self._dir: dict | None = None
        self._nonce: str | None = None

    async def directory(self) -> dict:
        if self._dir is None:
            r = await self.http.get(self.directory_url, timeout=20)
            if r.status_code != 200:
                raise AcmeError(f"The certificate service did not answer (HTTP {r.status_code}).")
            self._dir = r.json()
            for k in ("newNonce", "newAccount", "newOrder"):
                if k not in self._dir:
                    raise AcmeError("The certificate service sent an unexpected directory.")
        return self._dir

    async def _new_nonce(self) -> str:
        d = await self.directory()
        r = await self.http.head(d["newNonce"], timeout=20)
        nonce = r.headers.get("Replay-Nonce")
        if not nonce:
            raise AcmeError("The certificate service did not hand out a nonce.")
        return nonce

    def _jws(self, url: str, payload: Any, nonce: str, use_jwk: bool) -> dict:
        protected: dict[str, Any] = {"alg": "ES256", "nonce": nonce, "url": url}
        if use_jwk or not self.kid:
            protected["jwk"] = jwk(self.key)
        else:
            protected["kid"] = self.kid
        p64 = b64u(json.dumps(protected).encode())
        body64 = "" if payload is None else b64u(json.dumps(payload).encode())
        sig = es256(self.key, f"{p64}.{body64}".encode("ascii"))
        return {"protected": p64, "payload": body64, "signature": b64u(sig)}

    async def post(self, url: str, payload: Any, *, use_jwk: bool = False, accept: str | None = None) -> httpx.Response:
        """A signed POST (payload None = POST-as-GET). Retries once on badNonce, as the RFC asks clients to."""
        for attempt in (1, 2):
            nonce = self._nonce or await self._new_nonce()
            self._nonce = None
            headers = {"Content-Type": "application/jose+json"}
            if accept:
                headers["Accept"] = accept
            r = await self.http.post(url, content=json.dumps(self._jws(url, payload, nonce, use_jwk)), headers=headers,
                                     timeout=30)
            self._nonce = r.headers.get("Replay-Nonce") or None
            if r.status_code < 400:
                return r
            problem = _problem(r)
            if problem.get("type", "").endswith(":badNonce") and attempt == 1:
                continue
            raise AcmeError(_problem_words(r.status_code, problem))
        raise AcmeError("The certificate service kept refusing the request.")    # pragma: no cover

    async def account(self) -> str:
        """Find or make the account; returns its URL (kid)."""
        d = await self.directory()
        r = await self.post(d["newAccount"], {"termsOfServiceAgreed": True}, use_jwk=True)
        kid = r.headers.get("Location")
        if not kid:
            raise AcmeError("The certificate service did not return an account.")
        self.kid = kid
        return kid

    async def new_order(self, names: list[str]) -> tuple[str, dict]:
        d = await self.directory()
        r = await self.post(d["newOrder"], {"identifiers": [{"type": "dns", "value": n} for n in names]})
        url = r.headers.get("Location")
        if not url:
            raise AcmeError("The certificate service did not return an order.")
        return url, r.json()

    async def get(self, url: str) -> dict:
        return (await self.post(url, None)).json()

    async def poll(self, url: str, done: set[str], what: str) -> dict:
        for _ in range(self.poll_tries):
            obj = await self.get(url)
            status = obj.get("status")
            if status in done:
                return obj
            if status == "invalid":
                raise AcmeError(f"Let's Encrypt could not confirm the {what}: {_detail_of(obj)}")
            await self.sleep(self.poll_every)
        raise AcmeError(f"Let's Encrypt took too long to confirm the {what}.")

    async def finalize(self, order_url: str, order: dict, csr_der: bytes) -> dict:
        # Always read the order fresh: the copy from newOrder is stale, and Let's Encrypt can still report "pending"
        # for a moment after the last authorization turned valid (seen live: 403 orderNotReady). Finalizing then is
        # refused, so wait for "ready" and retry a refused finalize a few times.
        order = await self.poll(order_url, {"ready", "valid"}, "order")
        if order.get("status") == "ready":
            for attempt in range(6):
                try:
                    await self.post(order["finalize"], {"csr": b64u(csr_der)})
                    break
                except AcmeError as exc:
                    if "orderNotReady" not in str(exc) or attempt == 5:
                        raise
                    await self.sleep(self.poll_every)
                    order = await self.poll(order_url, {"ready", "valid"}, "order")
                    if order.get("status") == "valid":
                        break
        return await self.poll(order_url, {"valid"}, "certificate")

    async def download(self, cert_url: str) -> bytes:
        r = await self.post(cert_url, None, accept="application/pem-certificate-chain")
        return r.content


def _problem(r: httpx.Response) -> dict:
    try:
        p = r.json()
        return p if isinstance(p, dict) else {}
    except ValueError:
        return {}


def _detail_of(obj: dict) -> str:
    err = obj.get("error") or {}
    for ch in obj.get("challenges") or []:
        if ch.get("error"):
            err = ch["error"]
    return str(err.get("detail") or "no reason given")[:200]


def _problem_words(status: int, problem: dict) -> str:
    kind = str(problem.get("type", "")).rsplit(":", 1)[-1]
    detail = str(problem.get("detail") or "")[:200]
    if kind == "rateLimited":
        return f"Let's Encrypt asked Guardian to wait before trying again (rate limit). {detail}".strip()
    return f"The certificate service refused the request (HTTP {status}{', ' + kind if kind else ''}). {detail}".strip()


# ---------------------------------------------------------------- DuckDNS TXT
async def duckdns_txt(http: httpx.AsyncClient, sub: str, token: str, value: str | None) -> None:
    """Set (value) or clear (None) the DuckDNS TXT record. Raises AcmeError without the token in it."""
    params = {"domains": sub, "token": token, "txt": value or "cleared"}
    if value is None:
        params["clear"] = "true"
    try:
        r = await http.get(DUCKDNS_UPDATE, params=params, timeout=20)
    except httpx.HTTPError as exc:
        raise AcmeError(f"DuckDNS could not be reached ({type(exc).__name__}).") from None
    if r.text.strip() != "OK":
        raise AcmeError("DuckDNS refused the update: check the DuckDNS name and token.")


# ---------------------------------------------------------------- the certificate keeper
class CertManager:
    def __init__(self, directory: Path, settings: Any = None, env: Callable[[str], str] | None = None,
                 http_factory: Callable[[], httpx.AsyncClient] | None = None):
        self.dir, self.settings = Path(directory), settings
        self.env: Callable[[str], str] = env or (lambda k: os.environ.get(k, ""))
        self.http_factory = http_factory or (lambda: httpx.AsyncClient(headers={"User-Agent": "Guardian/0.1"}))
        self.now: Callable[[], float] = time.time
        self.sleep: Callable[[float], Any] = asyncio.sleep
        self.harden: Callable[[Path], None] = restrict
        self.dns_wait_s: float = DNS_WAIT_S
        self.poll_every: float = POLL_EVERY_S
        self.listeners: list[Callable[[], None]] = []      # called after a new certificate is saved
        self.listening = False                              # the TLS server is up (set by HttpsServer)
        self.listen_error: str | None = None
        self.busy = False
        self._lock: asyncio.Lock | None = None
        self._task: asyncio.Task | None = None
        self._info_cache: tuple[float, dict | None] | None = None

    # ---- settings
    def subdomain(self) -> str | None:
        raw = (self.env("DUCKDNS_DOMAIN") or "").strip().strip('"')
        return clean_domain(raw) if raw else None

    def _token(self) -> str:
        return (self.env("DUCKDNS_TOKEN") or "").strip().strip('"')

    def configured(self) -> bool:
        return bool(self.subdomain() and self._token())

    def name(self) -> str | None:
        """The app's HTTPS host name: app.<sub>.duckdns.org."""
        sub = self.subdomain()
        return f"{APP_LABEL}.{sub}{DUCKDNS_SUFFIX}" if sub and self._token() else None

    def cert_name(self) -> str | None:
        """What the certificate is issued for: *.<sub>.duckdns.org (covers name())."""
        sub = self.subdomain()
        return f"*.{sub}{DUCKDNS_SUFFIX}" if sub and self._token() else None

    def https_port(self) -> int:
        try:
            port = int((self.env("HTTPS_PORT") or "").strip() or DEFAULT_HTTPS_PORT)
        except ValueError:
            return DEFAULT_HTTPS_PORT
        return port if 0 < port < 65536 else DEFAULT_HTTPS_PORT

    def directory_url(self) -> str:
        raw = (self.env("ACME_DIRECTORY") or "").strip().strip('"')
        if not raw:
            return DIRECTORIES["production"]
        if raw.lower() in DIRECTORIES:
            return DIRECTORIES[raw.lower()]
        return raw if raw.startswith("https://") else DIRECTORIES["production"]

    # ---- files
    @property
    def cert_path(self) -> Path:
        return self.dir / "fullchain.pem"

    @property
    def key_path(self) -> Path:
        return self.dir / "privkey.pem"

    def _write(self, name: str, data: bytes) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        tmp = path.with_name(f".{name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
        try:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            self.harden(tmp)
            for attempt in range(5):           # a virus scanner can hold the file for a moment on Windows
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 4:
                        raise
                    time.sleep(0.1)
        finally:
            if tmp.exists():
                with contextlib.suppress(OSError):
                    tmp.unlink()
        self.harden(path)
        return path

    def _state(self) -> dict:
        try:
            return json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_state(self, **changes: Any) -> dict:
        st = {**self._state(), **changes}
        try:
            self._write("state.json", json.dumps(st).encode())
        except OSError:
            log.warning("Could not save the certificate state file")
        return st

    def account_key(self) -> ec.EllipticCurvePrivateKey:
        p = self.dir / "account.key"
        if p.exists():
            try:
                return load_key(p.read_bytes())
            except (OSError, ValueError):       # unreadable (another account wrote it) or damaged: start over
                log.warning("The ACME account key could not be read; making a new account")
        key = new_key()
        self._write("account.key", key_pem(key))
        with contextlib.suppress(OSError):
            (self.dir / "account.json").unlink()
        return key

    def _account(self) -> dict:
        try:
            return json.loads((self.dir / "account.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # ---- the certificate on disk
    def cert_info(self) -> dict | None:
        """{names, not_after, issuer} of the saved certificate when it and its key belong together, else None."""
        try:
            stamp = max(self.cert_path.stat().st_mtime, self.key_path.stat().st_mtime)
        except OSError:
            return None
        if self._info_cache and self._info_cache[0] == stamp:
            return self._info_cache[1]
        info = None
        try:
            chain = x509.load_pem_x509_certificates(self.cert_path.read_bytes())
            key = load_key(self.key_path.read_bytes())
            leaf = chain[0]
            if leaf.public_key().public_numbers() == key.public_key().public_numbers():
                info = {"names": cert_names(leaf), "not_after": leaf.not_valid_after_utc.timestamp(),
                        "not_before": leaf.not_valid_before_utc.timestamp(),
                        "issuer": leaf.issuer.rfc4514_string()[:120]}
        except (OSError, ValueError, IndexError):
            info = None
        self._info_cache = (stamp, info)
        return info

    def days_left(self) -> float | None:
        info = self.cert_info()
        return None if info is None else (info["not_after"] - self.now()) / 86400

    def active(self) -> bool:
        """A certificate for the configured name that has not expired."""
        name, info = self.cert_name(), self.cert_info()
        return bool(name and info and name in info["names"] and info["not_after"] > self.now()
                    and info["not_before"] <= self.now() + 300)

    def needs_renewal(self) -> bool:
        if not self.active():
            return True
        left = self.days_left()
        return left is None or left < RENEW_DAYS

    def public_url(self) -> str | None:
        """The app's https address while the certificate is active."""
        name = self.name()
        if not name or not self.active():
            return None
        port = self.https_port()
        return f"https://{name}" if port == 443 else f"https://{name}:{port}"

    def serving_url(self) -> str | None:
        """public_url, but only while the TLS server is actually up (what phones are told to use)."""
        return self.public_url() if self.listening else None

    def split_name(self) -> str | None:
        """The name Guardian's resolver answers locally (dns_server.DNSHandler.split_answer), while HTTPS is on."""
        return self.name() if self.active() else None

    # ---- getting a certificate
    async def ensure(self, force: bool = False) -> dict:
        """Get or renew the certificate when it is needed (or force). Returns status()."""
        if not self.configured():
            return self.status()
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if not force and not self.needs_renewal():
                return self.status()
            self.busy = True
            self._save_state(last_try=self.now())
            try:
                await self.issue()
            except AcmeError as exc:
                log.warning("HTTPS certificate: %s", exc)
                self._save_state(error=str(exc), next_try=self.now() + RETRY_AFTER_FAIL_S)
            except Exception as exc:  # noqa: BLE001 - a failed try only waits for the next one
                log.warning("HTTPS certificate: the request failed (%s)", type(exc).__name__)
                self._save_state(error=f"The certificate request failed ({type(exc).__name__}).",
                                 next_try=self.now() + RETRY_AFTER_FAIL_S)
            else:
                self._save_state(last_ok=self.now(), error=None, next_try=self.now() + CHECK_EVERY_S)
                for fn in list(self.listeners):
                    try:
                        fn()
                    except Exception:  # noqa: BLE001 - one listener must never stop the others
                        log.exception("HTTPS certificate listener failed")
            finally:
                self.busy = False
        return self.status()

    async def issue(self) -> None:
        name, sub, token = self.cert_name(), self.subdomain(), self._token()
        if not name or not sub or not token:
            raise AcmeError("Add the DuckDNS name and token first.")
        directory = self.directory_url()
        acct_key = self.account_key()
        acct = self._account()
        kid = acct.get("kid") if acct.get("directory") == directory else None
        async with self.http_factory() as http:
            client = AcmeClient(http, directory, acct_key, kid=kid, sleep=self.sleep, poll_every=self.poll_every)
            if not kid:
                kid = await client.account()
                self._write("account.json", json.dumps({"directory": directory, "kid": kid}).encode())
            order_url, order = await client.new_order([name])
            txt_set = False
            try:
                for authz_url in order.get("authorizations") or []:
                    authz = await client.get(authz_url)
                    if authz.get("status") == "valid":
                        continue                          # still valid from an earlier order
                    ch = next((c for c in authz.get("challenges") or [] if c.get("type") == "dns-01"), None)
                    if ch is None:
                        raise AcmeError("Let's Encrypt did not offer the DNS check for this name.")
                    await duckdns_txt(http, sub, token, dns01_value(acct_key, ch["token"]))
                    txt_set = True
                    await self.sleep(self.dns_wait_s)
                    await client.post(ch["url"], {})
                    await client.poll(authz_url, {"valid"}, "DNS check")
            finally:
                if txt_set:
                    try:
                        await duckdns_txt(http, sub, token, None)
                    except AcmeError as exc:
                        log.info("HTTPS certificate: clearing the DuckDNS TXT record failed: %s", exc)
            cert_key = new_key()
            done = await client.finalize(order_url, order, make_csr(cert_key, [name]))
            if not done.get("certificate"):
                raise AcmeError("Let's Encrypt did not return the certificate.")
            pem = await client.download(done["certificate"])
        try:
            chain = x509.load_pem_x509_certificates(pem)
        except ValueError:
            raise AcmeError("The certificate Let's Encrypt sent could not be read.") from None
        if chain[0].public_key().public_numbers() != cert_key.public_key().public_numbers() or name not in cert_names(chain[0]):
            raise AcmeError("The certificate Let's Encrypt sent does not match this request.")
        self._write("privkey.pem", key_pem(cert_key))           # key first: a cert without its key is ignored
        self._write("fullchain.pem", pem)
        self._info_cache = None
        log.info("HTTPS certificate for %s saved (good until %s)", name,
                 chain[0].not_valid_after_utc.strftime("%Y-%m-%d"))

    # ---- the daily check
    def next_delay(self) -> float:
        st = self._state()
        nxt = st.get("next_try")
        if st.get("error") and nxt:
            return max(60.0, float(nxt) - self.now())
        return CHECK_EVERY_S

    def start(self) -> None:
        async def loop():
            await self.sleep(FIRST_CHECK_S)
            while True:
                if self.configured():
                    st = self._state()
                    if not (st.get("error") and st.get("next_try") and self.now() < float(st["next_try"])):
                        await self.ensure()
                await self.sleep(min(self.next_delay(), CHECK_EVERY_S))
        try:
            self._task = asyncio.get_running_loop().create_task(loop())
        except RuntimeError:
            self._task = None

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    # ---- status for the admin + Quick setup
    def status(self) -> dict:
        info, st = self.cert_info(), self._state()
        left = self.days_left()
        return {"configured": self.configured(), "name": self.name(), "port": self.https_port(),
                "active": self.active(), "url": self.public_url(), "listening": self.listening,
                "listen_error": self.listen_error, "busy": self.busy,
                "not_after": info["not_after"] if info else None,
                "days_left": None if left is None else round(left, 1),
                "issuer": info["issuer"] if info else None,
                "last_try": st.get("last_try"), "last_ok": st.get("last_ok"), "error": st.get("error"),
                "next_try": st.get("next_try"),
                "directory": "staging" if self.directory_url() == DIRECTORIES["staging"] else
                             ("production" if self.directory_url() == DIRECTORIES["production"] else "custom")}

    def quick_item(self, saved: dict | None = None) -> dict:
        """Quick setup checklist item "HTTPS for the app". saved = the allow-listed values in server.env."""
        base = {"id": "https", "title": "HTTPS for the app"}
        saved = saved or {}
        need = [k for k in ("DUCKDNS_DOMAIN", "DUCKDNS_TOKEN") if not (saved.get(k) or self.env(k))]
        if need:
            return {**base, "ok": None,
                    "detail": ("Off (optional). Add your DuckDNS name and token, and Guardian gets a free certificate "
                               "from Let's Encrypt (accepting its Subscriber Agreement), so family phones reach home "
                               "over https without Tailscale."),
                    "action": {"kind": "settings", "key": need[0], "label": "Add it"}}
        if not self.configured():
            return {**base, "ok": False, "detail": "The DuckDNS name and token are saved. Restart Guardian to turn HTTPS on.",
                    "action": {"kind": "restart", "label": "Restart Guardian"}}
        st = self.status()
        if not st["active"]:
            if st["error"]:
                when = st.get("next_try")
                again = f" Guardian tries again in about {max(1, round((when - self.now()) / 3600))} hours." if when else ""
                return {**base, "ok": False, "detail": f"No certificate yet. {st['error']}{again}"}
            return {**base, "ok": False, "detail": "Getting the certificate from Let's Encrypt. This takes a few minutes."}
        url = st["url"]
        good = dt.datetime.fromtimestamp(st["not_after"]).strftime("%B %d, %Y").replace(" 0", " ")
        if not self.listening:
            why = f" {self.listen_error}" if self.listen_error else " Restart Guardian to start it."
            return {**base, "ok": False, "detail": f"The certificate is ready, but the https server is not running.{why}",
                    "action": {"kind": "restart", "label": "Restart Guardian"}}
        detail = (f"On. Phones reach {url} at home and through the home tunnel. The certificate renews by itself "
                  f"(good until {good}).")
        if st["error"]:
            detail += f" The last renewal try failed: {st['error']}"
        return {**base, "ok": True if not st["error"] or (st["days_left"] or 0) > 14 else False, "detail": detail}


# ---------------------------------------------------------------- the TLS server next to :8080
def _server_class():
    """A uvicorn.Server that leaves signals alone: the http :8080 server already owns Ctrl+C / SIGTERM."""
    import uvicorn

    class TLSServer(uvicorn.Server):
        @contextlib.contextmanager
        def capture_signals(self):     # noqa: D401 - the http :8080 server handles signals for the process
            yield
    return TLSServer


class HttpsServer:
    """The same FastAPI app over TLS on HTTPS_PORT, started once a certificate exists and reloaded on renewal."""

    def __init__(self, app: Any, certs: CertManager, host: str = "0.0.0.0", **uvicorn_options: Any):
        self.app, self.certs, self.host, self.options = app, certs, host, uvicorn_options
        self.ctx: ssl.SSLContext | None = None
        self.server: Any = None
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._stopping = False
        certs.listeners.append(self.on_new_cert)

    def on_new_cert(self) -> None:
        if self.ctx is not None:
            try:
                self.ctx.load_cert_chain(str(self.certs.cert_path), str(self.certs.key_path))
                log.info("HTTPS: loaded the renewed certificate")
            except (OSError, ssl.SSLError):
                log.exception("HTTPS: the renewed certificate could not be loaded; keeping the old one")
        if self._wake is not None:
            self._wake.set()

    def _bind(self, port: int) -> socket.socket:
        family = socket.AF_INET6 if ":" in self.host else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        try:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, port))
            sock.listen(2048)
            sock.setblocking(False)
        except OSError:
            sock.close()
            raise
        return sock

    async def run(self) -> None:
        import uvicorn
        self._wake = asyncio.Event()
        while not self._stopping:
            if not self.certs.active():
                self._wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._wake.wait(), 3600)
                continue
            port = self.certs.https_port()
            try:
                sock = self._bind(port)
            except OSError as exc:
                self.certs.listening = False
                self.certs.listen_error = f"Port {port} is in use or not allowed ({exc.__class__.__name__})."
                log.warning("HTTPS: cannot listen on %s:%d: %s", self.host, port, exc)
                await asyncio.sleep(LISTEN_RETRY_S)
                continue

            def factory(config, default):
                self.ctx = default()
                return self.ctx
            config = uvicorn.Config(self.app, host=self.host, port=port, lifespan="off", log_level="warning",
                                    ssl_certfile=str(self.certs.cert_path), ssl_keyfile=str(self.certs.key_path),
                                    ssl_context_factory=factory, **self.options)
            self.server = _server_class()(config)
            self.certs.listening, self.certs.listen_error = True, None
            log.info("Security Center on https://%s:%d (%s)", self.host, port, self.certs.name())
            try:
                await self.server.serve(sockets=[sock])
            except (Exception, SystemExit) as exc:  # noqa: BLE001 - the https side must never take the http one down
                log.warning("HTTPS server stopped: %s", type(exc).__name__)
                self.certs.listen_error = f"The https server stopped ({type(exc).__name__})."
                if not self._stopping:
                    await asyncio.sleep(LISTEN_RETRY_S)
            finally:
                self.certs.listening = False
                with contextlib.suppress(OSError):
                    sock.close()

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self.run())

    async def stop(self) -> None:
        self._stopping = True
        if self.server is not None:
            self.server.should_exit = True
        if self._wake is not None:
            self._wake.set()
        if self._task is not None:
            try:
                await asyncio.wait_for(self._task, 10)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):  # noqa: BLE001
                self._task.cancel()


# ---------------------------------------------------------------- mount
_state: dict[str, Any] = {}


def _directory(deps: dict) -> Path:
    if deps.get("certs_dir"):
        return Path(deps["certs_dir"])
    s = deps.get("settings")
    data_dir = getattr(s, "data_dir", None) or os.environ.get("DATA_DIR") or "data"
    return Path(str(data_dir)) / "certs"


def mount(r, deps: dict) -> CertManager:
    device_auth, require_auth = deps["device_auth"], deps["require_auth"]
    m = CertManager(_directory(deps), settings=deps.get("settings"))

    @r.get("/api/f/node")
    async def node_address(device: str = Depends(device_auth)):
        return JSONResponse({"https_url": m.serving_url(), "name": m.name() if m.serving_url() else None},
                            headers={"Cache-Control": "no-store"})

    @r.get("/api/admin/certs")
    async def certs_status(_: Any = Depends(require_auth)):
        return m.status()

    @r.post("/api/admin/certs/renew")
    async def certs_renew(_: Any = Depends(require_auth)):
        if not m.configured():
            return JSONResponse({"started": False, "message": "Add the DuckDNS name and token first."}, status_code=400)
        if m.busy:
            return {"started": False, "message": "Guardian is already getting the certificate."}
        asyncio.get_running_loop().create_task(m.ensure(force=True))
        return {"started": True}

    _state["certs"] = m
    app = deps.get("app")
    if app is not None:
        with contextlib.suppress(Exception):
            app.state.certs = m
    return m                                       # start/stop: the daily renewal check (Features.workers)
