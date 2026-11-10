# Guardian (working name)

Scam protection at the DNS layer, with remote access so phones and laptops stay protected away
from home. When a device looks up a web address, Guardian decides in milliseconds whether to
answer normally or stop it. Scam-type sites are **held** and the trusted contact gets a phone alert
to approve or deny. The alert never includes the web address, only the device and the kind of threat.

## How a lookup is judged

| Tier | What it checks | Cost |
|---|---|---|
| 1 | Your approvals, denials and manual lists | instant |
| 2 | Cached verdicts (one check protects every device) | instant |
| 3 | Threat feeds: URLhaus, OpenPhish, your own block list | instant |
| 4 | Popular-site list (Tranco top 100k, minus shared hosting like wixsite.com) | instant |
| 5 | Hostname heuristics: brand impersonation, look-alike letters, pressure words, risky endings | < 1 ms |
| 6 | Grey zone only: domain age (RDAP), front-page inspection, optional AI review | capped at 2.5 s |

Low-risk unknown sites are answered right away and reviewed in the background. If the review
finds a problem, the next lookup is blocked. The AI can raise a score or soften a borderline one,
but it can never clear hard evidence like a remote-control download or a fake sign-in form.

Allowed lookups are never logged, only counted.

## Quick start on your Windows PC (development)

1. Install Docker Desktop (WSL 2 backend).
2. Copy `.env.example` to `.env` and fill in `ADMIN_PASSWORD`, `LAN_BIND_IP` (this PC's LAN
   address), and `LAN_SUBNETS`.
3. `docker compose up -d --build`
4. Open `http://<LAN_BIND_IP>:8080` and sign in.

Just want to see the dashboard first? No Docker needed:

```
pip install -r requirements.txt
python -m guardian.demo          # http://localhost:8080, password: demo
```

## Connect a phone from anywhere

1. Get a free DuckDNS name (or similar) pointing at your home IP and set `PUBLIC_HOST`.
2. On your router, forward **UDP 51820 only** to this PC. Allow UDP 51820 through Windows
   Firewall. Never forward 53 or 8080.
3. In Security Center, under "Protect a phone, tablet or laptop anywhere," name the device,
   pick a connection type, and create it.
4. On the phone, install the WireGuard app, tap +, and scan the QR code.

Connection types:
- **Protection only**: just DNS goes home. Lightest on battery. Best default for a parent's phone.
- **Protection and home network**: also reach your LAN (NAS, printer, robots, this dashboard).
- **All traffic through home**: for public Wi-Fi.

The server enforces these, so a "protection only" phone can't reach your LAN even if someone edits
its config. Peers can't reach each other. The QR code contains that device's private key and is
shown once; the server never stores it.

If the phone's current Wi-Fi uses the same range as your home (both 192.168.1.x), home-network
access will conflict. Changing your home LAN to something less common (like 192.168.47.0/24) avoids it.

## Phone alerts for the trusted contact

1. Install the ntfy app and subscribe to a long random topic, e.g. `guardian-7f3k9q2m8x`.
2. Set `NTFY_URL=https://ntfy.sh/guardian-7f3k9q2m8x`.
3. Give the trusted contact's phone its own WireGuard connection so tapping the alert opens
   `DASHBOARD_URL` (http://10.8.0.1:8080) over the tunnel.

Anyone who knows the topic name can read the alerts, which is why they carry no web addresses.
Self-hosting ntfy removes that concern.

## AI review on your RX 9070 XT

Run a 7-8B instruct model in LM Studio (its Vulkan backend works on AMD cards) or Ollama, then:

```
LLM_PROVIDER=openai
LLM_BASE_URL=http://host.docker.internal:1234/v1
LLM_MODEL=<the model name your server reports>
```

Only grey-zone sites reach the model, so load is light. Use the "Check a site" box to test it.
The Anthropic API is also supported (`LLM_PROVIDER=anthropic`).

## Protect everything on the home network

Set your router's DHCP DNS server 1 to `LAN_BIND_IP` and DNS server 2 to **the router itself** (for example
`192.168.1.1`), and set the router's own internet (WAN) DNS to a public filtering resolver such as Quad9 (`9.9.9.9`,
`149.112.112.112`). Every device at home is then filtered without installing anything, and the home keeps its internet
when the Guardian machine is off: devices fall back to the router, which asks Quad9. Don't hand out Guardian alone.
Don't hand out `9.9.9.9` itself as DNS 2: Android's default "Private DNS: Automatic" switches to encrypted DNS with
any server that offers it, Quad9 does and Guardian doesn't, so Android phones would send every lookup to Quad9 and
skip Guardian. Name devices in the dashboard to give them their own settings.

**Leaving a device open.** A machine that should not be filtered at all (a work PC, a games console that misbehaves)
goes in Quick setup → Apps and devices → "Devices left open" (`OPEN_CLIENT_IPS`, single addresses, at most 16).
Guardian passes its lookups straight through: nothing is blocked, paused or recorded for it, and the status list
always shows which devices are open. Give the device a fixed address on the router first.

On Docker Desktop, lookups from LAN devices arrive from Docker's gateway address, so per-device
naming only works for WireGuard devices on Windows. On a Linux host it works for both.

## Moving to production

Your PC is right for development and model testing. For real customers, run the same container on
a Linux VPS: a stable public IP, no residential ISP limits, and customer browsing data off your home
machine. On Ubuntu, bind port 53 to a specific address (systemd-resolved already holds 127.0.0.53).
Put the dashboard behind HTTPS before exposing it beyond the VPN.

## Known limits (and what fixes them)

- **DNS sees addresses, not pages.** A scam at `sites.google.com/view/...` or a single bad path on an
  otherwise fine site can't be told apart at this layer. The browser extension (next phase) sees full
  links and can show a proper block page.
- **Blocked HTTPS sites show a browser error**, not a friendly page, because the certificate can't match.
  Same fix: the extension.
- **Front-page only.** The scanner fetches `/`. Many scam kits live on deeper paths and show nothing at
  the root. Domain age and name signals still apply.
- **Cloaking.** Some scam sites show a clean page to scanners. A headless browser with residential
  egress helps later.
- **RDAP rate limits.** Age lookups are cached for a week per domain. At scale, use a commercial
  WHOIS/RDAP feed.
- **Private/encrypted DNS on devices.** If a device uses its own DNS-over-HTTPS (Chrome "secure DNS",
  iCloud Private Relay), it bypasses Guardian. The WireGuard `DNS =` setting covers most phone apps;
  turn off Private Relay on protected iPhones.

## Layout

```
guardian/
  main.py         starts everything
  dns_server.py   UDP/TCP resolver, refuses public clients (never an open resolver)
  pipeline.py     tiered decisions, holds, background review, verdict cache
  heuristics.py   hostname scoring, brand list
  content.py      page fetch (blocks private addresses) and scam signatures
  rdap.py         domain age
  llm.py          optional AI review (local or Anthropic), prompt-injection hardened
  feeds.py        threat feeds and popular-site list
  wireguard.py    peers, per-device firewall, QR configs
  notify.py       ntfy alerts
  api.py          dashboard API with signed session cookie and login rate limit
  static/         Security Center UI
  demo.py         dashboard preview with sample data
```

## Tests

```
pip install -r requirements-dev.txt
python -m pytest
```

Covers hostname scoring, scam page signatures, the hold and approve flow, per-device overrides,
strict mode, AI guardrails, an end-to-end DNS round trip, open-resolver refusal, private-address
fetch refusal, and WireGuard config generation.
