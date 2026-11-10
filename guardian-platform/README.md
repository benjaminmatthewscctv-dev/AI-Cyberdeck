# Security Center platform

The Guardian core plus everything around it, wired together and tested as one tree: browser extension,
VPS deployment, phone app, desktop sentinel, corpus harness, capture ingest with sealed envelopes,
takedown clustering, and the offline analysis environment.

```
guardian/           the core from guardian.zip, now with add-ons wired in:
  guardian/guardian_addons/
      cues.py       scam-call cue engine (reference implementation, 12 signals + 8 combos)
      callers.py    caller-reputation store (hashed numbers, 30-day decay, hot list)
      tokens.py     bearer tokens for extensions and phones
      api.py        /api/ext/*  /api/calls/*  /api/devices/tokens
      integrate.py  glue to the real detector/notifier + DNS-over-HTTPS at /dns-query
      signals.py    URL-only phishing signals (brand+junk, punycode/homoglyph, free hosting, RDAP age, CT cert age)
      redact.py     redaction at capture (SSN, card/Luhn, routing/ABA, OTP, names, addresses, spoken digits)
      attackshape.py closed-vocabulary attack tags + sequence signature from transcript/event streams
      sealed.py     X25519/HKDF/ChaCha20-Poly1305 envelopes; server holds the public key only
      clusters.py   takedown clustering, victim-number filter, IC3/APWG/abuse exports, predictive hold
      ingest.py     push-only /api/ingest/*, content-free /api/ingest/events, panic button, retention,
                    /api/clusters/*, /api/center/*, audit, SSH-only export
      shadow.py     SHADOW=1: score everything, block nothing, keep the receipts; "that was fine" = allow override
      accounts.py   households, owner/contact/member roles, invites, onboarding steps, plans, Stripe checkout+webhook
      partner.py    partner keys; RPZ / JSON / text verdict feeds, bulk check, takedown feed, stats
      admin.py      admin panel back end: lists, verdict labels, callers, corpus jobs, AI nodes, peers, sentinel
    static/center.html   Security Center operations page (/center)
    static/onboard.html  household onboarding: account → plan → trusted contact → devices → DNS → done
    static/admin.html    admin panel (/admin): train and manage the databases behind detection
  tests/            96 tests
corpus/             accuracy harness: PhishTank/OpenPhish/URLhaus/Tranco pullers, offline/enriched/full scoring,
                    per-signal lift + ablation, threshold sweep, run diff, shadow mode, report upload
agent/              desktop sentinel: process/signer/window/clipboard-class telemetry, 14-day baseline,
                    hard rules, tier-2 window-only capture (off by default), sealed push-only sessions
analysis/           the ONLY place the private key lives: keygen, SSH export, envelope opening,
                    training-set + pattern derivation, content-free pattern upload
deploy/             Ubuntu 24.04 VPS: install.sh, compose (guardian+caddy+ntfy+backup),
                    Caddyfile with DoH route and mTLS on /api/ingest/*, pki/ (device CA + client certs),
                    update.sh, auto-update.sh (signed releases, health gates, rollback) + systemd timer,
                    sign-release.sh, hardening checklist
  deploy/windows/   the home PC: install.ps1 (venv, keypair, server.env, logon tasks, sentinel link), firewall.ps1
  deploy/pi/        the Pi 5 "deckhub": install.sh + guardian.service (AI through deckrouter, peer of the home PC)
docs/               PRIVACY_POLICY.md and TERMS.md (drafts for counsel), CARRIER_PITCH.md (fill from /api/partner/stats),
                    SECURITY_REVIEW.md (2026-09-30: what was found, what was fixed, what is still open)
  extension/        Manifest V3 extension: URL check, DOM evidence, block page,
                    remote-control download blocking, popup, options
  mobile/           Flutter app: listen-along (on-device speech → cue engine),
                    Android CallScreeningService, iOS Call Directory extension,
                    link-code QR, check-a-link, DNS setup
```

