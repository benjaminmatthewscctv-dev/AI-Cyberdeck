"""Reach (#28, #10): bring protection to phones Guardian cannot run an app on.

#28  iPhones: an Apple configuration profile that turns on DNS-over-HTTPS to this home node for every app
     on the phone, so scam sites are blocked system-wide without an App Store build. The profile points at
     the node's existing per-device DoH path (/dns-query/<device token>). Because a .mobileconfig must be
     fetched without a login screen, the download link carries a one-time token minted by the linked app.
     The web app's manifest also gains a share target so "Share -> Security Center" opens the Check tab.

#10  Landlines: a plain guide for forwarding a landline to a Google Voice number that the phone's
     connected-apps watch already screens, plus the ATA option, and a checklist item `landline_covered`.

    POST /api/f/ios/profile                device  -> {url, expires_in}  one-time link to the profile
    GET  /app/guardian-dns.mobileconfig    ?t=<one-time token>  -> the Apple DoH profile (no login)
    GET  /api/f/reach/landline             device  -> the landline guide + checklist item
    POST /app/share                        PWA share target -> 303 to the Check tab, pre-filled

Module name for AREA_MODULES: "reach".
"""
from __future__ import annotations

import logging
import secrets
import time

from fastapi import Depends, HTTPException
from fastapi.responses import Response

from .common import device_or_admin

log = logging.getLogger("guardian.features.reach")

SCHEMA = """
CREATE TABLE IF NOT EXISTS ios_profile_links (
    token TEXT PRIMARY KEY, device TEXT, doh_token TEXT NOT NULL, created INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0);
"""

LINK_TTL_S = 600
# The home node the phone reaches over Tailscale (the PC is the sole host since 2026-10-12). Overridden by
# PUBLIC_HOST / the dashboard URL when the integrator sets one.
DEFAULT_HOST = "laptop-r4uvue36.tail06adb8.ts.net"


def _host(deps: dict) -> str:
    s = deps.get("settings")
    for attr in ("public_host", "dashboard_url"):
        v = getattr(s, attr, "") if s is not None else ""
        if v:
            return str(v).replace("https://", "").replace("http://", "").rstrip("/").split("/")[0]
    return DEFAULT_HOST


def mobileconfig(host: str, doh_token: str) -> str:
    """An Apple 'DNS over HTTPS' configuration profile pointing every app's DNS at this node, with
    OnDemandRules that keep it on for all interfaces. The ServerURL carries the device's DoH token so the
    node runs the queries as that linked device (the same /dns-query/<token> path the app uses)."""
    server_url = f"https://{host}/dns-query/{doh_token}"
    uid = secrets.token_hex(16)

    def u(i: int) -> str:
        return f"{uid[:8]}-{uid[8:12]}-{uid[12:16]}-{uid[16:20]}-{uid[20:32]}" if i == 0 else \
               f"{uid[8:16]}-{uid[:4]}-{uid[4:8]}-{uid[16:20]}-{uid[20:32]}"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>PayloadContent</key>
  <array>
    <dict>
      <key>DNSSettings</key>
      <dict>
        <key>DNSProtocol</key><string>HTTPS</string>
        <key>ServerURL</key><string>{server_url}</string>
      </dict>
      <key>OnDemandRules</key>
      <array><dict><key>Action</key><string>Connect</string></dict></array>
      <key>PayloadDescription</key><string>Sends DNS to Security Center so scam sites are blocked in every app.</string>
      <key>PayloadDisplayName</key><string>Security Center DNS</string>
      <key>PayloadIdentifier</key><string>com.guardian.securitycenter.dns</string>
      <key>PayloadType</key><string>com.apple.dnsSettings.managed</string>
      <key>PayloadUUID</key><string>{u(0)}</string>
      <key>PayloadVersion</key><integer>1</integer>
    </dict>
  </array>
  <key>PayloadDisplayName</key><string>Security Center</string>
  <key>PayloadDescription</key><string>Protects this iPhone by filtering scam and malware websites.</string>
  <key>PayloadIdentifier</key><string>com.guardian.securitycenter</string>
  <key>PayloadRemovalDisallowed</key><false/>
  <key>PayloadType</key><string>Configuration</string>
  <key>PayloadUUID</key><string>{u(1)}</string>
  <key>PayloadVersion</key><integer>1</integer>
