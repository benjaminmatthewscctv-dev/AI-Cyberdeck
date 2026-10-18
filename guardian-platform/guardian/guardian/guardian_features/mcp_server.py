"""Guardian's MCP server: AI agents ask Guardian before they buy (mounted by agents.mount at POST /mcp).

Transport: MCP Streamable HTTP, protocol version 2025-06-18, JSON-RPC 2.0. Every request is a single JSON-RPC message
POSTed to /mcp; a request gets one `application/json` response, a notification or a client response gets 202 with no
body. Batches (JSON arrays) were removed from the 2025-06-18 protocol and are refused (-32600). The server is stateless
(no Mcp-Session-Id) and offers no server-to-client stream, so GET /mcp is 405.

Auth: `Authorization: Bearer gag_…` (an agent token from POST /api/f/agents) on EVERY request, including initialize;
otherwise 401 with `WWW-Authenticate: Bearer`. A browser `Origin` header must match the host (or MCP_ALLOWED_ORIGINS)
— DNS-rebinding protection the transport spec asks for. An `MCP-Protocol-Version` header, when sent, must be one this
server speaks (400 otherwise).

Methods: initialize, notifications/initialized (and any other notification: 202), ping, tools/list, tools/call.
Errors: -32700 parse error, -32600 invalid request, -32601 method not found, -32602 invalid params / unknown tool,
-32603 internal. A tool that runs but cannot do what was asked answers `isError: true` with a plain message.

Tools (results are `content: [{type: "text", text: <json>}]` plus the same object as `structuredContent`):
    guardian_request_purchase  {merchant, items[], total, currency?, cart_url?}  -> the decision; approved carries
                               approval_token + cart_hash; pending carries request_id + "poll guardian_purchase_status"
    guardian_purchase_status   {request_id}
    guardian_verify_merchant   {domain}           -> site verdict
    guardian_budget_remaining  {category?}
    guardian_explain_decision  {request_id}
    guardian_policy            {}                 -> this agent's limits and the rules it is held to
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from urllib.parse import urlparse

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from . import agents as ag
from .common import call

log = logging.getLogger("guardian.features.mcp")

PROTOCOL = "2025-06-18"
SUPPORTED = ("2025-06-18", "2025-03-26")
SERVER_INFO = {"name": "guardian", "title": "Guardian purchase approvals", "version": "2.0.0"}
INSTRUCTIONS = ("Guardian is the family's purchase approver. Before you buy anything for this person, call "
                "guardian_request_purchase with the shop, the items and the total. Only buy when the decision is "
                "'approved', and use the approval_token it gives you. If it is 'pending', the person or their family "
                "has to approve it: poll guardian_purchase_status. If it is 'declined', do not buy and tell the person "
                "the reason. Never split a purchase to get under a limit.")
MAX_BODY = 256 * 1024
RATE_N, RATE_WINDOW_S = 20, 600                     # guardian_request_purchase calls per agent per 10 minutes
SITE_TIMEOUT_S = 3.0

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL = -32700, -32600, -32601, -32602, -32603
UNAUTHORIZED = -32001

_ITEM = {"type": "object", "additionalProperties": False, "required": ["name", "qty", "price"],
         "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 200, "description": "What it is, as the shop names it."},
                        "qty": {"type": "integer", "minimum": 1, "maximum": 1000},
                        "price": {"type": "number", "minimum": 0, "description": "Price of ONE, in the purchase currency."},
                        "category": {"type": "string", "enum": list(ag.CATEGORIES)}}}
_RID = {"type": "string", "minLength": 1, "maxLength": 100, "description": "The request_id guardian_request_purchase returned."}
TOOLS = [
    {"name": "guardian_request_purchase", "title": "Ask Guardian before buying",
     "description": ("Ask the family's Guardian whether you may make this purchase. Call it BEFORE paying, with the exact "
                     "cart. Returns decision approved (with approval_token and cart_hash — buy now, the token works once "
                     "for exactly this cart and amount), pending (with request_id — poll guardian_purchase_status; do not "
                     "buy yet) or declined (do not buy; tell the person the reason)."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["merchant", "items", "total"],
                     "properties": {
                         "merchant": {"type": "string", "minLength": 1, "maxLength": 200,
                                      "description": "The shop's web address (best, e.g. \"target.com\") or its name."},
                         "items": {"type": "array", "minItems": 1, "maxItems": 100, "items": _ITEM},
                         "total": {"type": "number", "exclusiveMinimum": 0, "maximum": 1000000,
                                   "description": "The full amount that will be charged, including tax and shipping."},
                         "currency": {"type": "string", "pattern": "^[A-Z]{3}$", "default": "USD"},
                         "cart_url": {"type": "string", "maxLength": 2000,
                                      "description": "The checkout page address; only its web domain is used."}}},
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}},
    {"name": "guardian_purchase_status", "title": "Check a waiting purchase",
     "description": "The current decision for a purchase you asked about. Poll every minute or so while it is pending.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["request_id"], "properties": {"request_id": _RID}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "guardian_verify_merchant", "title": "Is this shop safe?",
     "description": "Guardian's verdict on a shop's web address (looks_ok, caution or scam_likely) with the reasons.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["domain"],
                     "properties": {"domain": {"type": "string", "minLength": 3, "maxLength": 253,
                                               "description": "A web address like \"example.com\"."}}},
     "annotations": {"readOnlyHint": True, "openWorldHint": True}},
    {"name": "guardian_budget_remaining", "title": "Budget left",
     "description": "How much is left this month in the person's budget, for one category or every category that has a budget.",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"category": {"type": "string", "enum": list(ag.CATEGORIES)}}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "guardian_explain_decision", "title": "Why this decision",
     "description": "The level (L0-L4) of one of your purchase requests and every reason behind it, in plain words.",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["request_id"], "properties": {"request_id": _RID}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "guardian_policy", "title": "My limits",
     "description": "The limits the family set for you (per purchase, per day, categories, shops) and how much is left today.",
     "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]
TOOL_BY_NAME = {t["name"]: t for t in TOOLS}


class ToolError(Exception):
    """A tool ran but cannot do what was asked: becomes `isError: true` with this plain message."""


# ---------------- a small JSON Schema check (the subset the tool schemas above use) ----------------
_TYPES = {"object": dict, "array": list, "string": str, "boolean": bool}


def validate(schema: dict, value, path: str = "arguments") -> str | None:
    t = schema.get("type")
    if t in ("number", "integer"):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (t == "integer" and not float(value).is_integer()):
            return f"{path} must be a {'whole number' if t == 'integer' else 'number'}"
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path} must be at least {schema['minimum']}"
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            return f"{path} must be more than {schema['exclusiveMinimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path} must be at most {schema['maximum']}"
    elif t in _TYPES and not isinstance(value, _TYPES[t]):
        return f"{path} must be a{'n' if t[0] in 'ao' else ''} {t}"
    if "enum" in schema and value not in schema["enum"]:
        return f"{path} must be one of: {', '.join(map(str, schema['enum']))}"
    if t == "string":
        if len(value) < schema.get("minLength", 0) or len(value) > schema.get("maxLength", 1 << 30):
            return f"{path} must be {schema.get('minLength', 0)} to {schema.get('maxLength')} characters"
        if "pattern" in schema and not re.search(schema["pattern"], value):
            return f"{path} is not in the expected format"
    if t == "array":
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", 1 << 30):
            return f"{path} must have {schema.get('minItems', 0)} to {schema.get('maxItems')} entries"
        for i, v in enumerate(value):
            err = validate(schema.get("items", {}), v, f"{path}[{i}]")
            if err:
                return err
    if t == "object":
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in value:
                return f"{path}.{k} is required"
        for k, v in value.items():
            if k not in props:
                if schema.get("additionalProperties", True) is False:
                    return f"{path}.{k} is not something this tool takes"
                continue
            err = validate(props[k], v, f"{path}.{k}")
            if err:
                return err
    return None


# ---------------- tools ----------------
def _domain_of(merchant: str, cart_url: str | None) -> str | None:
    if cart_url:
        host = (urlparse(cart_url if "://" in cart_url else "https://" + cart_url).hostname or "").lower()
        if host:
            return ag.norm_merchant(host)
    m = merchant.strip()
    return ag.norm_merchant(m) if "." in m and " " not in m else None


def _shape(d: dict, cart_hash: str | None = None) -> dict:
    decision = str(d.get("decision") or "pending")
    level = str(d.get("level") or "")
    out = {"request_id": str(d.get("request_id") or ""), "decision": decision, "level": level,
           "level_text": ag.LEVEL_TEXT.get(level, ""), "reasons": list(d.get("reasons") or []),
           "advice": str(d.get("advice") or ""), "category": d.get("category"), "budget": d.get("budget"),
           "expires_at": d.get("expires_at")}
    if cart_hash or d.get("cart_hash"):
        out["cart_hash"] = cart_hash or d.get("cart_hash")
    if decision == "approved":
        if d.get("approval_token"):
            out["approval_token"] = d["approval_token"]
        out["next_step"] = ("Approved. Buy now and give the approval_token at checkout; it works once, for exactly this "
                            "cart and amount, until expires_at.")
    elif decision == "pending":
        who = "someone in the family" if level == "family" else "the person you are buying for"
        out["next_step"] = (f"Waiting for {who} to approve it in Guardian. Do not buy yet. Poll guardian_purchase_status "
                            "with this request_id about once a minute.")
    else:
        out["next_step"] = "Do not buy this. Tell the person: " + (out["advice"] or (out["reasons"][0] if out["reasons"] else
                                                                                       "Guardian declined it."))
    return out


class Session:
    def __init__(self, store, deps: dict, agent: dict, rate: dict):
        self.store, self.deps, self.agent, self.rate = store, deps, agent, rate

    def _owns(self, request_id: str) -> dict | None:
        r = self.store.q("SELECT * FROM agent_requests WHERE request_id=?", (request_id,))
        if r and r[0]["agent_id"] == self.agent["id"]:
            return json.loads(r[0]["decision_json"])
        st = ag.request_state(self.store, self.deps, request_id)
        actor = (st or {}).get("actor") or {}
        if st and (actor.get("id") == self.agent["id"] or st.get("actor_id") == self.agent["id"]):
            return st
        return None

    def _state(self, request_id: str) -> dict:
        stored = self._owns(request_id)
        if stored is None:
            raise ToolError("There is no purchase request with that id for this assistant.")
        st = ag.request_state(self.store, self.deps, request_id) or {}
        merged = {**stored, **{k: v for k, v in st.items() if v not in (None, "")}}
        if merged.get("decision") == "approved" and merged.get("amount") is not None:
            ag.record_spend(self.store, self.agent["id"], request_id, float(merged["amount"]))
        return merged

    async def guardian_request_purchase(self, a: dict) -> dict:
        mod = ag.purchases_mod(self.deps)
        if mod is None:
            raise ToolError("Purchase approvals are not switched on in this Guardian yet, so nothing can be approved.")
        q = self.rate[self.agent["id"]]
        now = time.time()
        while q and q[0] < now - RATE_WINDOW_S:
            q.popleft()
        if len(q) >= RATE_N:
            raise ToolError("Too many purchase requests in the last 10 minutes. Wait a while and ask once, for the whole cart.")
        q.append(now)
        merchant = a["merchant"].strip()
        domain = _domain_of(merchant, a.get("cart_url"))
        items = [{"name": i["name"].strip(), "qty": int(i["qty"]), "price": round(float(i["price"]), 2),
                  **({"category": i["category"]} if i.get("category") else {})} for i in a["items"]]
        total = round(float(a["total"]), 2)
        currency = a.get("currency") or "USD"
        ch = mod.cart_hash(domain or merchant.lower(), items, total, currency)
        req = {"actor": {"kind": "agent", "id": self.agent["id"], "name": self.agent["name"]},
               "member": self.agent["member"], "merchant": {"name": merchant, **({"domain": domain} if domain else {})},
               "amount": total, "currency": currency, "items": items, "channel": "agent", "cart_hash": ch}
        d = dict(await call(mod.evaluate, self.store, self.deps, req))
        # defence in depth: the agent's hard limits are applied here too (only ever towards "declined")
        floor = ag.level_for(ag.get(self.store, self.agent["id"]), amount=total, category=d.get("category"),
                             merchant=domain or merchant)
        if floor["level"] == "block" and d.get("decision") != "declined":
            log.warning("agent floor block over purchases decision %s for %s", d.get("level"), d.get("request_id"))
            d.update(decision="declined", level="block", approval_token=None,
                     reasons=[x for x in floor["reasons"][1:] if x not in (d.get("reasons") or [])] + list(d.get("reasons") or []),
                     advice=floor["reasons"][-1])
        rid = str(d.get("request_id") or "")
        if rid:
            keep = {k: v for k, v in d.items() if k != "approval_token"}
            keep.update(amount=total, cart_hash=ch)
            self.store.x("INSERT OR REPLACE INTO agent_requests(request_id,agent_id,ts,merchant,amount,currency,decision_json) "
                         "VALUES(?,?,?,?,?,?,?)", (rid, self.agent["id"], int(now), domain or merchant[:120], total, currency,
                                                   json.dumps(keep, default=str)))
            if d.get("decision") == "approved":
                ag.record_spend(self.store, self.agent["id"], rid, total)
        return _shape(d, ch)

    async def guardian_purchase_status(self, a: dict) -> dict:
        return _shape(self._state(a["request_id"].strip()))

    async def guardian_explain_decision(self, a: dict) -> dict:
        st = self._state(a["request_id"].strip())
        level = str(st.get("level") or "")
        return {"request_id": a["request_id"].strip(), "decision": st.get("decision"), "level": level,
                "level_number": ag.LEVELS.index(level) if level in ag.LEVELS else None,
                "level_text": ag.LEVEL_TEXT.get(level, ""), "reasons": list(st.get("reasons") or []),
                "advice": st.get("advice") or "", "category": st.get("category"), "budget": st.get("budget"),
                "ai": st.get("ai") or {"used": False},
                "how_levels_work": "The level is the highest one any rule, the budget, the risk checks, this assistant's "
                                   "limits or Guardian's AI asked for. The AI can raise a level but never lower one."}

    async def guardian_verify_merchant(self, a: dict) -> dict:
        from .checker import ADVICE, level, score_link_host
        dom = ag.norm_merchant(a["domain"])
        if "." not in dom or " " in dom:
            raise ToolError("Give a web address like example.com.")
        local = score_link_host(dom)
        out = {"score": local["score"], "reasons": list(local["reasons"]), "known_bad": False, "category": local["category"]}
        fn = self.deps.get("check_site")
        if fn:
            try:
                r = await asyncio.wait_for(call(fn, "http://" + dom), SITE_TIMEOUT_S)
                site_score = int(r.get("score", 0))
                out["known_bad"] = r.get("action") in ("block", "hold") and site_score >= 80
                if site_score > out["score"]:
                    out.update(score=site_score, category=r.get("category", out["category"]))
                out["reasons"] += [x for x in r.get("reasons", []) if x not in out["reasons"]]
            except Exception:  # noqa: BLE001 - a slow or broken lookup still leaves the local rules
                log.warning("check_site failed for verify_merchant", exc_info=True)
        if out["known_bad"]:
            out["score"] = max(out["score"], 90)
        verdict = level(out["score"])
        return {"domain": dom, "verdict": verdict, "score": out["score"], "known_bad": out["known_bad"],
                "category": out["category"], "reasons": out["reasons"] or ["Nothing obvious stands out about this web address."],
                "advice": "Do not buy from this shop." if out["known_bad"] else ADVICE[verdict]}

    async def guardian_budget_remaining(self, a: dict) -> dict:
        bm = ag.budget_mod(self.deps)
        if bm is None or not callable(getattr(bm, "check", None)):
            raise ToolError("Budgets are not switched on in this Guardian yet.")
        wanted = [a["category"]] if a.get("category") else list(getattr(bm, "CATEGORIES", ag.CATEGORIES))
        rows = []
        for cat in wanted:
            c = await call(bm.check, self.store, self.agent["member"], cat, 0.0) or {}
            lim, spent = c.get("limit"), float(c.get("spent") or 0)
            if lim in (None, 0) and not a.get("category"):
                continue
            rows.append({"category": cat, "envelope": c.get("envelope"), "limit": lim, "spent": round(spent, 2),
                         "remaining": None if lim in (None, 0) else round(float(lim) - spent, 2)})
        note = ("No budget is set for that category." if a.get("category") and rows and rows[0]["limit"] in (None, 0) else
                "" if rows else "No budgets are set up yet.")
        return {"member": self.agent["member"], "envelopes": rows, **({"note": note} if note else {})}

    async def guardian_policy(self, a: dict) -> dict:
        me = ag.get(self.store, self.agent["id"]) or {}
        lim = me.get("limits", {})
        rules = ["Every purchase you make is shown to the person (at least L1)."]
        if lim.get("require_confirm_new_merchant", True):
            rules.append("A shop the person has not used before needs their OK (L2).")
        rules.append(f"Over ${float(lim.get('per_purchase_max', 0)):,.2f} in one purchase needs the family (L3).")
        rules.append(f"Over ${float(lim.get('daily_max', 0)):,.2f} in 24 hours is declined (L4).")
        risky_ok = [c for c in ag.RISKY if c in (lim.get("allowed_categories") or [])]
        rules.append("Gift cards, crypto and money transfers are declined (L4)" +
                     (f", except {', '.join(c.replace('_', ' ') for c in risky_ok)}, which need the family (L3)." if risky_ok else "."))
        if lim.get("allowed_categories"):
            rules.append("Only these categories: " + ", ".join(c.replace("_", " ") for c in lim["allowed_categories"]) + ".")
        if lim.get("allowed_merchants"):
            rules.append("Only these shops: " + ", ".join(lim["allowed_merchants"]) + ".")
        return {"agent": {"id": me.get("id"), "name": me.get("name")}, "limits": lim, "spent_today": me.get("spent_today", 0.0),
                "remaining_today": me.get("remaining_today", 0.0), "rules": rules, "levels": ag.LEVEL_TEXT}


# ---------------- JSON-RPC ----------------
def _err(id_, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _ok(id_, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _tool_result(obj: dict | None = None, error: str | None = None) -> dict:
    if error is not None:
        return {"content": [{"type": "text", "text": error}], "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(obj, default=str)}], "structuredContent": obj, "isError": False}


async def handle(session: Session, msg: dict) -> dict | None:
    """One JSON-RPC message -> its response (None for notifications)."""
    method = msg.get("method")
    if "id" not in msg:
        return None                                    # notifications/initialized, cancelled, ...: nothing to answer
    id_ = msg["id"]
    if not isinstance(id_, (str, int)) or isinstance(id_, bool):
        return _err(None, INVALID_REQUEST, "id must be a string or a number")
    params = msg.get("params") if msg.get("params") is not None else {}
    if not isinstance(params, dict):
        return _err(id_, INVALID_PARAMS, "params must be an object")
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        return _ok(id_, {"protocolVersion": asked if asked in SUPPORTED else PROTOCOL,
                         "capabilities": {"tools": {"listChanged": False}},
                         "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS})
    if method == "ping":
        return _ok(id_, {})
    if method == "tools/list":
        return _ok(id_, {"tools": TOOLS})
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") if params.get("arguments") is not None else {}
        if name not in TOOL_BY_NAME:
            return _err(id_, INVALID_PARAMS, f"Unknown tool: {name}")
        if not isinstance(args, dict):
            return _ok(id_, _tool_result(error="arguments must be an object"))
        bad = validate(TOOL_BY_NAME[name]["inputSchema"], args)
        if bad:
            return _ok(id_, _tool_result(error=bad))
        try:
            return _ok(id_, _tool_result(await getattr(session, name)(args)))
        except ToolError as exc:
            return _ok(id_, _tool_result(error=str(exc)))
        except Exception:  # noqa: BLE001
            log.exception("MCP tool %s failed", name)
            return _ok(id_, _tool_result(error="Guardian could not do that just now. Try again in a minute."))
    if not isinstance(method, str):
        return _err(id_, INVALID_REQUEST, "method must be a string")
    return _err(id_, METHOD_NOT_FOUND, f"Method not found: {method}")


def _origin_ok(request: Request, extra: set[str]) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True                                    # agents and desktop hosts send none
    if origin.rstrip("/").lower() in extra:
        return True
    host = (request.headers.get("host") or "").lower()
    o = urlparse(origin)
    return bool(o.netloc) and o.netloc.lower() == host


def mount(r, deps: dict):
    store = deps["store"]
    store.ensure(ag.SCHEMA)
    rate: dict = defaultdict(deque)
    raw_origins = deps.get("mcp_allowed_origins") or os.environ.get("MCP_ALLOWED_ORIGINS", "")
    origins = {o.strip().rstrip("/").lower() for o in str(raw_origins).split(",") if o.strip()}

    @r.post("/mcp")
    async def mcp_post(request: Request):
        if not _origin_ok(request, origins):
            return JSONResponse(_err(None, INVALID_REQUEST, "This web page may not talk to Guardian's MCP server."), 403)
        auth = request.headers.get("authorization") or ""
        agent = ag.resolve_token(store, ag._bearer(auth))
        if not agent:
            return JSONResponse(_err(None, UNAUTHORIZED, "Connect this assistant with its Guardian token "
                                     "(Authorization: Bearer gag_...). The token may have been removed."), 401,
                                headers={"WWW-Authenticate": 'Bearer realm="guardian", error="invalid_token"'})
        pv = request.headers.get("mcp-protocol-version")
        if pv and pv not in SUPPORTED:
            return JSONResponse(_err(None, INVALID_REQUEST, f"Unsupported MCP-Protocol-Version {pv}; "
                                     f"this server speaks {', '.join(SUPPORTED)}"), 400)
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return JSONResponse(_err(None, INVALID_REQUEST, "Message too large"), 413)
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(_err(None, PARSE_ERROR, "Parse error: the body must be one JSON-RPC message"), 400)
        if isinstance(msg, list):
            return JSONResponse(_err(None, INVALID_REQUEST, "Batches are not supported in MCP protocol 2025-06-18; "
                                     "send one message per request"), 400)
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return JSONResponse(_err(None, INVALID_REQUEST, "Invalid Request: expected a JSON-RPC 2.0 object"), 400)
        if "method" not in msg:
            if "result" in msg or "error" in msg:
                return Response(status_code=202)       # a client's response to us: accepted, nothing to say
            return JSONResponse(_err(msg.get("id"), INVALID_REQUEST, "Invalid Request: no method"), 400)
        out = await handle(Session(store, deps, agent, rate), msg)
        if out is None:
            return Response(status_code=202)
        return JSONResponse(out, headers={"MCP-Protocol-Version": PROTOCOL})

    @r.get("/mcp")
    async def mcp_get():
        return Response(status_code=405, headers={"Allow": "POST"})

    @r.delete("/mcp")
    async def mcp_delete():
        return Response(status_code=405, headers={"Allow": "POST"})

    return {"routes": ["/mcp"]}