Order of operations
1. `corpus/README.md` — measure first. Nothing ships until the worst-false-positives list has no bank on it.
2. `analysis/README.md` — `python -m analysis.keygen` on your home PC; `deploy/pki/make-ca.sh` there too.
3. `deploy/README.md` — stand up the VPS with `ANALYSIS_PUBLIC_KEY` and `caddy/guardian-ca.crt` in place.
4. `extension/README.md` — load unpacked, link with a token, enable the local-agent hook.
5. `agent/README.md` — `sentinel link`, two weeks of shadow, then enforce.
6. `mobile/README.md` — `flutter create .`, merge native pieces, build.
7. `/onboard` — sign up the first household; the owner's session then works everywhere the admin password does.
8. `/center` on the box — sessions, attack shapes, operations to report, check-an-address, audit, partner keys.
9. `docs/CARRIER_PITCH.md` once `/api/partner/stats` has real numbers in it.

Design rules carried over from the core
- Allowed lookups and clean calls are never logged.
- Alerts name the device and the threat type, never the site or number.
- The AI can raise a score; it cannot clear hard evidence.
- Caller numbers are stored salted-and-hashed; audio never leaves the phone.
- Redaction happens at capture, on the device, before the cue engine or anything else sees the words.
- Capture sessions are sealed to the analysis key; the ingest server stores blobs it cannot open, and no
  HTTP route returns one. Envelopes age out after INGEST_RETENTION_DAYS; only counts persist.
- Phone numbers and emails only cluster once two households report the same value — a victim's own number
  never becomes an indicator. Clusters name operations, never people; reports go to IC3 / APWG / registrars.
- The agent records nothing on a normal day, refuses to send if the server's analysis key changes, and
  never captures pixels unless you turn it on — and then only the remote tool's own window, once.

What is verified here vs. what needs your machine
- Verified: the whole Python tree (109 tests: core, add-ons, center, shadow, accounts, partner, admin panel,
  security-review regressions, corpus, agent),
  the onboarding flow walked end to end in a headless browser, the analysis pipeline
  end to end on sealed synthetic sessions, shell/compose syntax, extension JS/manifest parse, every
  generated Dart regex, and the /center page rendered at desktop and phone widths.
- Needs your machine: the Flutter build (no Flutter SDK in this sandbox) and `dart test` for
  `test/redact_test.dart`, which mirrors the Python redaction test line for line.

## The admin panel: `/admin`

Everything the detector runs on is a database somebody has to train and keep honest. `/admin`
(same sign-in as the household dashboard) is where that happens, and every action there feeds
straight back into detection without a restart:

| Section | Database | What you do there |
|---|---|---|
| Train | overrides, custom lists, verdict cache, harness lists | Label a site **Scam** or **Legitimate**: one click writes a permanent override, a custom block/allow entry (feed layer, instant), a fresh verdict, and a line in `corpus/data/phish_extra.txt` / `legit_extra.txt` so the harness never regresses on it. Re-check a site through the whole pipeline. Label shadow verdicts ("fine" / "correct": the running false-positive rate) and decide held pages. |
| Lists | `DATA_DIR/feeds/custom_{block,allow}.txt`, `corpus/data/*_extra.txt` | Add / remove entries; refresh the threat feeds now. |
| Verdicts | `verdicts` table | Search what the pipeline decided and still remembers; forget an entry to force a fresh check; label it. |
| Callers | `caller_overrides` | The administrator's final word on a number (hashed with `CALLER_SALT`); hot numbers hitting several phones. |
| Corpus | `corpus/runs/` | Run `pull` / `score` / `report` / `diff` as background jobs with a live log; open a report (threshold sweep, per-signal false blocks, worst false positives with a one-click label). Derived patterns from the analysis environment. |
| AI nodes | live settings + `kv` | Pick which OpenAI-compatible server the judge uses: **This PC** (Ollama), **Pi 5** (deckrouter: the Pi's own model for small requests, this PC's big models over Tailscale for large ones), or off. Health and model list per node. "Ask the judge" shows the model's answer before it is allowed to move a score. |
| Peers | `peers`, `peer_tokens` | Other Guardian nodes. Mint a token so a peer can pull from this node; add a peer to pull from. A sync imports the peer's custom lists, deep + labelled verdicts, caller overrides (same salt only) and cluster indicators. Envelopes and household pseudonyms never travel; every remote source stays prefixed, so the "two households" rule for phone/email indicators means two nodes. |
| Phone app | `app_releases`, `DATA_DIR/app/` | Publish APK revisions (`mobileuild.ps1 -Publish`). Linked phones check on start and every six hours, download over their own token, verify the SHA-256 and hand the file to Android's installer. Releases published on one node reach the other on the next peer sync. |
| Sentinel | `~/.guardian-agent` | Status of the desktop agent on the machine running the server: mode, link, analysis key, baseline, last sessions. Linked devices. |

