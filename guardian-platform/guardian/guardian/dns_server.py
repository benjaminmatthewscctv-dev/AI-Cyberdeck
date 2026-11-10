"""Filtering DNS resolver (UDP + TCP). Forwards clean lookups to your upstream resolvers."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import struct

from dnslib import AAAA, QTYPE, RCODE, RR, A, DNSRecord

from . import domains

log = logging.getLogger("guardian.dns")

EVALUATED_TYPES = {QTYPE.A, QTYPE.AAAA, QTYPE.HTTPS, QTYPE.SVCB, QTYPE.CNAME}

# Browsers ask for this name before switching to their own encrypted DNS; "no such name" is the documented
# way for a network to say "use my resolver", and it only affects the browser's automatic setting.
CANARY = {"use-application-dns.net"}
# Encrypted-DNS services a device could use to skip the filter. Refused only with BLOCK_DNS_BYPASS=1: a phone
# whose Private DNS is set to one of these by hand loses name resolution at home until that is set back to
# Automatic. This stops lookups by name, not a device that already has the service's IP address.
DOH_HOSTS = {
    "dns.google", "dns.google.com", "cloudflare-dns.com", "mozilla.cloudflare-dns.com", "one.one.one.one", "1dot1dot1dot1.cloudflare-dns.com",
    "dns.quad9.net", "dns9.quad9.net", "dns10.quad9.net", "dns11.quad9.net", "doh.opendns.com", "dns.adguard-dns.com", "dns.adguard.com",
    "dns.nextdns.io", "doh.cleanbrowsing.org", "dns.cloudflare.com", "chrome.cloudflare-dns.com", "doh.dns.sb", "dns.alidns.com", "doh.pub",
}
BLOCK_TTL = 60
SPLIT_TTL = 60
SPLIT_TUNNEL_NET = ipaddress.ip_network("10.66.66.0/24")    # Guardian's own WireGuard tunnel (guardian_features/tunnel.py)
SPLIT_TUNNEL_IP = "10.66.66.1"
UPSTREAM_TRIES = (0.8, 1.2)       # seconds per UDP round; then TCP as a last resort


class _UpstreamProtocol(asyncio.DatagramProtocol):
    def __init__(self, fut: asyncio.Future, query_id: int):
        self.fut, self.query_id = fut, query_id

    def datagram_received(self, data, addr):
        if not self.fut.done() and len(data) >= 2 and struct.unpack("!H", data[:2])[0] == self.query_id:
            self.fut.set_result(data)

    def error_received(self, exc):
        if not self.fut.done():
            self.fut.set_exception(exc)


async def udp_query(data: bytes, host: str, port: int, timeout: float) -> bytes:
    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    query_id = struct.unpack("!H", data[:2])[0]
    transport, _ = await loop.create_datagram_endpoint(lambda: _UpstreamProtocol(fut, query_id),
                                                       remote_addr=(host, port))
    try:
        transport.sendto(data)
        return await asyncio.wait_for(fut, timeout)
    finally:
        transport.close()


async def tcp_query(data: bytes, host: str, port: int, timeout: float) -> bytes:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        writer.write(struct.pack("!H", len(data)) + data)
        await writer.drain()
        length = struct.unpack("!H", await asyncio.wait_for(reader.readexactly(2), timeout))[0]
        return await asyncio.wait_for(reader.readexactly(length), timeout)
    finally:
        writer.close()


class DNSHandler:
    _CONNECTED_NETS = (
        ipaddress.ip_network("10.66.66.0/24"),
        ipaddress.ip_network("10.8.0.0/24"),
        ipaddress.ip_network("100.64.0.0/10"),
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("::1/128"),
    )

    def __init__(self, settings, detector, registry, db):
        self.s, self.detector, self.registry, self.db = settings, detector, registry, db
        self.query_count = 0
        import os
        self.shadow = os.environ.get("SHADOW", "0").strip().lower() in ("1", "true", "yes", "on")    # shadow mode never refuses
        # Connected-device-only filtering: when enabled, only enrolled/connected Guardian devices have DNS filtered;
        # any unlinked LAN device that still queries this IP is forwarded straight through without filtering.
        self.connected_only = os.environ.get("CONNECTED_ONLY_DNS", "0").strip().lower() in ("1", "true", "yes", "on")
        # Home-devices hooks (guardian_features.devices), both optional and never allowed to break a lookup:
        #   is_quarantined(client_ip) -> bool   a paused device gets NXDOMAIN for everything
        #   on_query(client_ip, registered_domain)   cheap bookkeeping call once the decision is made
        self.is_quarantined = None
        self.on_query = None
        self.open_count = 0          # lookups passed through for devices left open (OPEN_CLIENT_IPS), since start
        # Split-horizon (Part 9 P1): split_name() -> the home's own HTTPS name ("<sub>.duckdns.org") while Guardian
        # holds a certificate for it, else None (guardian_features.certs.CertManager.split_name; main.py sets it)
        self.split_name = None

    def split_answer(self, host: str, client_ip: str) -> str | None:
        """The address to answer for the home's HTTPS name (and any name under it), or None to resolve normally:
        a phone in Guardian's tunnel (10.66.66.0/24) gets 10.66.66.1, a home-network client (LAN_SUBNETS) gets the
        PC's address on that network (the first DNS_BIND inside it). Everyone else gets the public answer."""
        fn = self.split_name
        if fn is None:
            return None
        try:
            name = fn()
        except Exception:  # noqa: BLE001 - the hook must never break a lookup
            return None
        name = (name or "").rstrip(".").lower()
        if not name or not (host == name or host.endswith("." + name)):
            return None
        try:
            addr = ipaddress.ip_address(client_ip.split("%")[0])
        except ValueError:
            return None
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        if addr in SPLIT_TUNNEL_NET:
            return SPLIT_TUNNEL_IP
        for raw in str(getattr(self.s, "lan_subnets", "") or "").split(","):
            try:
                net = ipaddress.ip_network(raw.strip(), strict=False)
            except ValueError:
                continue
            if addr.version != net.version or addr not in net:
                continue
            for b in list(getattr(self.s, "dns_binds", None) or []) + [str(getattr(self.s, "dns_bind", "") or "")]:
                try:
                    if ipaddress.ip_address(b.strip()) in net:
                        return b.strip()
                except ValueError:
                    continue
        return None

    def split_reply(self, req: DNSRecord, ip: str) -> bytes | None:
        """A for the local address; AAAA / HTTPS / SVCB empty (so nothing points the client at the public side);
        other types (TXT, CAA, ...) resolve normally (None)."""
        qtype = req.q.qtype
        if qtype not in (QTYPE.A, QTYPE.AAAA, QTYPE.HTTPS, QTYPE.SVCB):
            return None
        reply = req.reply()
        if qtype == QTYPE.A:
            reply.add_answer(RR(req.q.qname, QTYPE.A, rdata=A(ip), ttl=SPLIT_TTL))
        return reply.pack()

    def _is_connected_client(self, ip: str, device) -> bool:
        if device is not None:
            return True
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
            if getattr(addr, "ipv4_mapped", None):
                addr = addr.ipv4_mapped
            if any(addr in net for net in self._CONNECTED_NETS):
                return True
        except ValueError:
            pass
        return False

    def _client_allowed(self, ip: str) -> bool:
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        return any(addr in net for net in self.s.allowed_client_nets)

    def _client_open(self, ip: str) -> bool:
        """A device the admin left open (OPEN_CLIENT_IPS): its lookups go straight to the upstream resolvers.
        Nothing is checked, blocked, paused or recorded for it. A phone linked by token is never "open" this way:
        the list is about addresses on the home network."""
        nets = getattr(self.s, "open_client_nets", None)
        if not nets:
            return False
        try:
            addr = ipaddress.ip_address(ip.split("%")[0])
        except ValueError:
            return False
        if getattr(addr, "ipv4_mapped", None):
            addr = addr.ipv4_mapped
        return any(addr.version == net.version and addr in net for net in nets)

    def blocked_reply(self, req: DNSRecord) -> bytes:
        reply = req.reply()
        name, qtype = req.q.qname, req.q.qtype
        if qtype == QTYPE.A:
            reply.add_answer(RR(name, QTYPE.A, rdata=A(self.s.block_ipv4), ttl=BLOCK_TTL))
        elif qtype == QTYPE.AAAA:
            reply.add_answer(RR(name, QTYPE.AAAA, rdata=AAAA(self.s.block_ipv6), ttl=BLOCK_TTL))
        # other types: empty NOERROR answer
        return reply.pack()

    async def _race(self, data: bytes, timeout: float) -> bytes | None:
        """The same query to every upstream at once; the first answer wins and the rest are cancelled."""
        tasks = [asyncio.ensure_future(udp_query(data, host, port, timeout)) for host, port in self.s.upstream_dns]
        try:
            for fut in asyncio.as_completed(tasks):
                try:
                    return await fut
                except (OSError, asyncio.TimeoutError) as exc:
                    log.debug("Upstream failed: %s", exc)
            return None
        finally:
            for task in tasks:
                task.cancel()

    async def forward(self, data: bytes, over_tcp: bool) -> bytes | None:
        # UDP: on a lossy link (a node on weak Wi-Fi) one dropped packet must not become a failed lookup, so ask
        # all upstreams together and resend quickly instead of waiting out one upstream before trying the next.
        if not over_tcp:
            for timeout in UPSTREAM_TRIES:
                answer = await self._race(data, timeout)
                if answer is not None:
                    return answer
        for host, port in self.s.upstream_dns:
            try:
                return await tcp_query(data, host, port, 3.0 if over_tcp else 1.5)
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError) as exc:
                log.debug("Upstream %s:%s failed: %s", host, port, exc)
        return None

    async def handle(self, data: bytes, client_ip: str, over_tcp: bool = False, device=None) -> bytes | None:
        """device: pass an already-authenticated device (DNS-over-HTTPS with a device token) to skip the
        client-network check; otherwise the client IP must be in ALLOWED_CLIENT_NETS."""
        try:
            req = DNSRecord.parse(data)
        except Exception:
            return None
        if device is None and not self._client_allowed(client_ip):
            reply = req.reply()
            reply.header.rcode = RCODE.REFUSED
            return reply.pack()
        if not req.questions:
            return None
        open_client = device is None and self._client_open(client_ip)
        quarantined = None if open_client else self.is_quarantined
        if quarantined is not None:
            try:
                paused = bool(quarantined(client_ip))
            except Exception:  # noqa: BLE001 - the hook must never break a lookup
                paused = False
            if paused:
                reply = req.reply()
                reply.header.rcode = RCODE.NXDOMAIN
                return reply.pack()
        self.query_count += 1

        qname = str(req.q.qname)
        host = qname.rstrip(".").lower()
        local = self.split_answer(host, client_ip)      # the home's own HTTPS name: answered here, never filtered
        if local:
            answer = self.split_reply(req, local)
            if answer is not None:
                return answer
        if open_client:                                  # left open on purpose: no block lists, no detector, no log
            self.open_count += 1
            answer = await self.forward(data, over_tcp)
            if answer is None:
                reply = req.reply()
                reply.header.rcode = RCODE.SERVFAIL
                return reply.pack()
            return answer
        device = device or self.registry.for_ip(client_ip)
        if self.connected_only and not self._is_connected_client(client_ip, device):
            answer = await self.forward(data, over_tcp)
            if answer is None:
                reply = req.reply()
                reply.header.rcode = RCODE.SERVFAIL
                return reply.pack()
            return answer
        if not self.shadow and (host in CANARY or (getattr(self.s, "block_dns_bypass", False) and host in DOH_HOSTS)):
            reply = req.reply()
            reply.header.rcode = RCODE.NXDOMAIN
            return reply.pack()
        # household block lists (ads, adult): a choice, so they apply in shadow mode too; an allow override wins
        cats = getattr(self, "categories", None)
        if cats is not None and req.q.qtype in EVALUATED_TYPES:
            cat = cats.match(host)
            if cat and self.db.override_for(domains.parents(host, domains.registered_domain(host) or host), getattr(device, "id", None)) != "allow":
                cats.count(cat)
                return self.blocked_reply(req)
        decision = None
        if req.q.qtype in EVALUATED_TYPES:
            try:
                decision = await asyncio.wait_for(self.detector.decide(qname, device), timeout=1.8)
            except Exception:  # noqa: BLE001 - fail-open so a slow/crashed detector never stalls internet access
                log.debug("DNS detector fail-open for %s", qname, exc_info=True)
                decision = None
            hook = self.on_query
            if hook is not None:
                try:
                    hook(client_ip, domains.registered_domain(host) or host)
                except Exception:  # noqa: BLE001 - bookkeeping only; the answer goes out regardless
                    log.debug("on_query hook failed", exc_info=True)
        else:
            # Still honour a known block for odd record types (TXT, MX...) without a fresh check
            cached = self.detector._cache_get(qname.rstrip(".").lower())
            if cached and self.detector.action_for(cached, device) != "allow":
                return self.blocked_reply(req)
        if decision and decision.action != "allow":
            return self.blocked_reply(req)

        answer = await self.forward(data, over_tcp)
        if answer is None:
            reply = req.reply()
            reply.header.rcode = RCODE.SERVFAIL
            return reply.pack()
        return answer

    def flush_stats(self) -> None:
        q, self.query_count = self.query_count, 0
        s, self.detector.stopped_count = self.detector.stopped_count, 0
        self.db.add_stats(q, s)


