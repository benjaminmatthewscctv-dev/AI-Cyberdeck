"""The DNS listener self-probe behind the re-bind watchdog (a listener bound to one address died silently on the
home PC when the LAN adapter blipped, leaving the house without its second resolver)."""
import asyncio
import socket

from guardian.dns_server import _probe_query, probe_listener


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_probe_query_is_a_minimal_a_query():
    q = _probe_query()
    assert q[2:4] == b"\x01\x00"                 # standard query, recursion desired
    assert q[4:6] == b"\x00\x01"                 # one question
    assert q.endswith(b"\x00\x01\x00\x01")       # QTYPE A, QCLASS IN


def test_probe_distinguishes_a_live_listener_from_a_dead_one():
    async def run():
        loop = asyncio.get_running_loop()
        port = _free_port()

        class Echo(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def datagram_received(self, data, addr):      # answer with the same id, response flag set
                self.transport.sendto(data[:2] + b"\x81\x80" + data[4:], addr)

        transport, _ = await loop.create_datagram_endpoint(Echo, local_addr=("127.0.0.1", port))
        try:
            assert await probe_listener("127.0.0.1", port, timeout=2.0) is True
        finally:
            transport.close()
        assert await probe_listener("127.0.0.1", _free_port(), timeout=0.5) is False   # nothing listening there

    asyncio.run(run())