Routes are listed at the top of `guardian/guardian/guardian_addons/admin.py`; `GET /api/admin/export`
also accepts a peer bearer token (`gp_...`). Tests: `guardian/tests/test_admin.py`.

## Running it at home: this PC + the Pi 5

The home PC (`laptop-r4uvue36`) and the Pi 5 (`deckhub`) are two Guardian nodes that share what they
learn. The home PC is also the analysis environment (the private key lives in
`%LOCALAPPDATA%\guardian-sentinel\analysis\analysis.key` and nowhere else).

1. **Home PC**: `powershell -File deploy\windows\install.ps1` (re-runnable). Creates the venv,
   the keypair, `server.env` (shadow mode, AI judge on the local Ollama), two logon tasks
   (`guardian-server`, `guardian-sentinel`), links the sentinel and writes an extension token to
   `%LOCALAPPDATA%\guardian-sentinel\extension-token.txt`. Windows' Internet Connection Sharing owns
   `0.0.0.0:53`, so the resolver binds the LAN, Tailscale and loopback addresses explicitly (`DNS_BIND`
   takes a list). Run `deploy\windows\firewall.ps1` once from an elevated shell to let the LAN and the
   Pi reach 53 and 8080. Load `extension/` unpacked in Chrome; in its options paste the token, turn on
   "Local agent" and paste the secret from `python -m sentinel hook`.
2. **Pi 5**: copy the tree over (`scp -r guardian-platform techup-dev0@deckhub:~/`) and run
   `bash ~/guardian-platform/deploy/pi/install.sh`. The Pi's node listens on `:8081` (llama.cpp has
   `:8080`), judges through deckrouter on `:8100`, and seals to the home PC's analysis key.
3. **Make them peers**: on each node's `/admin` -> Peers, mint a token for the other and add the other
   as a peer (`http://100.101.188.108:8080` <-> `http://deckhub:8081`). The home PC's token for the Pi is
   already in `%LOCALAPPDATA%\guardian-sentinel\peer-token-for-pi5.txt`; `deploy/pi/pair.sh` does the Pi's
   half in one command. After that every node pulls from its peers every `PEER_SYNC_HOURS` (default 6)
   on its own; "Sync now" is for impatience.
4. **Shadow for two weeks**, label on `/admin` -> Train, then `SHADOW=0` and `python -m sentinel mode enforce`.

## Staying current: early warnings, threat intel, tactics

Three collectors run on both nodes, each on its own schedule (`/admin` shows them):

- **Early warnings** (`guardian_addons/watch.py`): FTC consumer alerts and actions, FBI IC3 announcements and press
  releases, KrebsOnSecurity, BleepingComputer, Malwarebytes Labs and Snopes filtered to scam topics, and new posts
  on Reddit r/Scams and r/phishing. A headline, link, date, topic tags and a short redacted excerpt are kept; for
  community posts only the headline and link. `/admin` -> Early warnings shows what is trending this week; phones
  show the latest official warnings on the Home tab.
- **Threat intel** (`intel.py`): FTC and FCC complaint numbers (stored as salted hashes), Phishing.Database and
  ThreatFox domains. No downloaded feed can block a popular site.
