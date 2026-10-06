"""Feed habits from what Guardian already sees, without remembering where anyone went.

Call `on_lookup` from the core's DNS resolver (and the extension's /api/ext/check)
after the detector has produced its verdict. The host is mapped to a category in
memory and then thrown away; only the category reaches the habit store.

    from guardian_features.dns_hook import LookupHook
    hook = LookupHook(features.habits)
    ...in the resolver, after verdict:
    alert = hook.on_lookup(device_id, qname, verdict)
    if alert: await notify(...)   # or let /api/f/events-style handling do it
"""
from __future__ import annotations

import time

# Registrable domains (eTLD+1). Extend freely; matching is suffix-based.
CATEGORIES = {
    "payment": ["zellepay.com", "cash.app", "venmo.com", "paypal.com", "chase.com", "wellsfargo.com",
                "bankofamerica.com", "usbank.com", "regions.com", "truist.com", "capitalone.com",
                "navyfederal.org", "citi.com", "pnc.com"],
    "gift_card": ["giftcardmall.com", "gcm.com", "mygiftcardsite.com", "giftcards.com", "vanillagift.com",
                  "onevanilla.com", "balance.amazon.com", "giftcardgranny.com", "raise.com"],
    "crypto": ["coinbase.com", "binance.us", "kraken.com", "crypto.com", "bitcoindepot.com",
               "coinflip.tech", "athenabitcoin.com", "coinme.com", "libertyx.com", "bitstop.co"],
    "wire": ["westernunion.com", "moneygram.com", "remitly.com", "wise.com", "xoom.com", "ria-moneytransfer.com"],
    "remote_access": ["anydesk.com", "teamviewer.com", "ultraviewer.net", "rustdesk.com", "logmein.com",
                      "screenconnect.com", "connectwise.com", "splashtop.com", "zoho.com/assist", "supremocontrol.com"],
}
_SUFFIX = {d: k for k, ds in CATEGORIES.items() for d in ds if "/" not in d}


def categorize(host: str) -> str | None:
    h = (host or "").lower().rstrip(".")
    parts = h.split(".")
    for i in range(len(parts) - 1):
        k = _SUFFIX.get(".".join(parts[i:]))
        if k:
            return k
    return None


class LookupHook:
    """Turns a stream of lookups into habit events. Debounced so one page load
    (dozens of lookups) counts once, and 'activity' ticks once per hour."""

    def __init__(self, habits, debounce_seconds: int = 600):
        self.habits = habits
        self.debounce = debounce_seconds
        self._last: dict[tuple[str, str], float] = {}

    def _due(self, device: str, kind: str, now: float, gap: float) -> bool:
        k = (device, kind)
        if now - self._last.get(k, 0) < gap:
            return False
        self._last[k] = now
        if len(self._last) > 50_000:  # bounded memory
            self._last.clear()
        return True

    def on_lookup(self, device: str, host: str, verdict: dict | None = None, now: float | None = None):
        now = now or time.time()
        alerts = []
        if self._due(device, "activity", now, 3600):
            self.habits.record(device, "activity", int(now))
        action = (verdict or {}).get("action")
        kinds = []
        if action in ("block", "hold"):
            kinds.append("blocked")
        elif action == "warn":
            kinds.append("warned")
        if (verdict or {}).get("new_domain"):
            kinds.append("new_domain")
        cat = categorize(host)
        if cat:
            kinds.append(cat)
        for k in kinds:
            if self._due(device, k, now, self.debounce):
                a = self.habits.record(device, k, int(now))
                if a:
                    alerts.append(a)
        return alerts[0] if alerts else None
