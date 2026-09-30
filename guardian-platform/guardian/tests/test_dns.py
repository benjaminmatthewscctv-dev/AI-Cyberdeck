import asyncio
from pathlib import Path

import httpx
from dnslib import QTYPE, RR, A, DNSRecord

from guardian import content
from guardian.config import Settings
from guardian.db import DB
from guardian.dns_server import DNSHandler, start_dns, udp_query
from guardian.feeds import FeedStore
from guardian.llm import LLMJudge
from guardian.pipeline import Detector, DeviceRegistry


class FakeUpstream(asyncio.DatagramProtocol):
    def connection_made(self, t):
        self.t = t

    def datagram_received(self, data, addr):
        req = DNSRecord.parse(data)
        reply = req.reply()
        reply.add_answer(RR(req.q.qname, QTYPE.A, rdata=A("93.184.216.34"), ttl=60))
        self.t.sendto(reply.pack(), addr)


class NoNotify:
    async def hold(self, *a):
        pass


async def test_end_to_end_dns(tmp_path, monkeypatch):
    loop = asyncio.get_running_loop()
    up, _ = await loop.create_datagram_endpoint(FakeUpstream, local_addr=("127.0.0.1", 0))
    up_port = up.get_extra_info("sockname")[1]

    async def fake_inspect(client, host, timeout):
        return content.ContentResult()

    async def no_age(*a, **k):
        return None

    monkeypatch.setattr(content, "inspect", fake_inspect)
    monkeypatch.setattr("guardian.pipeline.domain_age_days", no_age)

    s = Settings(data_dir=Path(tmp_path), offline=True, upstream_dns=[("127.0.0.1", up_port)])
    db = DB(":memory:")
    client = httpx.AsyncClient()
    det = Detector(s, db, FeedStore(s), NoNotify(), client, client, LLMJudge(s, client))
    handler = DNSHandler(s, det, DeviceRegistry(db, s), db)
    udp, tcp, stats = await start_dns(handler, "127.0.0.1", 0)
    port = udp.get_extra_info("sockname")[1]
    try:
        ok = DNSRecord.parse(await udp_query(DNSRecord.question("google.com").pack(), "127.0.0.1", port, 2))
        assert str(ok.rr[0].rdata) == "93.184.216.34"

        bad = DNSRecord.parse(await udp_query(
            DNSRecord.question("windows-defender-call-now.live").pack(), "127.0.0.1", port, 3))
        assert str(bad.rr[0].rdata) == "0.0.0.0"

        aaaa = DNSRecord.parse(await udp_query(
            DNSRecord.question("windows-defender-call-now.live", "AAAA").pack(), "127.0.0.1", port, 3))
        assert str(aaaa.rr[0].rdata) == "::"
        assert handler.query_count == 3
    finally:
        stats.cancel()
        udp.close()
        tcp.close()
        up.close()


async def test_refuses_public_clients(tmp_path):
    s = Settings(data_dir=Path(tmp_path), offline=True)
    db = DB(":memory:")
    handler = DNSHandler(s, None, DeviceRegistry(db, s), db)
    reply = DNSRecord.parse(await handler.handle(DNSRecord.question("example.com").pack(), "8.8.8.8"))
    assert reply.header.rcode == 5  # REFUSED - never be an open resolver
