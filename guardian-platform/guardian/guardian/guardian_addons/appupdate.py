"""Phone app releases: the node hosts APK revisions and linked phones update themselves.

    GET    /api/app/latest?abi=arm64-v8a&app=security   device token   newest release of that app for that ABI
                                                (universal as fallback; app = security (default) | money)
    GET    /api/app/catalog                     device token   the household's apps: [{app, name, package, about,
                                                enabled, latest: {version, build} | null}] (names from brand.py,
                                                enabled from GUARDIAN_APPS); each app shows or hides its pointers
                                                to the other from this
    GET    /api/app/download/{release_id}       device or peer token   the APK bytes (streamed)
    GET    /api/admin/app/releases              session        list
    PUT    /api/admin/app/releases              session        body = the APK (application/octet-stream);
           ?version=0.1.0&build=3&abi=arm64-v8a|universal&app=security|money&notes=...&mandatory=0|1
    DELETE /api/admin/app/releases/{release_id} session

Storage: DATA_DIR/app/<id>.apk plus the app_releases table (app, version, build, abi, size, sha256, notes).
Two apps share the node since build 17: Security Center (app "security", every older phone) and Guardian Money
(app "money"). A phone only ever sees releases of its own app; Security Center can also fetch the Money app's latest
release to install it.
A phone compares (version, build) with what it runs, downloads over its own bearer token, checks the
SHA-256, then asks Android to install. Releases ride along in the peer export, so a release published on
one node reaches the other on the next sync (the binary is pulled with the peer token).

There is no push channel (no FCM): the app checks on start and every six hours in the foreground.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Optional

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse

log = logging.getLogger("guardian.appupdate")

from .. import brand

ABIS = ("arm64-v8a", "armeabi-v7a", "x86_64", "universal")
APPS = brand.APP_IDS
DEFAULT_APP = brand.DEFAULT_APP
MAX_APK = 200 * 1024 * 1024
_VERSION = re.compile(r"^\d+(\.\d+){0,3}$")
APK_MAGIC = b"PK\x03\x04"


# ---------------------------------------------------------------- #31 signed update manifest
def manifest_bytes(version: str, build: int, sha256: str, app: str | None = None) -> bytes:
    """The EXACT bytes the server signs and the phone verifies: canonical JSON of {version, build, sha256}
    with keys sorted and no whitespace. Sorted order is build, sha256, version. UTF-8, no trailing newline.
    A release of another app than Security Center also signs its app name ({"app":"money","build":...}), so a
    Security Center release can never be passed off as the Money app's or the other way round. Security Center's own
    manifest keeps the three keys every phone since #31 verifies."""
    body: dict[str, Any] = {"version": str(version), "build": int(build), "sha256": str(sha256)}
    if app and app != DEFAULT_APP:
        body["app"] = str(app)
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


class ManifestSigner:
    """Ed25519 signer for app-update manifests. The private seed comes from env APP_SIGNING_KEY (base64 of the
    32-byte raw seed) or a persisted file under DATA_DIR (0600), generated once. The public key is published at
    /api/app/pubkey so the phone can verify the APK's sha256 against the signed manifest before installing."""

    def __init__(self, data_dir: Path):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        seed = self._seed(Path(data_dir))
        self._priv = Ed25519PrivateKey.from_private_bytes(seed)
        from cryptography.hazmat.primitives import serialization
        self._pub_raw = self._priv.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    @staticmethod
    def _seed(data_dir: Path) -> bytes:
        env = os.environ.get("APP_SIGNING_KEY", "").strip()
        if env:
            raw = base64.b64decode(env + "=" * (-len(env) % 4))
            if len(raw) >= 32:
                return raw[:32]
        path = data_dir / "app_signing.key"
        if path.exists():
            raw = base64.b64decode(path.read_text().strip() + "==")
            if len(raw) >= 32:
                return raw[:32]
        seed = os.urandom(32)
        try:
            data_dir.mkdir(parents=True, exist_ok=True)
            path.write_text(base64.b64encode(seed).decode())
            path.chmod(0o600)
        except OSError:
            log.warning("could not persist app signing key under %s", data_dir)
        return seed

    def public_b64(self) -> str:
        return base64.b64encode(self._pub_raw).decode()

    def sign(self, version: str, build: int, sha256: str, app: str | None = None) -> str:
        return base64.b64encode(self._priv.sign(manifest_bytes(version, build, sha256, app))).decode()

    def manifest(self, version: str, build: int, sha256: str, app: str | None = None) -> dict:
        m = {"version": str(version), "build": int(build), "sha256": str(sha256),
             "signature": self.sign(version, build, sha256, app), "algorithm": "ed25519"}
        if app and app != DEFAULT_APP:
            m["app"] = app
        return m

