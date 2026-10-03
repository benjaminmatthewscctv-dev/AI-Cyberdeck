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

**Router (UniFi Dream Router 7):** DHCP hands out `192.168.1.238` (Pi) then `192.168.1.32` (PC), both on fixed IPs.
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

