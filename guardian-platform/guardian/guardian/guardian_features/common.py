"""Small helpers shared by the feature modules (no routes of its own)."""
from __future__ import annotations

import inspect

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
    wrapper.__signature__ = inspect.signature(dep)
    wrapper.__name__ = getattr(dep, "__name__", "dep")
    return wrapper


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
