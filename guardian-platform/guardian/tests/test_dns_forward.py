"""Upstream forwarding on a lossy link: all upstreams at once, fast retry, TCP last."""
import asyncio
import time

from guardian import dns_server
from guardian.config import Settings
from guardian.dns_server import DNSHandler


def _handler():
    s = Settings(offline=True)
    s.upstream_dns = [("1.1.1.1", 53), ("9.9.9.9", 53)]
    return DNSHandler(s, None, None, None)


def test_first_answer_wins_and_a_dead_upstream_costs_nothing(monkeypatch):
    calls = []

    async def udp(data, host, port, timeout):
        calls.append((host, timeout))
        if host == "1.1.1.1":
            await asyncio.sleep(timeout)
            raise asyncio.TimeoutError
        await asyncio.sleep(0.01)
        return b"answer-from-" + host.encode()

    monkeypatch.setattr(dns_server, "udp_query", udp)
    t = time.time()
    assert asyncio.run(_handler().forward(b"q", False)) == b"answer-from-9.9.9.9"
    assert time.time() - t < 0.5 and {h for h, _ in calls} == {"1.1.1.1", "9.9.9.9"}


def test_lost_packets_are_retried_then_tcp(monkeypatch):
    rounds, tcp = [], []

    async def udp(data, host, port, timeout):
        rounds.append(timeout)
        raise asyncio.TimeoutError

    async def tcpq(data, host, port, timeout):
        tcp.append(host)
        return b"tcp-answer"

    monkeypatch.setattr(dns_server, "udp_query", udp)
    monkeypatch.setattr(dns_server, "tcp_query", tcpq)
    assert asyncio.run(_handler().forward(b"q", False)) == b"tcp-answer"
    assert sorted(rounds) == sorted(list(dns_server.UPSTREAM_TRIES) * 2) and tcp == ["1.1.1.1"]


def test_second_round_recovers_a_dropped_packet(monkeypatch):
    seen = []

    async def udp(data, host, port, timeout):
        seen.append(timeout)
        if timeout == dns_server.UPSTREAM_TRIES[0]:
            raise asyncio.TimeoutError
        return b"ok"

    monkeypatch.setattr(dns_server, "udp_query", udp)
    assert asyncio.run(_handler().forward(b"q", False)) == b"ok"


def test_everything_down_is_none(monkeypatch):
    async def fail(*a):
        raise OSError("unreachable")

    monkeypatch.setattr(dns_server, "udp_query", fail)
    monkeypatch.setattr(dns_server, "tcp_query", fail)
    assert asyncio.run(_handler().forward(b"q", False)) is None
    assert asyncio.run(_handler().forward(b"q", True)) is None
