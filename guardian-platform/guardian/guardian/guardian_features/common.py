"""Small helpers shared by the feature modules (no routes of its own)."""
from __future__ import annotations

import inspect
import typing

from fastapi import Depends, HTTPException

_DENIED = object()


async def call(fn, *a, **k):
    r = fn(*a, **k)
    return await r if inspect.isawaitable(r) else r


def soft(dep):
    """Wrap a FastAPI dependency so a 401/403 becomes the _DENIED sentinel instead of ending the request.
    The wrapper keeps the original signature, so FastAPI still resolves its Header / Request parameters."""
    async def wrapper(*a, **k):
        try:
            return await call(dep, *a, **k)
        except HTTPException as exc:
            if exc.status_code in (401, 403):
                return _DENIED
            raise
    wrapper.__signature__ = _resolved_signature(dep)
    wrapper.__name__ = getattr(dep, "__name__", "dep")
    return wrapper


def _resolved_signature(dep) -> inspect.Signature:
    """The dependency's signature with string annotations (`from __future__ import annotations` in the
    integrator's module) turned back into real types. FastAPI evaluates a copied signature in THIS module's
    namespace, where e.g. `Request` is not defined, and would otherwise read `request: "Request"` as a
    query parameter and answer 422."""
    sig = inspect.signature(dep)
    try:
        hints = typing.get_type_hints(dep)
    except Exception:  # noqa: BLE001 - unresolvable hints: keep the signature as it is
        return sig
    params = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in sig.parameters.values()]
    return sig.replace(parameters=params)


def device_or_admin(device_auth, require_auth):
    """A dependency that accepts either a linked device (bearer token -> device id) or an admin session
    (cookie). Resolves to the device id, or None for an admin."""
    sd, sa = soft(device_auth), soft(require_auth)

    async def dep(device=Depends(sd), admin=Depends(sa)):
        if device is not _DENIED:
            return str(device)
        if admin is not _DENIED:
            return None
        raise HTTPException(401, "Sign in to Security Center, or open this from a linked phone")
    return dep


def household_for(deps: dict, device: str | None) -> str:
    fn = deps.get("household_of")
    if device is None or fn is None:
        return "home"
    try:
        return str(fn(device) or "home")
    except Exception:  # noqa: BLE001
        return "home"


# ---------------- partner-signed webhooks (bank hook, card authorizations) ----------------
SIGNED_WINDOW_S = 5 * 60
SIGNED_NONCE_KEEP_S = 10 * 60
SIGNED_MIN_NONCE = 16


def parse_partner_keys(raw: str | None) -> dict[str, str]:
    """'id:secret,id:secret' -> {id: secret}. Blank or malformed parts are skipped."""
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part or ":" not in part:
            continue
        kid, secret = part.split(":", 1)
        if kid.strip() and secret.strip():
            out[kid.strip()] = secret.strip()
    return out


def hmac_sign(secret: str, timestamp, nonce: str, body: bytes) -> str:
    """hex( HMAC-SHA256( secret, timestamp + "\n" + nonce + "\n" + raw body ) ) — what a partner sends."""
    import hashlib
    import hmac
    msg = f"{timestamp}\n{nonce}\n".encode() + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_signed(store, keys: dict[str, str], headers, body: bytes, *, nonce_table: str, unconfigured: str,
                  now: int | None = None) -> str:
    """Check key id, the 5-minute timestamp window, nonce length + freshness (10 minutes) and the signature.
    Headers: X-Guardian-Key-Id, X-Guardian-Timestamp, X-Guardian-Nonce, X-Guardian-Signature.
    `nonce_table` is a module constant (key_id, nonce, ts) — never caller input. Returns the key id or raises 401/503."""
    import hmac
    import time
    if not keys:
        raise HTTPException(503, unconfigured)
    now = now or int(time.time())
    kid = (headers.get("x-guardian-key-id") or "").strip()
    ts_raw = (headers.get("x-guardian-timestamp") or "").strip()
    nonce = (headers.get("x-guardian-nonce") or "").strip()
    sig = (headers.get("x-guardian-signature") or "").strip().lower()
    if not kid or kid not in keys:
        raise HTTPException(401, "Unknown partner key")
    try:
        ts = int(float(ts_raw))
    except ValueError:
        raise HTTPException(401, "Missing or bad X-Guardian-Timestamp") from None
    if abs(now - ts) > SIGNED_WINDOW_S:
        raise HTTPException(401, "Request is too old or too far ahead (5-minute window)")
    if len(nonce) < SIGNED_MIN_NONCE or len(nonce) > 128:
        raise HTTPException(401, "X-Guardian-Nonce must be 16 to 128 characters")
    expected = hmac_sign(keys[kid], ts, nonce, body)
    if not sig or not hmac.compare_digest(expected, sig):
        raise HTTPException(401, "Signature does not match")
    store.x(f"DELETE FROM {nonce_table} WHERE ts<?", (now - SIGNED_NONCE_KEEP_S,))
    if store.q(f"SELECT 1 FROM {nonce_table} WHERE key_id=? AND nonce=?", (kid, nonce)):
        raise HTTPException(401, "This request was already seen (replay)")
    store.x(f"INSERT INTO {nonce_table}(key_id,nonce,ts) VALUES(?,?,?)", (kid, nonce, now))
    return kid


# ---------------- tiers: the money routes answer only in a household that runs the money app ----------------
# GUARDIAN_APPS (brand.tier) picks the apps a household runs. Phones are only offered the apps that are on; these
# routes are also refused, so a household on the security tier cannot use purchases, budget, cards or assistants
# through an old app, the extension or the API. What stays open on every tier: money *watch* (scam signs in bank
# and payment notifications), the bank's "is this transfer safe?" hook, payment pause and the safe word: those are
# protections, not the money app. The refusal carries X-App-Off so a client can tell it from any other 403.
MONEY_PATHS = ("/api/f/purchases", "/api/f/budget", "/api/f/cards", "/api/f/agents", "/mcp")


def is_money_path(path: str) -> bool:
    return any(path == p or path.startswith(p + "/") for p in MONEY_PATHS)


async def require_money_app():
    from .. import brand
    if not brand.enabled("money"):
        raise HTTPException(403, f"{brand.name('money')} is not switched on for this household.",
                            headers={"X-App-Off": "money"})


def gate_money_routes(router) -> int:
    """Put require_money_app in front of every money route on this router. Call it before the router is included in
    the app (tests/test_part11_tiers.py calls every money route in the OpenAPI schema and expects the refusal).
    Returns how many routes were gated."""
    from fastapi.routing import APIRoute
    n = 0
    for route in router.routes:
        if isinstance(route, APIRoute) and is_money_path(route.path):
            route.dependencies.insert(0, Depends(require_money_app))
            n += 1
    return n
