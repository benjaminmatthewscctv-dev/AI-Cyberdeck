"""Entry point: python -m guardian.main"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
import time

import httpx
import uvicorn

from .api import Context, create_app
from .config import load_settings
from .backup import backup_db
from .db import DB
from .dns_server import DNSHandler, start_dns
from .feeds import FeedStore
from .llm import LLMJudge
from .notify import Notifier
from .pipeline import Detector, DeviceRegistry
from .wireguard import WireGuardManager


async def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # would otherwise log every looked-up domain
    log = logging.getLogger("guardian")
    s = load_settings()
    db = DB(s.data_dir / "guardian.db")
    db.verdict_purge_expired()

    # Two HTTP clients: one for trusted APIs, one isolated client for fetching suspect pages.
    api_client = httpx.AsyncClient(headers={"User-Agent": "Guardian/0.1"})
    scan_client = httpx.AsyncClient(verify=False, cookies=None, limits=httpx.Limits(max_connections=20))

    feeds = FeedStore(s, api_client)
    feeds.load_local()
    notifier = Notifier(s, api_client)
    judge = LLMJudge(s, api_client)
    registry = DeviceRegistry(db, s)
    detector = Detector(s, db, feeds, notifier, api_client, scan_client, judge)
    await detector.start()
    asyncio.create_task(feeds.refresh_loop(on_refresh=detector.feeds_changed))

    wg = WireGuardManager(s, db)
    await wg.setup()

    handler = DNSHandler(s, detector, registry, db)
    bound, pending = 0, []
    for bind in (s.dns_binds or [s.dns_bind]):    # several addresses when something else owns 0.0.0.0:53 (Windows ICS)
        try:
            await start_dns(handler, bind, s.dns_port)
            bound += 1
        except OSError as exc:
            # an address that is not up yet (at boot the LAN or Tailscale may come up after us; a DHCP lease
            # changed): keep serving the others and keep trying this one; exit only if nothing could bind at all,
            # so systemd/Task Scheduler restarts us
            log.warning("DNS bind %s:%d failed: %s (will keep trying)", bind, s.dns_port, exc)
            pending.append(bind)
    if not bound:
        raise SystemExit("no DNS address could be bound")

    async def bind_later(addrs: list[str]) -> None:
        """Bind the addresses that were not up at start, every 30 s until each one is (since 2026-10-13 this PC
        is the house's only resolver: a LAN address missed at boot must not stay silent until someone restarts)."""
        while addrs:
            await asyncio.sleep(30)
            for bind in list(addrs):
                try:
                    await start_dns(handler, bind, s.dns_port)
                    addrs.remove(bind)
                    log.info("DNS bind %s:%d succeeded on retry", bind, s.dns_port)
                except OSError as exc:
                    log.debug("DNS bind %s:%d still failing: %s", bind, s.dns_port, exc)

    if pending:
        asyncio.create_task(bind_later(pending))

    log.info("AI review: %s", f"{s.llm_provider} / {s.llm_model}" if judge.enabled else "off")
    log.info("Alerts: %s", "on" if notifier.enabled else "off (set NTFY_URL)")
    log.info("Security Center on http://%s:%d", s.api_bind, s.api_port)
    if s.testing_phase:   # [TESTING-PHASE]
        log.warning("TESTING PHASE: Tailscale clients, http:// peers and phone links are allowed. "
                    "Not for production; see tools/testing_phase.py")

    app = create_app(Context(s, db, detector, registry, wg, feeds, notifier))
    app.state.dns_handler = handler            # DoH answers through the same handler, same client rules
    handler.categories = getattr(app.state, "categories", None)
    lan = getattr(app.state, "lan_watch", None)      # guardian_features.devices: quarantine + per-device bookkeeping
    if lan is not None:
        handler.is_quarantined, handler.on_query = lan.is_quarantined, lan.record
    trusted = os.environ.get("TRUSTED_PROXIES", "127.0.0.1")
    server = uvicorn.Server(uvicorn.Config(app, host=s.api_bind, port=s.api_port, log_level="warning",
                                           proxy_headers=True, forwarded_allow_ips=trusted))

    async def housekeeping():
        while True:
            await asyncio.sleep(3600)
            try:
                backup_db(db.conn, s.data_dir / "backups")
                db.verdict_purge_expired()
                db.run("DELETE FROM overrides WHERE expires_at IS NOT NULL AND expires_at<?", (time.time() - 86400,))
            except Exception:
                log.exception("housekeeping failed")
    try:
        backup_db(db.conn, s.data_dir / "backups")
    except Exception:
        log.exception("database copy failed")
    asyncio.create_task(housekeeping())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, lambda: setattr(server, "should_exit", True))
        except NotImplementedError:
            pass
    await server.serve()
    handler.flush_stats()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
