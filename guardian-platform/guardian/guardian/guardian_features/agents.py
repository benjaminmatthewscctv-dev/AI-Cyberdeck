"""Agents (Guardian 2): AI assistants that buy things on a member's behalf, with their own identity and limits.

An agent is created by a family phone (or the dashboard) and gets a `gag_…` bearer token, shown once and kept only as
a sha256 hash. Every purchase the agent asks for goes through `purchases.evaluate` like any other channel; this module
supplies the agent's *floor* — the lowest level its purchase may get — through `deps["agent_limits"]` and
`deps["agent_level"]`, which purchases.py reads at call time:

    deps["agent_limits"](agent_id) -> {id, name, member, household, active, limits, spent_today, remaining_today} | None
    deps["agent_level"](agent_id, amount=, category=, merchant=, merchant_new=) -> {level, reasons}

Agent floors (README "Agents and MCP"):
  * any agent purchase                          -> at least L1 notify (never silent)
  * a merchant the member has not used before   -> L2 confirm  (when require_confirm_new_merchant, the default)
  * over per_purchase_max                       -> L3 family
  * gift_cards / crypto / money_transfer        -> L4 block, or L3 family when the category is explicitly allowed
  * outside allowed_categories / allowed_merchants (when those lists are set) -> L4 block
  * over daily_max (rolling 24 hours)           -> L4 block
  * a revoked or unknown agent                  -> L4 block

Auth helpers for other modules (purchases.py's POST /api/f/purchases/request accepts device OR agent):
    agents.agent_auth(deps)       -> dependency yielding {"kind": "agent", "id", "name", "member", "household"} (401 otherwise)
    agents.device_or_agent(deps)  -> dependency yielding that agent dict, or {"kind": "human", "id": device, "name", "member": device}

The MCP server (`POST /mcp`, Streamable HTTP, JSON-RPC 2.0) lives in mcp_server.py and is mounted from here.

Routes:
    POST   /api/f/agents               device (caregivers barred) {name, member?, limits?} -> {id, token (once), limits, mcp}
    GET    /api/f/agents               device or admin
    POST   /api/f/agents/{id}/limits   device or admin (caregivers barred) {limits: {...}} or the limit fields flat
    DELETE /api/f/agents/{id}          device or admin (caregivers barred) — revoke; the token stops working at once
"""
from __future__ import annotations

import hashlib
import importlib
import json
import logging
import secrets
import time

from fastapi import Body, Depends, Header, HTTPException

from .common import _DENIED, device_or_admin, household_for, soft

log = logging.getLogger("guardian.features.agents")

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY, household TEXT NOT NULL, member TEXT NOT NULL, name TEXT NOT NULL, created_by TEXT,
    token_hash TEXT NOT NULL UNIQUE, token_prefix TEXT NOT NULL, limits_json TEXT NOT NULL, created INTEGER NOT NULL,
    revoked INTEGER NOT NULL DEFAULT 0, last_used INTEGER);