- **Tactics** (`tactics.py`): the AI reads FTC articles and the early-warning items and proposes phrases scammers
  say; a person approves them before they count.

Community forums are marked `[LICENSE-REVIEW]` and only run with `WATCH_COMMUNITY=1`: reading Reddit's public
feeds is fine for personal use, but its terms require a data agreement for commercial use. The packaging check
(`tools/testing_phase.py --check`) lists the marker and requires the shipped default to be off. BBB Scam Tracker,
FCC alerts, Scamwatch and Action Fraud are not connected because they offer no feed or refuse automated readers.

## Recordings and AI voice callers

Scammers run calls through recordings and AI voice agents. The cue engine (`guardian_addons/cues.py`, mirrored
to the phone by `mobile/tools/gen_cues_dart.py`) has an `automated_caller` signal with three kinds of evidence:

- **what a machine says**: "press one", "this is an automated message", "I am a virtual assistant", "I am a real
  person, not a robot", and the stock phrases of voice agents
- **word-for-word repetition**: the same sentence of seven or more words heard twice
- **the robot check**: in listen-along, the "Robot?" button suggests a question a script cannot answer; if the
  caller dodges, the person says so and that counts as evidence

On its own the signal is capped below the "caution" level, because pharmacies, schools and banks use automated
calls too. Combined with a scam tactic (odd payment, threats, a code or password request, government
impersonation, remote access) it adds a combination bonus and the call goes to "danger". It cannot tell a cloned
human voice from the real person by sound: nothing here analyses audio. The family safe word covers that case.

## Connected apps: Google Voice, texts, chat and social apps

Android gives no app access to another app's messages, and Google Voice and the social platforms offer no
interface for it. What Android does allow, once the person turns it on in system settings, is reading the
notifications those apps post. `mobile/android/.../MessageWatch.kt` uses that:

- a message notification from a connected app (Google Voice, Messages, WhatsApp, Messenger, Instagram, Telegram,
  Signal, Gmail and others; each can be switched off) is scored on the phone by `Cues.kt`, generated from
  `cues.py` by `mobile/tools/gen_cues_kotlin.py`, including the `message_lure` signal for written scams
- a link is checked with the person's own node, and only when the wording already tripped a cue
- an internet call from a bare number (not a saved contact) joins the Calls list with the "Transcribe" offer
- a sign-in code arriving by text is ignored unless something else in the message looks wrong

Kept for a flagged message: the app, the time, the score, the cue names, the matched phrases and the host of a
bad link. Never the sender or the message. An unflagged message leaves no trace. Without notification access
nothing is read; "Share" -> Security Center from any app checks one message or link on request instead.

## Household block lists: ads and adult content

`guardian_addons/categories.py`, `/admin` -> Block lists. Two lists from https://github.com/StevenBlack/hosts (MIT),
downloaded daily on each node: **ads and trackers** (the unified hosts file, which also carries malware hosts) and
**adult content** (porn-only). Both are on for this household.

They are choices, not detections: a switched-on list blocks even in shadow mode, quietly (no holds, no alerts, not
counted as threats stopped). Only a daily count per list is kept, never which sites. A household-wide allow
(`/admin` -> Block lists -> Always allow) wins over both lists. An entry blocks its subdomains too, except entries
for shared platforms and core services (blogspot.com, github.io, google.com...), which only match exactly, and the
hosts the nodes themselves need are never blocked. Which lists are on replicates between the nodes.

**Router (UniFi Dream Router 7):** DHCP hands out `192.168.1.32` (the PC, fixed IP) as DNS 1 and the router itself
(`192.168.1.1`) as DNS 2, and the router's own internet DNS is Quad9 (`9.9.9.9`, `149.112.112.112`). The second server
is what keeps the home online when the PC is off or restarting: devices only use it when Guardian doesn't answer, and
the router asks Quad9, which still refuses known malicious domains. Don't hand out `9.9.9.9` itself as DNS 2: Android's
"Private DNS: Automatic" then sends every lookup to Quad9 over encrypted DNS and skips Guardian. Never hand out the PC
alone (the router audit flags it as `dns_backup`); the Pi (`192.168.1.238`) was retired on 2026-10-12 and must not be listed.
Do not enable UniFi Content Filtering / Ad Blocking for the network: the router then intercepts DNS sent to the
nodes and answers it itself, so devices silently bypass the filter.

