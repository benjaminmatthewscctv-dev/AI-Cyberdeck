"""Push notifications to the trusted contact via ntfy (https://ntfy.sh or self-hosted).

Notifications never include the web address - only the device, the kind of threat, and a link
to the dashboard. That keeps the protected person's browsing private from whoever gets the alert.
"""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger("guardian.notify")

CATEGORY_LABELS = {
    "known_threat": "Known scam or malware site",
    "remote_access": "Remote-control software",
    "credential_harvest": "Fake sign-in or payment page",
    "fake_support": "Fake tech support",
    "payment_scam": "Gift card or crypto payment request",
    "impersonation": "Pretending to be a known company",
    "suspicious": "Suspicious site",
}


class Notifier:
    def __init__(self, settings, client: httpx.AsyncClient):
        self.s = settings
        self.client = client

    @property
    def enabled(self) -> bool:
        return bool(self.s.ntfy_url)

    async def hold(self, device_name: str, category: str | None) -> None:
        if not self.enabled:
            return
        label = CATEGORY_LABELS.get(category or "suspicious", "Suspicious site")
        # query parameters (not headers) so device names with any characters survive
        params = {"title": f"Site held on {device_name}", "priority": "high", "tags": "warning"}
        if self.s.dashboard_url:
            params["click"] = self.s.dashboard_url
        headers = {}
        if self.s.ntfy_token:
            headers["Authorization"] = f"Bearer {self.s.ntfy_token}"
        body = f"{label}. It stays blocked until you approve or deny it in Security Center."
        try:
            await self.client.post(self.s.ntfy_url, content=body.encode(), params=params,
                                   headers=headers, timeout=5)
        except httpx.HTTPError as exc:
            log.warning("Notification failed: %s", exc)
