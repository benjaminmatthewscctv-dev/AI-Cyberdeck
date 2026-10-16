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