## Corrections: learning from real use

`guardian_addons/corrections.py`. The app reports three things, from where they happen:

- **false alarm**: "False detection" on a call or "It was fine" on a message sends the cue keys and the matched
  phrases (never the number, the sender or the transcript)
- **missed scam** and **app problem**: Settings -> Corrections, a few words typed by the person, redacted on arrival

`/admin` -> Corrections lists them. *Mute* stops one exact matched phrase counting as evidence on the nodes, in
listen-along and in the message check (phones fetch the list with the learned cues; reversible). *Propose phrase*
sends a missed scam's wording to the Tactics review queue. *Resolve* / *Dismiss* close a report with a note the
reporter sees under Settings -> Corrections. Reports and mutes replicate between nodes.

    POST /api/corrections        {kind: call|message|site|app, verdict: false_alarm|missed|problem,
                                  score, cues[], evidence[], note, build}        device token
    GET  /api/corrections/mine                                                    device token
    GET  /api/admin/corrections[?status=open]                                     dashboard session
    POST /api/admin/corrections/{id}   {action: mute|propose|resolve|dismiss|reopen, phrase?, signal?, note?}
    POST /api/admin/corrections/mutes  {phrase, on}

## Network, PC and phone hardening

- **Network watch** (`netwatch.py`, `/admin` -> Network): each node reads its own neighbour table every five
  minutes and lists the devices on the LAN. The first reading is the baseline; a hardware address seen later is
  "new" and raises one alert. Nothing is scanned, and the list stays on the node.
- **Staying on the filter** (`dns_server.py`): the resolver answers "no such name" for the browsers' encrypted-DNS
  canary, which makes Firefox and Chrome keep using it. `BLOCK_DNS_BYPASS=1` also refuses lookups of the public
  encrypted-DNS services; leave it off unless every phone's Private DNS is on Automatic. Neither applies in
  shadow mode, and neither stops a device that already has a resolver's IP address: that takes a router rule.
- **Remote-control alerts**: a desktop session that scores 50 or more and includes a remote-control tool starting
  raises an alert in the trusted circle. On the phone, the Home tab warns when a remote-control app is installed
  or an unusual accessibility service is on.
- **Database copies** (`backup.py`): one dated copy a day in `DATA_DIR/backups`, seven kept. Same disk: the other
  node is the protection against losing a machine.
- **Staying up on Windows**: `deploy/windows/ensure-running.ps1` starts whatever is not running; `-Install` adds a
  Startup shortcut behind the logon tasks.

## The trusted circle and the phone dashboard

`guardian_addons/circle.py`. Every linked phone has a role: **owner** (the protected person, the default) or
**verifier** (a second person who joined with an invite).

- The owner's phone (Circle -> Add) or `/admin` -> Circle mints an invite code: single use, valid for a day, only
  its hash stored. The second phone enters it under Circle -> "Join with an invite code" and gets its own link code.
- Anyone in the circle can ask "is this safe?" about a call, a link or a message; someone else answers safe or
  scam with a note. Summaries are redacted on the node before they are stored.
- A call that reaches "danger" in listen-along raises an alert for the circle, without the number.
- A verifier decides held sites from the phone (allow for a day, or keep blocked). The protected phone cannot
  decide its own holds.
- `GET /api/circle/dashboard` gives the phone's Home tab its numbers: counts only, no domains or numbers.

Roles and requests replicate between nodes; invites and holds stay on the node that made them. Phones learn about
requests when the app is open (it refreshes every 30 seconds in the foreground) or through ntfy if `NTFY_URL`
is set; there is no background push of its own yet.

## Redundant nodes: the home PC and the deck hub