CREATE TABLE IF NOT EXISTS agent_requests (
    request_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, ts INTEGER NOT NULL, merchant TEXT, amount REAL,
    currency TEXT, decision_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agent_spend (
    request_id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, amount REAL NOT NULL, ts INTEGER NOT NULL);
"""

TOKEN_PREFIX = "gag_"
LEVELS = ("auto", "notify", "confirm", "family", "block")
LEVEL_TEXT = {
    "auto": "L0 — approved quietly and counted in the budget.",
    "notify": "L1 — approved, and the person is told about it.",
    "confirm": "L2 — waiting for the person's own OK on their phone.",
    "family": "L3 — waiting for someone in the family circle to approve it.",
    "block": "L4 — declined. The reason and one next step are given.",
}
CATEGORIES = ("groceries", "dining", "shopping", "subscriptions", "gifts", "travel", "utilities", "health",
              "entertainment", "kids", "transport", "gift_cards", "crypto", "money_transfer", "other")
RISKY = ("gift_cards", "crypto", "money_transfer")
DEFAULT_LIMITS = {"per_purchase_max": 50.0, "daily_max": 200.0, "allowed_categories": [], "allowed_merchants": [],
                  "require_confirm_new_merchant": True}
DAY_S = 24 * 3600
MAX_LIMIT = 1_000_000.0


def lvl_max(*levels: str) -> str:
    return max((x for x in levels if x in LEVELS), key=LEVELS.index, default="auto")


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def norm_merchant(m: str) -> str:
    m = (m or "").strip().lower()
    for p in ("https://", "http://"):
        if m.startswith(p):
            m = m[len(p):]
    m = m.split("/", 1)[0].split("?", 1)[0]
    return m[4:] if m.startswith("www.") else m


def merchant_allowed(merchant: str, allowed: list[str]) -> bool:
    m = norm_merchant(merchant)
    return any(m == a or m.endswith("." + a) for a in (norm_merchant(x) for x in allowed) if a)


# ---------------- limits ----------------
def clean_limits(raw: dict | None, base: dict | None = None) -> dict:
    """Validate and merge limits; unknown keys are ignored, bad values are a 400 in plain words."""
    out = dict(base or DEFAULT_LIMITS)
    raw = raw or {}
    if not isinstance(raw, dict):
        raise HTTPException(400, "limits must be an object")
    for k in ("per_purchase_max", "daily_max"):
        if k in raw:
            try:
                v = float(raw[k])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{k} must be an amount in dollars") from None
            if not 0 <= v <= MAX_LIMIT:
                raise HTTPException(400, f"{k} must be between 0 and {int(MAX_LIMIT)}")
            out[k] = round(v, 2)
    if "allowed_categories" in raw:
        cats = raw["allowed_categories"] or []
        if not isinstance(cats, list) or any(str(c) not in CATEGORIES for c in cats):
            raise HTTPException(400, "allowed_categories must be a list of: " + ", ".join(CATEGORIES))
        out["allowed_categories"] = sorted({str(c) for c in cats})
    if "allowed_merchants" in raw:
        ms = raw["allowed_merchants"] or []
        if not isinstance(ms, list) or len(ms) > 100:
            raise HTTPException(400, "allowed_merchants must be a list of up to 100 shop web addresses")
        out["allowed_merchants"] = sorted({norm_merchant(str(m))[:120] for m in ms if norm_merchant(str(m))})
    if "require_confirm_new_merchant" in raw:
        out["require_confirm_new_merchant"] = bool(raw["require_confirm_new_merchant"])
    return out


def level_for(info: dict | None, *, amount: float, category: str | None, merchant: str = "",
              merchant_new: bool = False) -> dict:
    """The agent floor for one purchase. `info` is what agent_limits() returns (None = unknown agent)."""
    if not info or not info.get("active"):
        return {"level": "block", "reasons": ["This assistant has been disconnected from Guardian, so it cannot buy anything."]}
    lim = info["limits"]
    level, reasons = "notify", ["An assistant is buying this, so the person is always told."]
    cat = (category or "other").strip().lower()
    allowed = lim.get("allowed_categories") or []
    if merchant_new and lim.get("require_confirm_new_merchant", True):
        level = lvl_max(level, "confirm")
        reasons.append("The assistant has not bought from this shop before, so the person confirms it first.")
    if amount > float(lim.get("per_purchase_max", 0)):
        level = lvl_max(level, "family")
        reasons.append(f"${amount:,.2f} is over this assistant's limit of ${float(lim['per_purchase_max']):,.2f} per purchase.")
    if cat in RISKY:
        if cat in allowed:
            level = lvl_max(level, "family")
            reasons.append(f"{cat.replace('_', ' ').capitalize()} are allowed for this assistant, but the family still signs off.")
        else:
            level = "block"
            reasons.append(f"This assistant is not allowed to buy {cat.replace('_', ' ')} — that is how scammers take money.")
    elif allowed and cat not in allowed:
        level = "block"
        reasons.append(f"This assistant may only buy: {', '.join(c.replace('_', ' ') for c in allowed)}.")
    if lim.get("allowed_merchants") and merchant and not merchant_allowed(merchant, lim["allowed_merchants"]):
        level = "block"
        reasons.append("This assistant may only buy from the shops on its list.")
    spent = float(info.get("spent_today") or 0)
    if spent + amount > float(lim.get("daily_max", 0)):
        level = "block"
        reasons.append(f"This would take the assistant past its daily limit of ${float(lim['daily_max']):,.2f} "
                       f"(${spent:,.2f} already today).")
    return {"level": level, "reasons": reasons}


# ---------------- registry ----------------
def _row_public(store, r) -> dict:
    lim = json.loads(r["limits_json"])
    spent = spent_today(store, r["id"])
    return {"id": r["id"], "name": r["name"], "member": r["member"], "household": r["household"],
            "active": not r["revoked"], "revoked": bool(r["revoked"]), "prefix": r["token_prefix"], "limits": lim,
            "created": r["created"], "last_used": r["last_used"], "spent_today": spent,
            "remaining_today": max(0.0, round(float(lim.get("daily_max", 0)) - spent, 2))}


def create(store, household: str, member: str, name: str, limits: dict | None, created_by: str | None) -> dict:
    name = (name or "").strip()[:60]
    if not name:
        raise HTTPException(400, "Give the assistant a name, like \"Shopping helper\"")
    lim = clean_limits(limits)
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    aid = "agt_" + secrets.token_hex(6)
    store.x("INSERT INTO agents(id,household,member,name,created_by,token_hash,token_prefix,limits_json,created) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (aid, household, member, name, created_by, _hash(token), token[:8], json.dumps(lim), int(time.time())))
    return {"id": aid, "name": name, "member": member, "token": token, "prefix": token[:8], "limits": lim}


def get(store, agent_id: str) -> dict | None:
    r = store.q("SELECT * FROM agents WHERE id=?", (str(agent_id),))
    return _row_public(store, r[0]) if r else None


def list_agents(store, household: str, device: str | None = None) -> list[dict]:
    rows = store.q("SELECT * FROM agents WHERE household=? ORDER BY created", (household,))
    return [_row_public(store, r) for r in rows if device is None or device in (r["member"], r["created_by"])]


def resolve_token(store, token: str) -> dict | None:
    token = (token or "").strip()
    if not token.startswith(TOKEN_PREFIX):
        return None
    r = store.q("SELECT * FROM agents WHERE token_hash=?", (_hash(token),))
    if not r or r[0]["revoked"]:
        return None
    store.x("UPDATE agents SET last_used=? WHERE id=?", (int(time.time()), r[0]["id"]))
    return {"kind": "agent", "id": r[0]["id"], "name": r[0]["name"], "member": r[0]["member"], "household": r[0]["household"]}


def set_limits(store, agent_id: str, raw: dict) -> dict:
    r = store.q("SELECT limits_json FROM agents WHERE id=?", (agent_id,))
    if not r:
        raise HTTPException(404, "No such assistant")
    lim = clean_limits(raw, json.loads(r[0]["limits_json"]))
    store.x("UPDATE agents SET limits_json=? WHERE id=?", (json.dumps(lim), agent_id))
    return lim


def revoke(store, agent_id: str) -> bool:
    if not store.q("SELECT 1 FROM agents WHERE id=?", (agent_id,)):
        return False
    store.x("UPDATE agents SET revoked=1 WHERE id=?", (agent_id,))
    return True


# ---------------- spend (rolling 24 hours) ----------------
def record_spend(store, agent_id: str, request_id: str, amount: float, ts: int | None = None) -> None:
    """Count an approved agent purchase toward its daily_max (idempotent per request id)."""
    store.x("INSERT OR IGNORE INTO agent_spend(request_id,agent_id,amount,ts) VALUES(?,?,?,?)",
            (str(request_id), agent_id, round(float(amount), 2), int(ts or time.time())))


def spent_today(store, agent_id: str, now: int | None = None) -> float:
    since = int(now or time.time()) - DAY_S
    seen = {r["request_id"]: float(r["amount"]) for r in
            store.q("SELECT request_id, amount FROM agent_spend WHERE agent_id=? AND ts>=?", (agent_id, since))}
    seen.update(_purchases_table_spend(store, agent_id, since, seen))
    return round(sum(seen.values()), 2)


def _purchases_table_spend(store, agent_id: str, since: int, seen: dict) -> dict:
    """Approved agent purchases recorded by purchases.py itself (requests made outside MCP, e.g. the REST route).
    Read defensively: purchases.py owns that table and its columns."""
    try:
        cols = {r["name"] for r in store.q("PRAGMA table_info(purchase_requests)")}
    except Exception:  # noqa: BLE001
        return {}
    key = "request_id" if "request_id" in cols else "id" if "id" in cols else None
    actor = "actor_id" if "actor_id" in cols else None
    when = next((c for c in ("ts", "created", "created_ts") if c in cols), None)
    dec = "decision" if "decision" in cols else "status" if "status" in cols else None
    if not (key and actor and when and dec and "amount" in cols):
        return {}
    try:
        rows = store.q(f"SELECT {key} AS rid, amount FROM purchase_requests WHERE {actor}=? AND {when}>=? AND {dec}='approved'",
                       (agent_id, since))
    except Exception:  # noqa: BLE001
        return {}
    return {str(r["rid"]): float(r["amount"] or 0) for r in rows if str(r["rid"]) not in seen}


# ---------------- the bridge to purchases.py / budget.py (builder A), imported lazily ----------------
def purchases_mod(deps: dict):
    """purchases.py, or a test double injected as deps["purchases_mod"]. None when it is not installed."""
    if deps.get("purchases_mod") is not None:
        return deps["purchases_mod"]
    try:
        return importlib.import_module(".purchases", __package__)
    except ImportError:
        return None


def budget_mod(deps: dict):
    if deps.get("budget_mod") is not None:
        return deps["budget_mod"]
    try:
        return importlib.import_module(".budget", __package__)
    except ImportError:
        return None


def request_state(store, deps: dict, request_id: str) -> dict | None:
    """The current state of a purchase request (approved / pending / declined, level, reasons...).
    Uses purchases.get_request(store, request_id) when purchases.py provides it, else reads its table defensively."""
    mod = purchases_mod(deps)
    for name in ("get_request", "get"):
        fn = getattr(mod, name, None) if mod is not None else None
        if callable(fn):
            for args in ((store, request_id), (store, deps, request_id)):
                try:
                    r = fn(*args)
                except TypeError:
                    continue
                return dict(r) if r else None
    try:
        cols = [r["name"] for r in store.q("PRAGMA table_info(purchase_requests)")]
    except Exception:  # noqa: BLE001
        return None
    key = "request_id" if "request_id" in cols else "id" if "id" in cols else None
    if not key:
        return None
    rows = store.q(f"SELECT * FROM purchase_requests WHERE {key}=?", (request_id,))
    if not rows:
        return None
    row = {k: rows[0][k] for k in cols}
    out: dict = {}
    for k in ("decision_json", "json", "result"):
        if isinstance(row.get(k), str):
            try:
                out.update(json.loads(row[k]))
            except ValueError:
                pass
    for k, v in row.items():
        if isinstance(v, str) and v[:1] in "[{":
            try:
                v = json.loads(v)
            except ValueError:
                pass
        out.setdefault(k, v)
    if "decision" not in out and "status" in out:
        out["decision"] = out["status"]
    out["request_id"] = str(out.get("request_id") or row[key])
    return out


# ---------------- auth dependencies ----------------
def _bearer(authorization: str) -> str:
    return authorization.split(" ", 1)[1].strip() if authorization.startswith("Bearer ") else ""


def agent_auth(deps: dict):
    """Dependency: a `gag_…` bearer token -> {"kind": "agent", "id", "name", "member", "household"}; 401 otherwise."""
    store = deps["store"]
    store.ensure(SCHEMA)

    async def dep(authorization: str = Header(default="")):
        a = resolve_token(store, _bearer(authorization))
        if not a:
            raise HTTPException(401, "This assistant is not connected to Guardian (unknown or revoked token)")
        return a
    dep.__name__ = "agent_auth"
    return dep


def device_or_agent(deps: dict):
    """Dependency for routes an agent may also call: a `gag_…` token resolves to the agent dict (and a bad one is a 401,
    never a fall-through), any other bearer goes to device_auth -> {"kind": "human", "id": device, "member": device}."""
    store = deps["store"]
    store.ensure(SCHEMA)
    sd = soft(deps["device_auth"])

    async def dep(authorization: str = Header(default=""), device=Depends(sd)):
        tok = _bearer(authorization)
        if tok.startswith(TOKEN_PREFIX):
            a = resolve_token(store, tok)
            if not a:
                raise HTTPException(401, "This assistant is not connected to Guardian (unknown or revoked token)")
            return a
        if device is _DENIED:
            raise HTTPException(401, "Open this from a linked phone, or connect the assistant with its Guardian token")
        device = str(device)
        lab = store.q("SELECT label FROM device_meta WHERE device=?", (device,))
        return {"kind": "human", "id": device, "name": (lab[0]["label"] if lab and lab[0]["label"] else "A family member"),
                "member": device, "household": household_for(deps, device)}
    dep.__name__ = "device_or_agent"
    return dep


# ---------------- MCP config snippet (shown with the token, once) ----------------
def mcp_config(public_url: str, token: str) -> dict:
    base = (public_url or "https://<your-guardian>").rstrip("/")
    return {
        "url": base + "/mcp",
        "http": {"mcpServers": {"guardian": {"type": "http", "url": base + "/mcp",
                                             "headers": {"Authorization": "Bearer " + token}}}},
        "stdio": {"mcpServers": {"guardian": {"command": "python",
                                              "args": ["<path-to>/guardian-platform/tools/guardian_mcp_stdio.py"],
                                              "env": {"GUARDIAN_URL": base, "GUARDIAN_AGENT_TOKEN": token}}}},
    }


def summary(store, household: str) -> dict:
    rows = store.q("SELECT id, revoked FROM agents WHERE household=?", (household,))
    since = int(time.time()) - 7 * DAY_S
    ids = [r["id"] for r in rows]
    reqs = 0
    if ids:
        marks = ",".join("?" * len(ids))
        reqs = store.q(f"SELECT COUNT(*) n FROM agent_requests WHERE agent_id IN ({marks}) AND ts>=?", (*ids, since))[0]["n"]
    return {"agents": sum(1 for r in rows if not r["revoked"]), "revoked": sum(1 for r in rows if r["revoked"]),
            "requests_week": int(reqs)}


def mount(r, deps: dict):
    store, device_auth, require_auth = deps["store"], deps["device_auth"], deps["require_auth"]
    store.ensure(SCHEMA)
    either = device_or_admin(device_auth, require_auth)
    from .people import caregiver_guard
    settings = deps.get("settings")
    public = f"https://{settings.public_host}" if getattr(settings, "public_host", "") else ""

    def _limits_provider(agent_id: str) -> dict | None:
        return get(store, agent_id)

    def _level_provider(agent_id: str, *, amount: float, category: str | None = None, merchant: str = "",
                        merchant_new: bool = False) -> dict:
        return level_for(get(store, agent_id), amount=float(amount), category=category, merchant=merchant,
                         merchant_new=merchant_new)

    deps["agent_limits"] = _limits_provider
    deps["agent_level"] = _level_provider
    deps["agent_auth"] = agent_auth(deps)
    deps["device_or_agent"] = device_or_agent(deps)

    def _owned(agent_id: str, device: str | None) -> dict:
        a = get(store, agent_id)
        if not a or a["household"] != household_for(deps, device):
            raise HTTPException(404, "No such assistant")
        if device is not None and device not in (a["member"], _created_by(agent_id)):
            raise HTTPException(403, "Only the person this assistant buys for, or whoever set it up, can change it")
        return a

    def _created_by(agent_id: str) -> str | None:
        r = store.q("SELECT created_by FROM agents WHERE id=?", (agent_id,))
        return r[0]["created_by"] if r else None

    @r.post("/api/f/agents")
    async def agents_create(body: dict = Body(...), device: str = Depends(device_auth),
                            _cg=Depends(caregiver_guard(deps, "add_agent"))):
        household = household_for(deps, device)
        member = str(body.get("member") or device)
        if household_for(deps, member) != household:
            raise HTTPException(400, "That person is not in this household")
        out = create(store, household, member, str(body.get("name", "")), body.get("limits"), device)
        out["mcp"] = mcp_config(public, out["token"])
        out["note"] = ("Copy this token into the assistant now. It is shown only once; you can remove the assistant "
                       "here any time and the token stops working at once.")
        return out

    @r.get("/api/f/agents")
    async def agents_list(device: str | None = Depends(either)):
        return {"agents": list_agents(store, household_for(deps, device), device), "levels": LEVEL_TEXT,
                "categories": list(CATEGORIES), "mcp_url": (public or "") + "/mcp"}

    @r.post("/api/f/agents/{agent_id}/limits")
    async def agents_limits(agent_id: str, body: dict = Body(...), device: str | None = Depends(either),
                            _cg=Depends(caregiver_guard(deps, "agent_limits"))):
        _owned(agent_id, device)
        raw = body.get("limits") if isinstance(body.get("limits"), dict) else body
        return {"id": agent_id, "limits": set_limits(store, agent_id, raw)}

    @r.delete("/api/f/agents/{agent_id}")
    async def agents_revoke(agent_id: str, device: str | None = Depends(either),
                            _cg=Depends(caregiver_guard(deps, "revoke_agent"))):
        _owned(agent_id, device)
        revoke(store, agent_id)
        return {"ok": True, "id": agent_id, "message": "The assistant is disconnected. Its token no longer works."}

    from . import mcp_server
    mcp_server.mount(r, deps)
    return {"routes": ["/api/f/agents", "/api/f/agents/{id}/limits", "/api/f/agents/{id}", "/mcp"]}