</dict></plist>"""


LANDLINE_GUIDE = {
    "title": "Protect a home landline",
    "intro": "Guardian cannot run on a landline, but you can send its calls through a free Google Voice number "
             "that your phone already screens. Scam calls then get the same warnings as calls to the cell phone.",
    "steps": [
        {"id": "gv_get_number", "text": "On the smartphone, open voice.google.com and get a free Google Voice number."},
        {"id": "gv_forward", "text": "Ask your phone company to forward the landline to that Google Voice number "
                                     "(call them, or use their website; it is usually free)."},
        {"id": "gv_screen", "text": "In Google Voice settings, turn on 'Screen calls' so unknown callers say who they are first."},
        {"id": "gv_app", "text": "Install the Google Voice app on the smartphone. Security Center's connected-apps "
                                 "watch then listens along for scam patterns, the same as a normal call."},
    ],
    "ata_option": {
        "title": "Keep the old phone handset (optional)",
        "text": "If you want to keep using the physical landline handset, an ATA box (about $50, such as an "
                "Obihai/Poly OBi device) plugs the handset into Google Voice over your internet. Set it up once "
                "and the handset rings for Google Voice calls.",
    },
    "checklist": [{"id": "landline_covered", "text": "Landline forwarded to a screened Google Voice number", "done": False}],
}


def landline_guide() -> dict:
    return LANDLINE_GUIDE


def summary(store, household: str) -> dict:
    now = int(time.time())
    links = store.q("SELECT COUNT(*) n FROM ios_profile_links WHERE used=1")[0]["n"]
    return {"reach": {"ios_profiles_installed": links}}


def mount(r, deps: dict):
    store, require_auth, device_auth = deps["store"], deps["require_auth"], deps["device_auth"]
    store.ensure(SCHEMA)
    either = device_or_admin(device_auth, require_auth)
    app = deps.get("app")

    def _mint_doh_token(device: str) -> str:
        """A real linked-device token for the system-wide DoH, so /dns-query/<token> accepts it. Uses the
        node's TokenStore when present (the live app); falls back to a gd_ token in tests without addons."""
        tokens = (getattr(app, "state", None) and getattr(app.state, "addons", None) or {}).get("tokens") if app else None
        if tokens is not None:
            try:
                _, tok = tokens.mint("iPhone (DNS profile)", "phone")
                return tok
            except Exception:  # noqa: BLE001
                log.exception("could not mint iPhone DoH token")
        return "gd_" + secrets.token_urlsafe(32)

    @r.post("/api/f/ios/profile")
    async def ios_profile(device: str = Depends(device_auth)):
        now = int(time.time())
        store.x("DELETE FROM ios_profile_links WHERE created<?", (now - LINK_TTL_S,))       # drop stale links
        token = "iop_" + secrets.token_urlsafe(18)
        doh = _mint_doh_token(device)
        store.x("INSERT INTO ios_profile_links(token,device,doh_token,created,used) VALUES(?,?,?,?,0)",
                (token, device, doh, now))
        return {"url": f"/app/guardian-dns.mobileconfig?t={token}", "expires": LINK_TTL_S, "expires_in": LINK_TTL_S,
                "how": "Open this link on the iPhone in Safari, then Settings will offer to install the profile."}

    @r.get("/app/guardian-dns.mobileconfig")
    async def guardian_dns_profile(t: str = ""):
        now = int(time.time())
        row = store.q("SELECT device, doh_token, created, used FROM ios_profile_links WHERE token=?", (t,))
        if not row:
            raise HTTPException(404, "This profile link is not valid. Make a new one in Security Center.")
        rec = row[0]
        if rec["used"] or now - rec["created"] > LINK_TTL_S:
            raise HTTPException(410, "This profile link has already been used or has expired. Make a new one.")
        store.x("UPDATE ios_profile_links SET used=1 WHERE token=?", (t,))                  # one-time
        xml = mobileconfig(_host(deps), rec["doh_token"])
        return Response(xml, media_type="application/x-apple-aspen-config",
                        headers={"content-disposition": 'attachment; filename="guardian-dns.mobileconfig"',
                                 "cache-control": "no-store"})

    @r.get("/api/f/reach/landline")
    async def reach_landline(_: str | None = Depends(either)):
        return landline_guide()

    # The PWA share target (manifest + POST /app/share) lives in guardian_addons/webapp.py, next to the rest
    # of the web-app surface; this module owns only the iOS DoH profile and the landline guide.
    return None