Either node can serve the phone, and both show the same information. Each pulls from the other every
`PEER_SYNC_MINUTES` (3 at home) and `guardian_addons/replication.py` merges:

- **device tokens** (hashes): a phone linked on one node works on the other; revoking on either revokes on both
- **lists and household-wide overrides**: last change wins per entry, removals included
- **caller reports** and **session shapes** (never the sealed envelopes), each row once, never echoed back
- plus what was already shared: deep and labelled verdicts, caller overrides, cluster indicators, app releases

DNS holds and blocks stay with the resolver a device uses, and the audit log and secrets stay per node.
Both nodes must share `CALLER_SALT` and `GUARDIAN_HOUSEHOLD_KEY`, and each needs its own
`GUARDIAN_NODE_NAME`. In the app, Settings takes a primary and a backup address; any request the active
node cannot answer is retried on the other, and the phone stays with whichever answered.

## Guardian 2: approvals, budget, cards and agents

Guardian 2 turns the warning system into one that **approves purchases before they happen** — including purchases
an AI assistant makes on someone's behalf — with the family able to sign off on the risky ones. Every channel asks
the same question through the same function: the browser's checkout guard, an agent over MCP, a card
authorization, and the app's "I'm about to buy".

```
guardian/guardian/guardian_features/
  purchases.py   the approval engine: evaluate() -> Decision, approval tokens, policies, merchant allow/deny lists
  budget.py      categories (ISO 18245 MCC ranges, bundled), monthly envelopes per member and household, spend
  cards.py       IssuerAdapter boundary, SandboxIssuer (virtual cards), signed real-time authorization webhook
  agents.py      agent registry (limits, "gag_" tokens hashed at rest) + the MCP server at POST /mcp
  advisor.py     the member profile, cached risk posture, member-tuned advice, Ask Guardian
tools/guardian_mcp_stdio.py   stdio shim so desktop agent hosts can add Guardian as an MCP server
```

### The five approval levels

| Level | What happens | Typical trigger |
|---|---|---|
| **L0 auto** | approved silently, counted in the budget | known merchant, inside budget and policy, low risk |
| **L1 notify** | approved, and the person is told ("You spent $42 at the grocery store — groceries $310 left") | a new merchant under the auto limit, 80 % of an envelope |
| **L2 confirm** | waits for the person's own tap on their phone (biometric) | over their confirm limit, over an envelope, an agent at a new merchant |
| **L3 family** | waits for a verifier in the circle; the person cannot approve their own L3 and a caregiver cannot approve at all | over the family limit; gift cards, crypto or wires; payment pause armed; scam signs that are not conclusive; a child or teen over allowance |
| **L4 block** | declined, with the reason and one next step | hard evidence: a known-bad merchant, the cart changed after approval, a crypto ATM during a call, an agent outside its categories |

The level is the **maximum** of the rule level, the budget level, the risk level, the agent level and the AI level,
and every reason that contributed is kept and shown. Default limits per member type (USD, auto under / confirm over /
family over): elder 25 / 100 / 500, adult 100 / 500 / 2500, teen 20 / 50 / 150, child 0 / 10 / 25, caregiver
25 / 75 / 250 — each editable under Money → Policy. A waiting L2/L3 request expires (30 minutes in a store or on a
card, 24 hours on the web or for an agent) and is then declined and logged. `GET /api/f/purchases/levels` returns the
same table in plain words for the apps' explainer screens.

### The checkout guard and cart binding

The extension recognises a checkout page (a checkout / cart / payment / order-review path, or a card-number field or a
"place order" button), reads the merchant domain, the total and the items where the page exposes them (JSON-LD
`Order`/`Offer`, common cart markup), and asks `POST /api/f/purchases/request`. The answer appears as a banner on the
page: approved, waiting for your OK on the phone, waiting for family, or blocked with the reason. An L4 puts an overlay
over the "place order" button with **Ask my family**, which turns it into an L3 request. Settings → "Check purchases
before I pay" (on by default) switches it off.

