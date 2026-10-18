"""Test doubles for builder A's purchases.py / budget.py, injected as deps["purchases_mod"] / deps["budget_mod"].
Used ONLY by test_cards / test_agents / test_mcp; production code imports the real modules lazily."""
import base64
import hashlib
import hmac
import json
import secrets
import time

KEY = b"fake-purchases-key"
LEVELS = ("auto", "notify", "confirm", "family", "block")


def _mx(*ls):
    return max(ls, key=LEVELS.index)


class FakePurchases:
    """Rules: 'badshop' -> block; amount < 20 auto, < 100 confirm, else family; gift_cards category -> family;
    an agent actor gets deps["agent_level"] folded in (what the real evaluate does)."""

    def __init__(self, delay: float = 0.0):
        self.requests: dict[str, dict] = {}
        self.tokens: dict[str, dict] = {}
        self.calls: list[dict] = []
        self.delay = delay

    @staticmethod
    def cart_hash(merchant, items, total, currency):
        canon = {"currency": currency, "merchant": str(merchant).lower(), "total": f"{float(total):.2f}",
                 "items": sorted(({"name": i["name"], "qty": i["qty"], "price": f"{float(i['price']):.2f}"} for i in items),
                                 key=lambda x: x["name"])}
        return hashlib.sha256(json.dumps(canon, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _mint(self, rid):
        r = self.requests[rid]
        exp = int(time.time()) + 900
        sig = hmac.new(KEY, f"{rid}|{r.get('cart_hash')}|{r['amount']}|{r['merchant']}|{exp}".encode(), hashlib.sha256).digest()
        tok = "ga_" + base64.urlsafe_b64encode(sig).decode().rstrip("=") + "." + rid
        self.tokens[tok] = {"request_id": rid, "used": False, "expires": exp}
        r["approval_token"] = tok
        return tok

    async def evaluate(self, store, deps, req):
        if self.delay:
            import asyncio
            await asyncio.sleep(self.delay)
        self.calls.append(req)
        m = req["merchant"]
        merchant = (m.get("domain") or m.get("name") or "").lower()
        cat = next((i.get("category") for i in req.get("items") or [] if i.get("category")), None) or "shopping"
        amt = float(req["amount"])
        reasons = []
        if "badshop" in merchant:
            level = "block"
            reasons.append("This shop is on the known-bad list.")
        else:
            level = "auto" if amt < 20 else "confirm" if amt < 100 else "family"
            reasons.append(f"rule level {level}")
            if cat == "gift_cards":
                level = _mx(level, "family")
        if req["actor"]["kind"] == "agent" and deps.get("agent_level"):
            al = deps["agent_level"](req["actor"]["id"], amount=amt, category=cat, merchant=merchant, merchant_new=False)
            level = _mx(level, al["level"])
            reasons += al["reasons"]
        rid = "pr_" + secrets.token_hex(4)
        decision = "approved" if level in ("auto", "notify") else "declined" if level == "block" else "pending"
        d = {"request_id": rid, "level": level, "decision": decision, "reasons": reasons, "advice": "advice: " + level,
             "category": cat, "budget": {"envelope": cat, "spent": 0, "limit": 100, "after": amt},
             "expires_at": int(time.time()) + 1800, "ai": {"used": False}, "actor": req["actor"], "amount": amt,
             "merchant": merchant, "cart_hash": req.get("cart_hash")}
        self.requests[rid] = d
        if decision == "approved":
            self._mint(rid)
        return dict(d)

    def get_request(self, store, request_id):
        r = self.requests.get(request_id)
        return dict(r) if r else None

    def decide(self, rid, approve=True):
        r = self.requests[rid]
        r["decision"] = "approved" if approve else "declined"
        if approve:
            self._mint(rid)

    def verify(self, store, deps, token, cart_hash, amount, merchant, consume=False):
        t = self.tokens.get(token)
        if not t:
            return {"valid": False, "reason": "unknown token", "request_id": None}
        if t["used"]:
            return {"valid": False, "reason": "already used", "request_id": t["request_id"]}
        if consume:
            t["used"] = True
        return {"valid": True, "reason": "ok", "request_id": t["request_id"]}


class FakeBudget:
    CATEGORIES = ("groceries", "dining", "shopping", "gift_cards")

    def __init__(self):
        self.env = {"groceries": (400.0, 310.0), "shopping": (200.0, 50.0)}

    def check(self, store, member, category, amount):
        lim, spent = self.env.get(category, (None, 0.0))
        return {"envelope": category, "spent": spent, "limit": lim, "after": spent + amount, "level_hint": "auto"}