SCHEMA = """
CREATE TABLE IF NOT EXISTS app_releases (
    id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    build INTEGER NOT NULL,
    abi TEXT NOT NULL,
    size INTEGER NOT NULL,
    sha256 TEXT NOT NULL UNIQUE,
    notes TEXT NOT NULL DEFAULT '',
    mandatory INTEGER NOT NULL DEFAULT 0,
    uploaded_at REAL NOT NULL,
    source TEXT NOT NULL DEFAULT 'upload',
    downloads INTEGER NOT NULL DEFAULT 0,
    app TEXT NOT NULL DEFAULT 'security'
);
"""
_COLS = "id, version, build, abi, size, sha256, notes, mandatory, uploaded_at, source, downloads, app"


class ReleaseConflict(ValueError):
    """The same APK is already published under another app."""


def version_key(version: str, build: int) -> tuple:
    return tuple(int(x) for x in version.split(".")) + (int(build),)


class ReleaseStore:
    def __init__(self, conn: sqlite3.Connection, directory: Path):
        self.conn, self.dir = conn, directory
        self.dir.mkdir(parents=True, exist_ok=True)
        conn.executescript(SCHEMA)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(app_releases)").fetchall()}
        if "app" not in cols:                       # a node from before the Money app: every release is Security Center
            conn.execute("ALTER TABLE app_releases ADD COLUMN app TEXT NOT NULL DEFAULT 'security'")
        conn.commit()

    def path(self, release_id: int) -> Path:
        return self.dir / f"{release_id}.apk"

    def _row(self, r) -> dict:
        cols = ("id", "version", "build", "abi", "size", "sha256", "notes", "mandatory", "uploaded_at", "source", "downloads", "app")
        d = dict(zip(cols, r))
        d["mandatory"] = bool(d["mandatory"])
        d["url"] = f"/api/app/download/{d['id']}"
        return d

    def list(self) -> list[dict]:
        rows = self.conn.execute(f"SELECT {_COLS} FROM app_releases ORDER BY uploaded_at DESC").fetchall()
        return sorted((self._row(r) for r in rows), key=lambda d: version_key(d["version"], d["build"]), reverse=True)

    def get(self, release_id: int) -> dict | None:
        r = self.conn.execute(f"SELECT {_COLS} FROM app_releases WHERE id=?", (release_id,)).fetchone()
        return self._row(r) if r else None

    def by_sha(self, sha256: str) -> dict | None:
        r = self.conn.execute("SELECT id FROM app_releases WHERE sha256=?", (sha256,)).fetchone()
        return self.get(r[0]) if r else None

    def latest(self, abi: str, app: str = DEFAULT_APP) -> dict | None:
        best = None
        for d in self.list():
            if d["abi"] not in (abi, "universal") or d["app"] != app:
                continue
            if best is None or version_key(d["version"], d["build"]) > version_key(best["version"], best["build"]) \
                    or (version_key(d["version"], d["build"]) == version_key(best["version"], best["build"]) and d["abi"] == abi):
                best = d
        return best

    def add(self, data: bytes, version: str, build: int, abi: str, notes: str, mandatory: bool, source: str = "upload",
            app: str = DEFAULT_APP) -> dict:
        if not _VERSION.match(version):
            raise ValueError("version must look like 0.1.0")
        if app not in APPS:
            raise ValueError("app must be one of " + ", ".join(APPS))
        if abi not in ABIS:
            raise ValueError("abi must be one of " + ", ".join(ABIS))
        if len(data) < 1024 or not data.startswith(APK_MAGIC):
            raise ValueError("that is not an APK")
        sha = hashlib.sha256(data).hexdigest()
        existing = self.by_sha(sha)
        if existing:
            if existing["app"] != app:              # the same file filed under another app would be offered to the wrong phones
                raise ReleaseConflict(f"This file is already published as {brand.name(existing['app'])} "
                                      f"{existing['version']} (build {existing['build']}). Remove that release first if it was filed under the wrong app.")
            return existing
        cur = self.conn.execute(
            "INSERT INTO app_releases(version, build, abi, size, sha256, notes, mandatory, uploaded_at, source, app) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (version, int(build), abi, len(data), sha, notes[:2000], int(bool(mandatory)), time.time(), source[:60], app))
        self.conn.commit()
        self.path(cur.lastrowid).write_bytes(data)
        return self.get(cur.lastrowid)

    def delete(self, release_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM app_releases WHERE id=?", (release_id,))
        self.conn.commit()
        p = self.path(release_id)
        if p.exists():
            p.unlink()
        return cur.rowcount == 1

    def count_download(self, release_id: int) -> None:
        self.conn.execute("UPDATE app_releases SET downloads=downloads+1 WHERE id=?", (release_id,))
        self.conn.commit()

    # ---- peer exchange
    def export_meta(self) -> list[dict]:
        return [{k: d[k] for k in ("id", "app", "version", "build", "abi", "size", "sha256", "notes", "mandatory", "url")} for d in self.list()]

    async def pull_from_peer(self, http: httpx.AsyncClient, url: str, token: str, releases: list[dict], source: str) -> int:
        """Fetch releases this node does not have yet (matched by SHA-256) with the peer token."""
        n = 0
        for r in releases[:20]:
            if not isinstance(r, dict) or self.by_sha(str(r.get("sha256", ""))):
                continue
            try:
                resp = await http.get(url + str(r.get("url", "")), headers={"Authorization": f"Bearer {token}"}, timeout=300)
                resp.raise_for_status()
                data = resp.content
                if len(data) > MAX_APK or hashlib.sha256(data).hexdigest() != r.get("sha256"):
                    log.warning("peer release %s: size or hash mismatch, skipped", r.get("version"))
                    continue
                self.add(data, str(r.get("version", "")), int(r.get("build", 0)), str(r.get("abi", "universal")),
                         str(r.get("notes", "")), bool(r.get("mandatory")), source=source, app=str(r.get("app") or DEFAULT_APP))
                n += 1
            except (httpx.HTTPError, ValueError, TypeError) as exc:
                log.warning("peer release pull failed: %s", exc)
        return n


def mount_appupdate(app: FastAPI, *, conn: sqlite3.Connection, data_dir: Path, require_auth: Callable,
                    session_or_peer: Callable) -> ReleaseStore:
    store = ReleaseStore(conn, Path(data_dir) / "app")
    tokens = (getattr(app.state, "addons", None) or {}).get("tokens")
    try:
        signer: ManifestSigner | None = ManifestSigner(Path(data_dir))
    except Exception:  # noqa: BLE001 - signing is additive; a crypto failure must not break updates
        log.exception("app manifest signer unavailable")
        signer = None
    app.state.app_signer = signer

    async def device(authorization: str | None = Header(default=None)):
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        d = tokens.lookup(tok) if tokens else None
        if not d:
            raise HTTPException(401, "This device is not linked to Security Center")
        return d

    async def device_or_peer(request: Request, authorization: str | None = Header(default=None)):
        tok = authorization.split(" ", 1)[1].strip() if authorization and " " in authorization else None
        if tok and tok.startswith("gd_") and tokens and tokens.lookup(tok):
            return "device"
        return await session_or_peer(request, authorization)

    pub = APIRouter(prefix="/api/app", tags=["app"])

    @pub.get("/pubkey")
    def pubkey():
        """The Ed25519 public key the phone pins to verify the signed update manifest. Public on purpose."""
        if signer is None:
            return {"public_key": None, "algorithm": "ed25519", "note": "signing key unavailable on this node"}
        return {"public_key": signer.public_b64(), "algorithm": "ed25519", "encoding": "base64",
                "canonical": 'json {"build","sha256","version"} sorted, separators (",",":"), utf-8; '
                             "signature = base64(ed25519 over those bytes)"}

    @pub.get("/latest")
    def latest(abi: str = Query(default="arm64-v8a", max_length=20), app: str = Query(default=DEFAULT_APP, max_length=20),
               d=Depends(device)):
        if app not in APPS:
            raise HTTPException(400, "app must be one of " + ", ".join(APPS))
        # an app this household does not run (GUARDIAN_APPS) is not offered, whatever was uploaded
        r = store.latest(abi if abi in ABIS else "universal", app) if brand.enabled(app) else None
        manifest = None
        if r and signer is not None:
            manifest = signer.manifest(r["version"], r["build"], r["sha256"], r["app"])
        return {"release": r, "manifest": manifest, "enabled": brand.enabled(app)}

    @pub.get("/catalog")
    def catalog(abi: str = Query(default="arm64-v8a", max_length=20), d=Depends(device)):
        """The household's apps, for the apps themselves: what each is called, whether this household runs it, and
        the newest release a phone could install."""
        names = brand.names()
        out = []
        for a in APPS:
            on = brand.enabled(a)
            r = store.latest(abi if abi in ABIS else "universal", a) if on else None
            out.append({"app": a, "name": names[a], "package": brand.APPS[a]["package"], "about": brand.APPS[a]["about"],
                        "enabled": on, "latest": {"version": r["version"], "build": r["build"]} if r else None})
        return {"apps": out, "enabled": list(brand.enabled_apps()), "tier": brand.tier(), "platform": names["platform"]}

    @pub.get("/download/{release_id}")
    def download(release_id: int, who=Depends(device_or_peer)):
        r = store.get(release_id)
        p = store.path(release_id)
        if not r or not p.exists():
            raise HTTPException(404, "No such release")
        store.count_download(release_id)
        return FileResponse(p, media_type="application/vnd.android.package-archive",
                            filename=f"{brand.file_stem(r['app'])}-{r['version']}-{r['abi']}.apk",
                            headers={"X-Sha256": r["sha256"]})

    app.include_router(pub)

    adm = APIRouter(prefix="/api/admin/app", tags=["admin-panel"], dependencies=[Depends(require_auth)])

    @adm.get("/releases")
    def releases():
        return {"releases": store.list(), "abis": list(ABIS), "apps": list(APPS), "names": brand.names(),
                "enabled": list(brand.enabled_apps())}

    @adm.put("/releases")
    async def upload(request: Request, version: str = Query(max_length=20), build: int = Query(ge=0),
                     abi: str = Query(default="universal"), notes: str = Query(default="", max_length=2000),
                     mandatory: bool = False, app: str = Query(default=DEFAULT_APP, max_length=20)):
        data = bytearray()
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_APK:
                raise HTTPException(413, "APK too large")
        try:
            r = store.add(bytes(data), version, build, abi, notes, mandatory, app=app)
        except ReleaseConflict as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        manifest = signer.manifest(r["version"], r["build"], r["sha256"], r["app"]) if signer is not None else None
        return {"ok": True, "release": r, "manifest": manifest}

    @adm.delete("/releases/{release_id}")
    def delete(release_id: int):
        if not store.delete(release_id):
            raise HTTPException(404, "No such release")
        return {"ok": True}

    app.include_router(adm)
    app.state.appupdate = store
    return store