class _UDPServer(asyncio.DatagramProtocol):
    def __init__(self, handler: DNSHandler):
        self.handler = handler
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        asyncio.get_running_loop().create_task(self._respond(data, addr))

    async def _respond(self, data, addr):
        try:
            answer = await self.handler.handle(data, addr[0])
        except Exception:
            log.exception("DNS handler error")
            return
        if answer:
            self.transport.sendto(answer, addr)


async def _tcp_client(handler: DNSHandler, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    peername = writer.get_extra_info("peername")
    peer = peername[0] if peername else "0.0.0.0"
    try:
        while True:
            length = struct.unpack("!H", await asyncio.wait_for(reader.readexactly(2), 10))[0]
            data = await asyncio.wait_for(reader.readexactly(length), 10)
            answer = await handler.handle(data, peer, over_tcp=True)
            if answer:
                writer.write(struct.pack("!H", len(answer)) + answer)
                await writer.drain()
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
        pass
    finally:
        writer.close()


PROBE_EVERY_S = 30          # each listener checks itself this often
PROBE_TIMEOUT_S = 2.0


PROBE_STRIKES = 2           # consecutive failed probes before a re-bind (filters a transient upstream hiccup)


def _probe_query() -> bytes:
    """A minimal A query for the canary name (answered locally outside shadow mode, forwarded in it)."""
    q = struct.pack("!HHHHHH", 0x4753, 0x0100, 1, 0, 0, 0)
    for part in next(iter(CANARY)).strip(".").split("."):
        q += bytes([len(part)]) + part.encode()
    return q + b"\0" + struct.pack("!HH", 1, 1)


async def probe_listener(bind: str, port: int, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Send one query to our own listener and wait for any reply."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future = loop.create_future()

    class _Probe(asyncio.DatagramProtocol):
        def datagram_received(self, data, addr):
            if not fut.done():
                fut.set_result(True)

        def error_received(self, exc):
            if not fut.done():
                fut.set_result(False)

    try:
        transport, _ = await loop.create_datagram_endpoint(_Probe, remote_addr=(bind, port))
    except OSError:
        return False
    try:
        transport.sendto(_probe_query())
        return await asyncio.wait_for(fut, timeout)
    except (asyncio.TimeoutError, OSError):
        return False
    finally:
        transport.close()


async def start_dns(handler: DNSHandler, bind: str, port: int):
    loop = asyncio.get_running_loop()
    udp, _ = await loop.create_datagram_endpoint(lambda: _UDPServer(handler), local_addr=(bind, port))
    tcp = await asyncio.start_server(lambda r, w: _tcp_client(handler, r, w), bind, port)
    log.info("DNS listening on %s:%d (UDP+TCP)", bind, port)
    live = {"udp": udp, "tcp": tcp}
    # which listeners are answering right now, for the protection certificate (assurance C1): True after a bind
    # or a passed probe, False while a listener is missing probes or cannot be bound again
    listeners = handler.__dict__.setdefault("listeners", {})
    listeners[f"{bind}:{port}"] = True

    async def rebind():
        """A listener bound to one address dies silently when that interface drops and comes back (the home
        PC's LAN address did exactly that, leaving the house without its second resolver): close what is left
        and bind again. Raises OSError while the address itself is gone; the caller just tries again later."""
        for name in ("udp", "tcp"):
            try:
                live[name].close()
            except Exception:  # noqa: BLE001 - a dead transport may refuse; nothing to keep
                pass
        live["udp"], _ = await loop.create_datagram_endpoint(lambda: _UDPServer(handler), local_addr=(bind, port))
        live["tcp"] = await asyncio.start_server(lambda r, w: _tcp_client(handler, r, w), bind, port)
        log.warning("DNS listener on %s:%d had stopped answering; bound again", bind, port)

    async def background():
        tick, strikes = 0, 0
        while True:
            await asyncio.sleep(15)
            handler.flush_stats()
            tick += 1
            if tick % (PROBE_EVERY_S // 15):
                continue
            if await probe_listener(bind, port):
                strikes = 0
                listeners[f"{bind}:{port}"] = True
                continue
            strikes += 1
            listeners[f"{bind}:{port}"] = strikes < PROBE_STRIKES
            if strikes < PROBE_STRIKES:
                continue
            try:
                await rebind()
                strikes = 0
                listeners[f"{bind}:{port}"] = True
            except OSError as exc:
                log.warning("DNS listener on %s:%d is not answering and cannot bind yet: %s", bind, port, exc)

    stats_task = asyncio.create_task(background())
    return udp, tcp, stats_task