An approval is bound to **that cart**. The cart hash is sha256 over canonical JSON of the currency, the items sorted by
name (name, qty, price), the merchant and the total, amounts as two-decimal strings; the extension computes it the same
way and the server recomputes it whenever items are sent, refusing a mismatch. The approval token
(`ga_<HMAC>.<request id>`) is signed over the request id, cart hash, amount, merchant and expiry, lives 15 minutes and
is **single use**. `POST /api/f/purchases/verify` checks a token against what is actually being paid for; a token
replayed against a changed cart, a different merchant or a higher amount is refused. Amount tolerance is 0 for web and
agents and 20 % in a store or at a restaurant (tips). If the total changes after approval, the extension asks again.

### Cards: the adapter boundary and the sandbox

`cards.py` defines `IssuerAdapter` (`authorize`, `set_controls`, `list_cards`) — the only seam the card side has. Two
implementations, chosen by `CARD_ADAPTER`:

* **`sandbox` (default)** — `SandboxIssuer` keeps virtual cards on the home PC (a label, a random last 4, network
  "sandbox", lock state and controls). No real card number exists anywhere; no money moves. `POST /api/f/cards/{id}/simulate`
  runs the full authorization path as if the processor had called (every reply says `simulated: true`); this is what
  the app's **Try a tap** uses.
* **`processor`** — a documented stub for the card partner's issuing processor. It raises `NotImplementedError` and
  lists, as TODOs, the questions that need the partner's API documentation (sponsor bank, real-time authorization
  decisions, the controls API, the card display widget, disputes). Nothing in it claims processor certification.

The real-time webhook `POST /api/f/cards/authorize` is signed exactly like the bank hook (key id, timestamp within
5 minutes, single-use nonce, HMAC-SHA256 with a key from `CARD_PARTNER_KEYS`). It first looks for a live approval token
for the card's member that matches the merchant and amount; otherwise it runs `purchases.evaluate(channel="card")` **on
rules alone** and answers in under half a second — the AI is never awaited on this path. An L2/L3 on a card is a decline
with "approve it on your phone and try again"; the pending request is created, the person approves, and the retry
matches. Controls per card: lock, per-purchase and monthly maximums, allowed / blocked MCCs, allowed merchants.

### Agents and MCP

An AI assistant that buys things gets its own identity and limits: Money → Agents (or `POST /api/f/agents`) creates one
with `per_purchase_max`, `daily_max`, allowed categories and merchants, and "confirm new merchants" (on by default). The
`gag_…` token is shown once and stored only as a hash; revoking it (`DELETE /api/f/agents/{id}`) stops it at once.
Agent purchases are never silent: at least L1; a new merchant L2; over the per-purchase maximum L3; over the daily
maximum L4; gift cards, crypto and money transfers L4 unless the agent is explicitly allowed them, and then still L3.

The MCP server is `POST /mcp` (Streamable HTTP, JSON-RPC 2.0, protocol version 2025-06-18, bearer agent token on every
call). Tools: `guardian_request_purchase`, `guardian_purchase_status`, `guardian_verify_merchant`,
`guardian_budget_remaining`, `guardian_explain_decision`, `guardian_policy`. An approved request returns the approval
token and cart hash; a waiting one returns a request id to poll. Hosts that speak HTTP connect directly:

```json
{ "mcpServers": { "guardian": { "type": "http", "url": "https://<your-guardian>/mcp",
                                "headers": { "Authorization": "Bearer gag_..." } } } }
```

Desktop hosts that only run local (stdio) servers use the shim:

```json
{
  "mcpServers": {
    "guardian": {
      "command": "python",
      "args": ["<path-to>/guardian-platform/tools/guardian_mcp_stdio.py"],
      "env": { "GUARDIAN_URL": "https://<your-guardian>", "GUARDIAN_AGENT_TOKEN": "gag_..." }
    }
  }
}
```

