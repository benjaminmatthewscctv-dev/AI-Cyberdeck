"""Runtime configuration, read from environment variables (see .env.example)."""
from __future__ import annotations

import ipaddress
import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger("guardian.config")

PRIVATE_NETS = (
    "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,"
    "127.0.0.0/8,::1/128,fc00::/7,fe80::/10"
)
# [TESTING-PHASE] The Tailscale range. During the testing phase the deck (Pi 5) and the home PC run over
# Tailscale from remote networks, so tailnet clients count as "inside the house". Production packaging
# drops this: remote devices come in through WireGuard or DNS-over-HTTPS with a device token instead.
TAILSCALE_NET = "100.64.0.0/10"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


def _bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int(name: str, default: int) -> int:
    value = _env(name)
    return int(value) if value is not None else default


def _float(name: str, default: float) -> float:
    value = _env(name)
    return float(value) if value is not None else default


def parse_upstreams(raw: str) -> list[tuple[str, int]]:
    """Accepts '1.1.1.1, 9.9.9.9:53, [2606:4700::1111]:53'."""
    out: list[tuple[str, int]] = []
    for item in (p.strip() for p in raw.split(",")):
        if not item:
            continue
        if item.startswith("["):
            host, _, port = item[1:].partition("]")
            out.append((host, int(port.lstrip(":") or 53)))
        elif item.count(":") == 1:
            host, port = item.split(":")
            out.append((host, int(port)))
        else:
            out.append((item, 53))
    return out


def parse_nets(raw: str) -> list[ipaddress._BaseNetwork]:
    return [ipaddress.ip_network(p.strip(), strict=False) for p in raw.split(",") if p.strip()]


OPEN_MAX_ENTRIES = 16
OPEN_MIN_PREFIX = {4: 28, 6: 124}          # at most 16 addresses per entry: single devices, never a whole network