The shim is standard-library Python (newline-delimited JSON-RPC on stdin/stdout, diagnostics on stderr); optional
`GUARDIAN_CA_FILE` (a private CA bundle) and `GUARDIAN_TIMEOUT` (seconds, default 30). The server is stateless, refuses
JSON-RPC batches (removed in 2025-06-18), answers `GET /mcp` with 405, and refuses a browser `Origin` that is not its
own host unless it is listed in `MCP_ALLOWED_ORIGINS`.

### Ask Guardian and the advisor

`advisor.py` builds a profile of each member from their own history (spend by category, hour and weekday, usual
merchants, typical ticket) plus the five onboarding answers (who the phone is for, comfort with technology, money
goals, who signs off on big purchases, any assistants that buy for them). After the rules decide, the guardian model
on the home PC writes the explanation in the member's own register and the **best option** ("Wait until Friday when
groceries resets", "Use your card instead of a gift card — your card can be disputed"). It may raise a level with a
reason; it **never lowers one** (enforced in code and tested). **Ask Guardian** on Home answers questions about the
member's own budget, approvals and protections; another member's data is only in reach for a verifier or the admin,
and the question is fenced as untrusted text like everything else the model reads.

### What changed for privacy

Budgeting needs amounts and merchant names, so Guardian 2 keeps, per purchase: merchant name, domain, category,
amount, currency, the member and who acted (the person, an agent or a card). Item lines keep only name, quantity and
price. **Never** a card number, an account number or other personal data. Purchase records are kept 13 months (a year
of budgets plus the month to compare against); approval tokens 1 day; agent tokens until revoked; card controls until
the card is removed. The transparency report's table says the same, and it counts approvals by level for the last 30
days.

### Assurance knows about it

The certificate's **money** layer now also needs an approval policy set and at least one budget envelope (for elder,
adult, teen and child members). The daily drill plants two more canaries through the real functions — an approval
token replayed against a changed cart must be refused by `purchases.verify`, and an agent buying a gift card must get
L4 (L3 when the agent is explicitly allowed gift cards) — with synthetic rows tagged and purged and notifications going
to a sink. C5 WORKERS fails when a family (L3) approval has been waiting more than 24 hours.

### Environment variables (Guardian 2)

| Variable | Default | Meaning |
|---|---|---|
| `CARD_ADAPTER` | `sandbox` | `sandbox` = virtual cards on the home PC, nothing real; `processor` = the card partner's issuing processor (a stub until its API documentation exists) |
| `CARD_PARTNER_KEYS` | unset | `id:secret,id:secret` — HMAC keys the card partner signs `/api/f/cards/authorize` with (same scheme as `BANK_PARTNER_KEYS`); unset = the partner webhook stays off and only the sandbox simulator works |
| `MCP_ALLOWED_ORIGINS` | unset | comma-separated browser origins (e.g. `https://app.example`) allowed to call `POST /mcp` besides Guardian's own host; agents and desktop hosts send no `Origin` and need nothing here |

## Testing-phase allowances (remove before packaging)

The deck and the home PC run over Tailscale from remote networks during testing, so the tree currently
permits things the privacy design does not: tailnet clients on the resolver, peers and phones linking
over plain `http://`, cleartext HTTP in the Android app. Every such spot carries the literal marker
`[TESTING-PHASE]` in a comment and hangs off one switch per component:

| Component | Switch | What it allows |
|---|---|---|
| server | `TESTING_PHASE=1` in the env file | 100.64.0.0/10 clients on DNS, `http://` peers, a banner on `/admin` and in the log |
| sentinel | `sentinel link --testing-phase` | a plain `http://` server |
| extension | `const TESTING_PHASE` in `options.js` | `http://` nodes on LAN / Tailscale addresses |
| app | `build.ps1` (`-Production` turns it off) | cleartext HTTP, `http://` link codes |

`python tools/testing_phase.py` lists every marker; `--check` exits non-zero while a shipped default is
still on, and `deploy/sign-release.sh` runs it, so nothing can be packaged in testing mode by accident.
Leaving the testing phase means flipping those switches (or deleting the marked blocks) and moving
remote devices onto WireGuard or DNS-over-HTTPS with a device token, as the design intends.