def parse_open_clients(raw: str) -> list[ipaddress._BaseNetwork]:
    """OPEN_CLIENT_IPS: devices the admin left open (dns_server: nothing filtered, paused or recorded for them).
    Single addresses or tiny ranges only. Raises ValueError with a plain reason; the caller decides what a bad
    value means (Quick setup refuses it; at start-up it is ignored, so a typo never switches filtering off)."""
    out: list[ipaddress._BaseNetwork] = []
    for part in (raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            net = ipaddress.ip_network(part, strict=False)
        except ValueError:
            raise ValueError(f"\"{part}\" is not an IP address. Write addresses like 192.168.1.50, separated by commas.")
        if net.prefixlen < OPEN_MIN_PREFIX[net.version]:
            raise ValueError(f"\"{part}\" covers too many devices. List single addresses (at most 16 in one range).")
        if net.is_loopback or net.is_unspecified or net.is_multicast:
            raise ValueError(f"\"{part}\" is not a device on your network.")
        out.append(net)
    if len(out) > OPEN_MAX_ENTRIES:
        raise ValueError(f"At most {OPEN_MAX_ENTRIES} devices can be left open.")
    return out


@dataclass
class Settings:
    data_dir: Path = Path("/data")

    # DNS
    dns_bind: str = "0.0.0.0"                 # first of dns_binds; DNS_BIND accepts a comma-separated list
    dns_binds: list[str] = field(default_factory=lambda: ["0.0.0.0"])
    dns_port: int = 53
    upstream_dns: list[tuple[str, int]] = field(default_factory=lambda: [("1.1.1.1", 53), ("9.9.9.9", 53)])
    block_ipv4: str = "0.0.0.0"
    block_ipv6: str = "::"
    allowed_client_nets: list = field(default_factory=lambda: parse_nets(PRIVATE_NETS))

    # Dashboard / API
    api_bind: str = "0.0.0.0"
    api_port: int = 8080
    admin_password: str = ""
    session_secret: str = ""
    dashboard_url: str = ""
    show_all_blocked_domains: bool = False

    # WireGuard remote access
    wg_enabled: bool = True
    wg_interface: str = "wg0"
    wg_port: int = 51820
    wg_subnet: str = "10.8.0.0/24"
    public_host: str = ""
    lan_subnets: str = "192.168.1.0/24"
    wg_mtu: int = 1420

    # Detection
    block_threshold: int = 70
    strict_threshold: int = 50
    deep_check_threshold: int = 25
    deep_check_budget_s: float = 2.5
    fail_closed: bool = False
    default_device_mode: str = "standard"
    tranco_top_n: int = 100_000
    feeds_refresh_hours: float = 6.0
    offline: bool = False
    block_dns_bypass: bool = False       # refuse lookups of public encrypted-DNS services (see dns_server.DOH_HOSTS)
    # OPEN_CLIENT_IPS: devices left open on purpose; their lookups are passed straight through (parse_open_clients)
    open_client_nets: list = field(default_factory=list)

    # LLM adjudication (optional)
    llm_provider: str = "none"  # none | openai | anthropic
    llm_base_url: str = "http://host.docker.internal:11434/v1"
    llm_model: str = ""
    llm_api_key: str = ""
    llm_timeout_s: float = 6.0   # a CPU model (the Pi 5) needs 30-60 s; a GPU model answers in ~1 s

    # Push notifications (ntfy)
    ntfy_url: str = ""
    ntfy_token: str = ""

    # [TESTING-PHASE] One switch for the off-site allowances (TESTING_PHASE=1): Tailscale clients on the
    # resolver, http:// peers and app links, and a banner in the admin panel. Off by default; the
    # packaging check (tools/testing_phase.py --check) refuses to ship with it on.
    testing_phase: bool = False

    @property
    def wg_server_ip(self) -> str:
        net = ipaddress.ip_network(self.wg_subnet, strict=False)
        return str(next(net.hosts()))


def _persisted_secret(path: Path, factory) -> str:
    if path.exists():
        return path.read_text().strip()
    value = factory()
    path.write_text(value)
    path.chmod(0o600)
    return value


def load_settings() -> Settings:
    s = Settings()
    s.data_dir = Path(_env("DATA_DIR", "/data"))
    s.data_dir.mkdir(parents=True, exist_ok=True)

    s.dns_binds = [b.strip() for b in _env("DNS_BIND", s.dns_bind).split(",") if b.strip()] or ["0.0.0.0"]
    s.dns_bind = s.dns_binds[0]
    s.dns_port = _int("DNS_PORT", s.dns_port)
    s.upstream_dns = parse_upstreams(_env("UPSTREAM_DNS", "1.1.1.1,9.9.9.9"))
    s.block_ipv4 = _env("BLOCK_IPV4", s.block_ipv4)
    s.block_ipv6 = _env("BLOCK_IPV6", s.block_ipv6)
    s.testing_phase = _bool("TESTING_PHASE", False)
    s.allowed_client_nets = parse_nets(_env("ALLOWED_CLIENT_NETS", PRIVATE_NETS))
    if s.testing_phase:   # [TESTING-PHASE] tailnet devices may use the resolver directly
        s.allowed_client_nets = s.allowed_client_nets + parse_nets(TAILSCALE_NET)

    s.api_bind = _env("API_BIND", s.api_bind)
    s.api_port = _int("API_PORT", s.api_port)
    s.dashboard_url = _env("DASHBOARD_URL", "")
    s.show_all_blocked_domains = _bool("SHOW_ALL_BLOCKED_DOMAINS", False)

    s.wg_enabled = _bool("WG_ENABLED", True)
    s.wg_interface = _env("WG_INTERFACE", s.wg_interface)
    s.wg_port = _int("WG_PORT", s.wg_port)
    s.wg_subnet = _env("WG_SUBNET", s.wg_subnet)
    s.public_host = _env("PUBLIC_HOST", "")
    s.lan_subnets = _env("LAN_SUBNETS", s.lan_subnets)
    s.wg_mtu = _int("WG_MTU", s.wg_mtu)

    s.block_threshold = _int("BLOCK_THRESHOLD", s.block_threshold)
    s.strict_threshold = _int("STRICT_THRESHOLD", s.strict_threshold)
    s.deep_check_threshold = _int("DEEP_CHECK_THRESHOLD", s.deep_check_threshold)
    s.deep_check_budget_s = _float("DEEP_CHECK_BUDGET_SECONDS", s.deep_check_budget_s)
    s.fail_closed = _bool("FAIL_CLOSED", False)
    s.default_device_mode = _env("DEFAULT_DEVICE_MODE", s.default_device_mode)
    s.tranco_top_n = _int("TRANCO_TOP_N", s.tranco_top_n)
    s.feeds_refresh_hours = _float("FEEDS_REFRESH_HOURS", s.feeds_refresh_hours)
    s.offline = _bool("OFFLINE", False)
    s.block_dns_bypass = _bool("BLOCK_DNS_BYPASS", False)
    try:
        s.open_client_nets = parse_open_clients(_env("OPEN_CLIENT_IPS", ""))
    except ValueError as exc:                # fail safe: a bad list leaves every device filtered
        import logging
        logging.getLogger("guardian.config").warning("OPEN_CLIENT_IPS ignored: %s", exc)
        s.open_client_nets = []

    s.llm_provider = _env("LLM_PROVIDER", "none").lower()
    s.llm_base_url = _env("LLM_BASE_URL", s.llm_base_url).rstrip("/")
    s.llm_model = _env("LLM_MODEL", "")
    s.llm_api_key = _env("LLM_API_KEY", "")
    s.llm_timeout_s = _float("LLM_TIMEOUT_SECONDS", s.llm_timeout_s)
    if s.llm_provider == "anthropic" and not s.llm_model:
        s.llm_model = "claude-haiku-4-5-20251001"

    s.ntfy_url = _env("NTFY_URL", "")
    s.ntfy_token = _env("NTFY_TOKEN", "")

    s.session_secret = _env("SESSION_SECRET") or _persisted_secret(
        s.data_dir / "session.key", lambda: secrets.token_hex(32)
    )
    s.admin_password = _env("ADMIN_PASSWORD") or ""
    if not s.admin_password:
        path = s.data_dir / "admin_password.txt"
        existed = path.exists()
        s.admin_password = _persisted_secret(path, lambda: secrets.token_urlsafe(12))
        if not existed:
            log.warning("No ADMIN_PASSWORD set. Generated one and saved it to %s", path)
    return s
