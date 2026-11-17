# Harbor — current structure

As of **2026-11-17**, release 0.4.0 (build 18), commit `e2c4b08`. This file describes the code as it is today. The
proposed structure is in [`RESTRUCTURE.md`](RESTRUCTURE.md), and the side-by-side is in
[`STRUCTURE-COMPARISON.md`](STRUCTURE-COMPARISON.md).

The file inventory in the appendix is generated from the files themselves: line counts, plus the first line of
each file's own docstring or header comment. Regenerate it after big changes rather than editing it by hand.

---

## 1. At a glance

| Part | Folder | Files | Lines | Language |
|---|---|---:|---:|---|
| Home node (back end) | `guardian/guardian/` | 89 Python + 6 HTML | 41,177 Python + 7,361 HTML | Python 3, FastAPI, SQLite |
| Phone apps (Harbor, Harbor Money) | `mobile/lib/` | 75 | 21,062 | Dart / Flutter |
| Android native layer | `mobile/android/app/src/main/kotlin/...` | 25 | 3,838 | Kotlin |
| Browser extension | `extension/` | 13 JS + HTML/CSS | 1,399 JS | JavaScript, Manifest V3 |
| PC sentinel | `agent/sentinel/` | 10 | 2,672 | Python |
| Analysis (private key side) | `analysis/` | 3 | 228 | Python |
| Accuracy harness | `corpus/` | 3 | 594 | Python |
| Tools | `tools/` | 6 | 1,871 | Python |
| Deploy scripts | `deploy/` (+ `windows/`, `pi/`, `pki/`) | — | 1,039 in `windows/` | PowerShell, shell |
| Names | `brand.json` | 1 | — | platform "Harbor", security "Harbor", money "Harbor Money" |

```
guardian-platform/
  brand.json            product names (read by the node, build.ps1 and rebrand.py)
  guardian/             the home node: Dockerfile, requirements, tests/
    guardian/           the Python package (import name "guardian")
      *.py              core: DNS, pipeline, feeds, db, api, backup, hardening ...
      guardian_addons/  wave 2: extension/phone APIs, circle, accounts, admin, releases, intel ...
      guardian_features/ wave 3+: every protection area since Oct 2026 (45 modules), web/family.html
      static/           web pages: app.html (both web apps), admin, center, onboard, index
    tests/              74 test files (+ guardian_features/tests/)
  mobile/               Flutter project for both phone apps
    lib/                wave 1 screens + api.dart + main.dart (Harbor) + main_money.dart (Harbor Money)
    lib/g2/             wave 2 ("Guardian 2") screens: identity, exposure, money, family, shell, ui kit
    android/app/src/    main/ (shared, incl. all Kotlin), security/ and money/ (manifest, name, icon only)
    test/               20 test files
    build.ps1           test, build, sign, publish both apps
  extension/            Chrome extension (+ test/)
  agent/                Windows sentinel (+ tests/)
  analysis/  corpus/  tools/  deploy/  docs/
```

---

## 2. How the node starts

1. `deploy/windows/launch.py` (scheduled task `guardian-server`, runs as SYSTEM) loads `server.env` and runs
   `guardian.main` from this checkout.
2. `guardian/main.py` builds the `Context` (settings, `DB`, detector, device registry, WireGuard, feeds, notifier),
   starts the DNS server on every address in `DNS_BINDS` (port 53, retrying addresses that were not up at boot)
   and serves the FastAPI app on `API_PORT` (8080), plus HTTPS on `HTTPS_PORT` (9443) once the certificate exists.
3. `guardian/api.py` `create_app()` adds the core routes (login, overview, overrides, events, check, health) and the
   hardening layer, then calls `guardian_addons/integrate.py` `install()`.
4. `install()` mounts the add-ons one by one, each with its own `mount_*` function and shared connection
   (`ctx.db.conn_shared`): extension and phone APIs, ingest, shadow, accounts and billing, partner feed,
   DNS-over-HTTPS, circle, categories, corrections, network watch, admin, quick setup, web app.
5. Last, it calls `guardian_features/api.py` `mount_features()`. That opens a second database (`features.db`)
   through `guardian_features/store.py`, builds the shared `deps` dict and imports the 27 modules named in
   `AREA_MODULES` **in that order**. Each one's `mount(r, deps)` adds routes to one shared `APIRouter`. Finally
   `gate_money_routes()` puts the tier check on the money routes, and the router is included into the app.

What this means in practice: where a feature is mounted depends on which wave added it, the order of
`AREA_MODULES` is load-bearing (`agents` before `purchases`, `assurance` last), and modules share state through
an untyped dict.

---

## 3. Back end

### Layers

| Layer | Folder | Files | Lines | Largest files |
|---|---|---:|---:|---|
| Core | `guardian/guardian/*.py` | 19 | 4,297 | `filescan.py` 468, `dns_server.py` 445, `api.py` 354 |
| Add-ons | `guardian_addons/` | 26 | 9,395 | `quicksetup.py` 997, `admin.py` 992, `circle.py` 651 |
| Features | `guardian_features/` | 44 | 27,485 | `exposure.py` 2,310, `trail.py` 1,763, `purchases.py` 1,703 |
| Web pages | `static/` + `guardian_features/web/` | 6 | 7,361 | `app.html` 4,439, `admin.html` 1,206 |

A typical feature module holds its SQL schema string, its tables' queries, its business rules and its FastAPI
handlers in one file, with a `mount(r, deps)` at the bottom and an optional `summary(store, household)` for the
family page.

### API

394 operations on 349 paths appear in the OpenAPI schema. Pages and a few internal routes are hidden from the
schema and are not counted.

| Family | Operations | Who calls it |
|---|---:|---|
| `/api/f/...` | 216 | Phone apps, web apps, extension (every protection area since Oct 2026) |
| `/api/admin/...` | 80 | Admin panel, quick setup, build.ps1 (session cookie) |
| `/api/partner/...` | 9 | Carriers and partners (partner keys) |
| `/api/circle/...` | 9 | Phone apps, web apps (the trusted circle and dashboard) |
| `/api/accounts/...`, `/api/billing/...` | 12 | Onboarding page (households, plans, Stripe) |
| `/api/devices/...`, `/api/calls/...`, `/api/ext/...` | 16 | Phone apps, extension (tokens, caller reputation, URL checks) |
| `/api/ingest/...`, `/api/clusters/...`, `/api/center/...` | 17 | Sentinel and phones (sealed sessions), operations page |
| `/api/app/...` | 4 | Phone apps, web apps (releases, catalog) |
| `/mcp` | 3 | AI shopping assistants (MCP, JSON-RPC) |
| `/dns-query` | 4 | Devices using DNS-over-HTTPS |
| Other (`/api/login`, `/api/health`, `/api/overview`, ...) | 24 | Admin pages, health checks |

Every protection area shares the `/api/f/` prefix. Which app a route belongs to is recorded only in
`guardian_features/common.py` `MONEY_PATHS`.

### Data

| Database | Opened by | Holds |
|---|---|---|
| `DATA_DIR/guardian.db` | `guardian/db.py` (`DB`) | Core: blocks and holds, overrides, devices, verdict cache; add-on tables (tokens, circle, accounts, ingest, clusters, admin, releases ...) through `conn_shared` |
| `DATA_DIR/features.db` | `guardian_features/store.py` (`Store`) | Every `guardian_features` module's tables |

* Both use **one** `sqlite3` connection opened with `check_same_thread=False`, shared by FastAPI's thread pool.
* Tables are created at start-up with `CREATE TABLE IF NOT EXISTS` (`ensure()`), and columns are added with
  ad hoc `ALTER TABLE` checks. There is no schema version.
* `guardian/backup.py` copies every database in `DATA_DIR` nightly.

---

## 4. Front ends

### Web pages served by the node

| Page | File | Lines | Notes |
|---|---|---:|---|
| Harbor web app `/app` | `static/app.html` | 4,439 | CSS, every view's HTML and one JavaScript IIFE in one file |
| Harbor Money web app `/app/money` | the same `app.html` | — | `webapp.py` serves it with `data-app="money"`; `APP_VIEWS` hides the other app's tabs |
| Admin panel `/admin` | `static/admin.html` | 1,206 | One file |
| Family page `/family` | `guardian_features/web/family.html` | 731 | Served from the features folder, not `static/` |
| Operations `/center`, onboarding `/onboard`, landing `/` | `static/center.html`, `onboard.html`, `index.html` | 985 | One file each |

Every page defines its own colours and helpers inline. `webapp.py` serves a service worker (`/app/sw.js`) that
caches the two web apps' shells.

### Phone apps (one Flutter project, two Android flavours)

| | Harbor | Harbor Money |
|---|---|---|
| Flavour / package | `security` / `com.guardian.securitycenter` | `money` / `com.guardian.money` |
| Entry point | `lib/main.dart` | `lib/main_money.dart` |
| Shell | `lib/g2/shell.dart` (Today, Protect, Family, Explore ...) | `lib/g2/money_app.dart` |
| Flavour-only Android files | `src/security/` manifest, name, icon | `src/money/` manifest (strips phone protections), name, icon |
| Kotlin | all 25 files in `src/main/kotlin` | the same 25 files are shipped; the money manifest leaves out the protection services |

* `lib/` (41 files, 9,347 lines) is the first wave: calls, messages, check, circle, settings, pairing,
  `api.dart` (755 lines, hand-written client for both apps), `admin_api.dart`, `theme.dart`.
* `lib/g2/` (34 files, 11,715 lines) is the second wave: identity, exposure, opt-out, trail, money hub, cards,
  agents, family, Today, Explore, the UI kit `ui.dart`.
* State is held in plain `StatefulWidget`s and small stores; the dependencies are `http`, `shared_preferences`,
  `local_auth`, `cryptography`, scanners and pickers (no state-management package).
* `apps.dart` decides which app owns a route (`GuardianApps.isMoneyRoute`) for the hand-off between the two apps.

### Browser extension

`extension/`: `background.js` (415 lines: URL checks, cache, checkout guard, email aliases, remote-control download
blocking), content scripts (`content.js`, `checkout.js`, `trailalias.js`, `gpc.js`), `popup`, `options`, `blocked`
page, and `api.js` (29-line client).

---

## 5. Tests

| Suite | Where | Files | Tests (17 Nov 2026) | Run with |
|---|---|---:|---:|---|
| Server | `guardian/tests/`, `guardian/guardian/guardian_features/tests/` | 74 + 2 | 962 pass, 2 skipped | install venv: `python -m pytest -q tests guardian/guardian_features/tests` |
| Phone apps | `mobile/test/` | 20 | 302 pass | `flutter test` |
| Kotlin helpers | `src/test/kotlin/...` | 2 | NodeAddress, TunnelRoutes | Gradle unit tests |
| Extension | `extension/test/` | 3 | 3 pass | `node test/<file>` |
| Sentinel | `agent/tests/` | 5 | — | pytest |
| Corpus | `corpus/tests/` | 1 | — | pytest |

Tests are grouped by contract part (`test_part10_apps_open.py`, `test_part11_tiers.py`) or by module, all in one
flat folder.

---

## 6. Build and run

| Task | Command or file |
|---|---|
| Build, sign, publish both apps | `mobile/build.ps1 -Publish -Production` (release key from `%LOCALAPPDATA%\guardian-sentinel\release`) |
| Restart the node | `deploy/windows/restart-server.ps1` (elevated) |
| Start what is down | `deploy/windows/ensure-running.ps1` |
| Rename an app or the platform | `tools/rebrand.py` |
| Check testing-phase markers | `tools/testing_phase.py --check` |
| Back up | `python -m guardian.backup` |

---

## Appendix: file inventory

Generated 2026-11-17. "What it is" = the first line of the file's own docstring or header comment.

#### Core

`guardian/guardian/` · 19 files · 4,297 lines

| File | Lines | What it is |
|---|---:|---|
| `api.py` | 354 | Harbor API and dashboard. Keep port 8080 on your LAN / VPN only. |
| `backup.py` | 343 | Nightly copies of every database in DATA_DIR, and putting one back. |
| `brand.py` | 81 | Product names and the household's apps, in one place. |
| `config.py` | 235 | Runtime configuration, read from environment variables (see .env.example). |
| `content.py` | 235 | Fetch a site's front page (without running its scripts) and look for scam signatures. |
| `db.py` | 306 | SQLite storage. Allowed lookups are never logged; only blocks and holds are. |
| `demo.py` | 51 | Dashboard preview with sample data. No DNS, no WireGuard, no admin rights needed. |
| `dns_server.py` | 445 | Filtering DNS resolver (UDP + TCP). Forwards clean lookups to your upstream resolvers. |
| `domains.py` | 76 | Hostname normalization and registered-domain extraction. |
| `feeds.py` | 281 | Threat intelligence feeds (known-bad) and the popular-site list (known-fine). |
| `filescan.py` | 468 | Download guard: what a downloaded file is, and whether it is safe to keep. |
| `hardening.py` | 317 | Production hardening for the HTTP layer (Part 9, P2). Installed by guardian.api.create_app. |
| `heuristics.py` | 276 | Fast, offline scoring of a hostname. Runs on every unknown domain in well under a millisecond. |
| `llm.py` | 125 | Optional LLM second opinion for grey-zone sites. |
| `main.py` | 150 | Entry point: python -m guardian.main |
| `notify.py` | 50 | Push notifications to the trusted contact via ntfy (https://ntfy.sh or self-hosted). |
| `pipeline.py` | 242 | The tiered decision pipeline. |
| `rdap.py` | 49 | Domain registration age via RDAP (the modern replacement for WHOIS). |
| `wireguard.py` | 213 | WireGuard server for remote devices. |

#### Add-ons

`guardian/guardian/guardian_addons/` · 26 files · 9,395 lines

| File | Lines | What it is |
|---|---:|---|
| `accounts.py` | 557 | Accounts, onboarding and billing — the layer that turns one household into a product. |
| `admin.py` | 992 | Admin panel: train and manage the databases behind detection. |
| `api.py` | 282 | API routers for the browser extension and the phone app. |
| `appupdate.py` | 350 | Phone app releases: the node hosts APK revisions and linked phones update themselves. |
| `attackshape.py` | 237 | Attack-shape tagging. |
| `callers.py` | 98 | Caller reputation: the phone-number counterpart of the site verdict cache. |
| `categories.py` | 361 | Category blocking: ads and trackers, and adult content, for the whole household. |
| `circle.py` | 651 | Trusted circle: the people who verify for the protected person, and the numbers the phone's dashboard shows. |
| `clusters.py` | 358 | Takedown clustering — the backbone. |
| `corrections.py` | 296 | the loop that turns real-world snags into fixes. |
| `cues.py` | 320 | Scam-call cue engine. |
| `ingest.py` | 538 | Push-only ingest + Harbor back end. |
| `integrate.py` | 305 | Glue between the add-on routers and the real Harbor app objects. |
| `intel.py` | 404 | Threat intel: pull public spam-call and scam-site databases into the node, on a schedule. |
| `netwatch.py` | 199 | Network watch: which devices are on the home network, and a warning when a new one appears. |
| `partner.py` | 279 | Partner feed — what a carrier, credit union or MSP actually consumes. |
| `quicksetup.py` | 997 | Quick setup from anywhere (Part 5): live setup checklist, one-tap browser link, write-only settings, test alert, rest... |
| `redact.py` | 154 | Redaction at capture. |
| `replication.py` | 261 | Redundant nodes: the home PC and the deck hub show the same information, and either can serve a phone. |
| `sealed.py` | 97 | Sealed envelopes for capture submissions. |
| `shadow.py` | 201 | Shadow mode — score everything, block nothing, and keep the receipts. |
| `signals.py` | 269 | URL-only phishing signals — everything that can be judged before (or without) fetching a page. |
| `tactics.py` | 481 | Tactics training: learn what scammers say from public guidance, reviewed by a person before it counts. |
| `tokens.py` | 74 | Device tokens for the browser extension and the phone app. |
| `watch.py` | 410 | Early warnings: follow the places that report new scams first, and learn from them. |
| `webapp.py` | 224 | Harbor as a web app, for iPhones (and anything with a browser) without an App Store build. |

#### Features

`guardian/guardian/guardian_features/` · 44 files · 27,485 lines

| File | Lines | What it is |
|---|---:|---|
| `accounts.py` | 226 | Account takeover / SIM swap (area 3). |
| `advisor.py` | 1,570 | the AI that understands each member (Harbor 2, Part 4). |
| `advisor_actions.py` | 1,245 | Ask Harbor action cards: the Harbor AI carrying out protective requests for the member (Part 8, Module C). |
| `agents.py` | 463 | Agents (Harbor 2): AI assistants that buy things on a member's behalf, with their own identity and limits. |
| `ai.py` | 242 | Talks to the AI node on the home PC (RX 9070 XT) over Tailscale. |
| `api.py` | 340 | Mount every feature onto the existing Harbor FastAPI app. |
| `assurance.py` | 1,447 | "Protected" is a measurement, not a claim (Part 2 of the six-areas contract). |
| `bankhook.py` | 336 | Bank / card partner hook (Part 3: #2, B2B2C). |
| `breach.py` | 125 | Breach & identity alerts. |
| `brief.py` | 115 | Weekly local scam brief — 'what's hitting Huntsville / Alabama this week'. |
| `budget.py` | 859 | Budget (Harbor 2, Part 4): categories, monthly envelopes and the budget check every purchase goes through. |
| `cards.py` | 555 | Cards (Harbor 2): every card charge passes through the same approval check as every other purchase. |
| `certs.py` | 842 | HTTPS for the app without Tailscale (Part 9, module P1). |
| `checker.py` | 409 | 'Is this legit?' — one entry point for anything a person is unsure about. |
| `common.py` | 161 | Small helpers shared by the feature modules (no routes of its own). |
| `computers.py` | 232 | Remote-access interrupt (area 4) — the server side. |
| `covered.py` | 797 | Household-only lookups (Part 8B, module F): the consent layer that lets one family member run My exposure checks |
| `devices.py` | 601 | Home devices (area 1, light): who is on the network and is anything behaving oddly. |
| `dns_hook.py` | 82 | Feed habits from what Harbor already sees, without remembering where anyone went. |
| `docs.py` | 572 | Letters, bills and tax season — paper scams aimed at older adults. |
| `downloads.py` | 355 | Download guard, server half (#13): the record of what was downloaded, the family's decision, and the |
| `exposure.py` | 2,310 | My exposure (Part 7) — a self-check of where a family member's OWN information is exposed, and how to fix it. |
| `family.py` | 41 | Family protection dashboard — what the worried adult child sees. |
| `habits.py` | 225 | Habit learning & out-of-the-ordinary detection. |
| `identity.py` | 1,590 | Identity Shield (Part 8, module A): "is it really you?", "is it really them?", the official numbers, a |
| `kids.py` | 416 | gaming scams and surprise purchases (area 5). |
| `mailbox.py` | 765 | Mailbox connector (Part 3: #5) — read-only, processed on the home PC, nothing of the mail kept. |
| `marketplace.py` | 57 | Marketplace & rental checks — Facebook Marketplace, Craigslist, OfferUp, rental ads. |
| `mcp_server.py` | 452 | Harbor's MCP server: AI agents ask Harbor before they buy (mounted by agents.mount at POST /mcp). |
| `moneywatch.py` | 413 | Money watch (Part 3: #1 bank alerts, #3 gift cards / crypto ATMs, #4 people allowed near the money). |
| `netaudit.py` | 499 | Router audit (area 1, #16/#17): a read-only look at the home router through the UniFi API. |
| `payment_pause.py` | 126 | Payment pause — three quick questions before money leaves. |
| `people.py` | 825 | who is pretending to be you, who may help without deciding, how the family practises, and what |
| `purchases.py` | 1,703 | the approval engine (Harbor 2, Part 4). Every purchase asks Harbor first, whoever makes it. |
| `reach.py` | 175 | Reach (#28, #10): bring protection to phones Harbor cannot run an app on. |
| `recovery.py` | 122 | 'I got scammed' recovery mode. |
| `safeword.py` | 70 | Family safe word — a shared word to prove a caller really is family. |
| `scamwatch.py` | 1,372 | Scam watch (Part 8B, module E): spot a scam site before a family member reaches it. |
| `scanner.py` | 125 | Active scanning — the home PC does the heavy thinking in the background. |
| `shield_tools.py` | 1,698 | Identity Shield tools (Part 8, module B): protective checks on things that were sent TO a family member. |
| `store.py` | 98 | Small SQLite store for the feature add-ons. |
| `trail.py` | 1,763 | Email Trail — "Who has my email?" (Part 8B, module G). |
| `tunnel.py` | 851 | Home protection when away (Part 6): Harbor's own WireGuard tunnel on the home PC. |
| `vision.py` | 215 | Reading screenshots and photographed letters with the vision model on the home PC. |

#### Web pages

`guardian/guardian/static/` · 5 files · 6,630 lines

| File | Lines | What it is |
|---|---:|---|
| `admin.html` | 1,206 | Harbor Admin · ======================================================= QUICK SETUP |
| `app.html` | 4,439 | Harbor · not linked yet |
| `center.html` | 306 | Harbor — Operations |
| `index.html` | 421 | Harbor |
| `onboard.html` | 258 | Harbor — Set up |

#### Family page

`guardian/guardian/guardian_features/web/` · 1 files · 731 lines

| File | Lines | What it is |
|---|---:|---|
| `family.html` | 731 | Family protection · Harbor |

#### Flutter: lib

`mobile/lib/` · 41 files · 9,347 lines

| File | Lines | What it is |
|---|---:|---|
| `account_health.dart` | 129 | Area 3: account takeover and SIM swap, phone side. |
| `accounts_extras.dart` | 161 | Part 3 #5 and #7, under Protect → Your accounts: |
| `admin_api.dart` | 244 | Admin session for the dashboard/admin endpoints (detection log, overrides, lists, categories, callers, |
| `admin_tab.dart` | 715 | Admin tab: the full detection log, customization (overrides, custom lists, categories, caller overrides) |
| `api.dart` | 755 | Client for the Harbor API. Bearer token minted from the dashboard. |
| `apps.dart` | 110 | Build 17: two apps from one codebase. Harbor (lib/main.dart, the "security" flavor) keeps the phone safe; |
| `assurance.dart` | 408 | Part 2 (the assurance layer): "Protected" is a measurement the node makes, not a claim the phone assumes. |
| `caller_id.dart` | 47 | Bridge to the native caller-screening pieces. |
| `calls.dart` | 313 | One suspect call, kept only on this phone. The transcript is the *redacted* text listen-along heard |
| `check.dart` | 128 | Paste (or share in) a link or a whole message before acting on it. The wording is scored on the phone; |
| `circle.dart` | 436 | Where the phone mirrors its own member type (elder, teen, child…) so the Android cue engine can apply the |
| `computers_screen.dart` | 148 | Area 4: remote-access interrupt, phone side. |
| `corrections.dart` | 128 | tell the people running Harbor when it got something wrong, straight from where it |
| `cues.dart` | 136 | GENERATED by tools/gen_cues_dart.py from guardian/guardian/guardian_addons/cues.py. Do not edit. |
| `devices_screen.dart` | 238 | Area 1: devices on the home network, as the house resolver sees them. Rename is for everyone; |
| `docs_screens.dart` | 262 | Area 6: letters, bills and the people you pay. |
| `drills.dart` | 169 | Part 3 #27 family drills. Nothing is ever sent to the person being drilled: the verifier reads or shows the |
| `home_tab.dart` | 320 | Home: is this phone protected, what needs a person, and the week in numbers. |
| `install_card.dart` | 129 | Part 3 #11: the keep / delete card for an app that was just installed. InstallGuard.kt watched the install, |
| `kids.dart` | 177 | Area 5: a child's phone. |
| `learned_cues.dart` | 56 | Scam phrases learned on the node (tactics training) and approved by a person. Fetched on start and |
| `listen_along.dart` | 224 | Listen-along: the person puts the call on speaker; the phone's own speech |
| `main.dart` | 580 | Harbor (the "security" flavor). Harbor Money is lib/main_money.dart (build 17). |
| `main_money.dart` | 245 | Harbor Money (the "money" flavor, build 17): purchases checked before they happen, approvals with the fingerprint, |
| `messages.dart` | 197 | One message a connected app showed that read like a scam. Kept only on this phone, and deliberately |
| `money_screen.dart` | 123 | Part 3 #1/#3/#4, phone side of "Money": |
| `pairing.dart` | 559 | Parsed pairing / invite information from a deep link, SMS/email text, or typed code. |
| `phone_guard.dart` | 102 | Thin wrappers around the Android side of areas 3, 4 and 5 (SimCanary.kt, AccessibilityWatch.kt, the |
| `photo_check.dart` | 156 | Photograph a text, email, letter or bill and have the node's reader look at it (area 2 and area 6). |
| `protect_screen.dart` | 367 | Everyday safety tools, mirroring the web app's Protect tab: |
| `redact.dart` | 79 | GENERATED by tools/gen_redact_dart.py from guardian/guardian/guardian_addons/redact.py. Do not edit. |
| `router_screen.dart` | 77 | Part 3 #16/#17: the router checklist (admin). GET /api/f/net/audit → router_checks {id/name: {ok, why, fix}} |
| `scan.dart` | 42 | Ask for the camera, then scan one QR code. Returns its text, or null (with [problem] told why). |
| `session_submit.dart` | 126 | Sealed call sessions — the phone half of guardian_addons/sealed.py + ingest.py. |
| `settings_tab.dart` | 347 | Settings: link or join, protection setup, updates, privacy. |
| `testing_phase.dart` | 35 | [TESTING-PHASE] One switch for the off-site testing allowances in the app. |
| `theme.dart` | 376 | The shared states travel with the theme, so every screen speaks about loading, errors and "offline" the same way. |
| `transparency.dart` | 149 | Part 3 #32: what Harbor did in the last 30 days and what it keeps, from GET /api/f/transparency. |
| `update_dialog.dart` | 57 | The install dialog for a release from Harbor at home: this app's own update, or (build 17) Harbor |
| `updater.dart` | 207 | Self-update from the linked Harbor node. |
| `voicemail.dart` | 90 | Part 3 #9: a voicemail shared into the app ("Share" → Harbor from the voicemail or files app). |

#### Flutter: lib/g2

`mobile/lib/g2/` · 34 files · 11,715 lines

| File | Lines | What it is |
|---|---:|---|
| `agents.dart` | 210 | Harbor 2 — assistants (CONTRACT-PART4.md agents.py + the MCP server). An AI assistant that shops for the member |
| `ambient_pulse_shield.dart` | 128 | The ambient shield: one calm line at the top of Protect saying how things stand, with a soft breathing glow in |
| `ask.dart` | 169 | Harbor 2 — Ask Harbor (POST /api/f/advisor/ask): questions about the member's own budget, approvals, |
| `cards.dart` | 307 | Harbor 2 — cards (the sandbox issuer; CONTRACT-PART4.md cards.py). Virtual practice cards only: the phone never |
| `covered.dart` | 555 | Part 8B (CONTRACT-PART8B.md, Module F) - household-only lookups on the phone ("family checks"). |
| `decision.dart` | 213 | Harbor 2: how a purchase and its decision look everywhere (Today, Money, Family, Try a tap, "I'm about to buy"). |
| `explore.dart` | 288 | Harbor 2 — Explore (Harbor): the feature map (Calls & messages · Devices · Family · Assurance), every |
| `exposure.dart` | 1,035 | Part 7 (CONTRACT-PART7.md, phone): Protect → "My exposure", a self-check of the member's OWN exposed information with |
| `exposure_tools.dart` | 536 | Part 7 (CONTRACT-PART7.md, phone): the "Check it yourself" tools under My exposure. Each one runs ON THIS PHONE: |
| `family.dart` | 212 | Harbor 2 — Family: the trusted circle with each person's type and coverage, purchases waiting for this phone as a |
| `first_run.dart` | 270 | First run, in plain words: link this phone to Harbor at home → turn on the protections (each says what it does) |
| `home_tunnel.dart` | 424 | Part 6 (CONTRACT-PART6.md, phone): Protect → "Home protection when away". Harbor's own WireGuard tunnel carries the |
| `how_approvals.dart` | 119 | Harbor 2 — "How approvals work": the five levels, interactive. Drag the amount and watch the level change, using |
| `identity.dart` | 732 | Part 8 (CONTRACT-PART8.md, Module D) - Identity Shield on the phone: the hub (score, "is it really you?" set-up, every |
| `identity_tools.dart` | 784 | Part 8 (CONTRACT-PART8.md, Module D) - the Identity Shield tools on the phone. They check what someone SENT the member |
| `intervention_card.dart` | 83 | The intervention card: the one urgent thing, said plainly, with one clear next step. Used on Today when someone in |
| `levels.dart` | 71 | Harbor 2 (CONTRACT-PART4.md): the five approval levels, the heart of the product. One accent colour per |
| `manage_money.dart` | 98 | Harbor 2 — Explore → Manage → "Approvals and limits": the household admin's view of every waiting purchase and |
| `models.dart` | 292 | Harbor 2 data, read defensively from the node's replies (CONTRACT-PART4.md "Shared shapes"). The server |
| `money_app.dart` | 141 | Build 17: purchases, approvals, the budget, cards and assistants moved to their own app, Harbor Money. |
| `money_app_screens.dart` | 297 | Harbor Money's own screens (build 17): linking (borrowing Harbor's link, or an invite code), the Family |
| `money_hub.dart` | 457 | Harbor 2 — Money: envelopes (rings and bars, tap for the category), approvals (waiting + history with the level |
| `money_model.dart` | 122 | Harbor 2: everything the Today, Money and Family tabs show about approvals, budget, cards and assistants, |
| `onboarding.dart` | 218 | Harbor 2 — first launch after the update: the advisor's five questions (GET /api/f/advisor/onboarding; a bundled |
| `optout.dart` | 1,029 | Part 7B (CONTRACT-PART7B.md, phone): "Opt me out" — one place where a member asks every data broker to delete and |
| `presence.dart` | 278 | Part 8 (CONTRACT-PART8.md, Module D): "is it really you?" before anything that changes the member's identity |
| `protect_grid.dart` | 257 | Harbor 2 — Protect: every existing protection as a tile with a status dot and status badge (ON, CHECK, ALERT, TOOL). |
| `quick_actions.dart` | 355 | Harbor 2 — Explore → Manage → "Quick actions" (CONTRACT-PART5.md): setup from anywhere, in a tap. The live setup |
| `scamwatch.dart` | 284 | Part 8B (CONTRACT-PART8B.md, Module E) - Scam watch on the phone. |
| `shell.dart` | 116 | Harbor 2 shell. Build 17 split the app in two, four tabs each: Harbor (Today · Protect · Family · Explore) |
| `today.dart` | 324 | Harbor 2 — Today (Harbor): a greeting with the advisor's one-line briefing, the protection certificate |
| `trail.dart` | 547 | Part 8B (CONTRACT-PART8B.md, Module G) - Email Trail ("Who has my email") on the phone. |
| `ui.dart` | 685 | Harbor 2 UI kit: sleek, high-contrast, security-focused building blocks with instant tactile feedback, |
| `unlock.dart` | 79 | Harbor 2: the two things an approval needs from the phone itself. |

#### Kotlin (main)

`mobile/android/app/src/main/kotlin/com/guardian/securitycenter/` · 25 files · 3,838 lines

| File | Lines | What it is |
|---|---:|---|
| `AccessibilityWatch.kt` | 53 | Area 4, phone side. A scammer on the phone talks the person into "allow accessibility" for a remote-control |
| `AppLinks.kt` | 226 | Two apps, one codebase (build 17): Harbor (com.guardian.securitycenter, the "security" flavor) and |
| `CallerBridge.kt` | 22 | Single method channel shared by the Flutter side and the screening service. |
| `CryptoAtm.kt` | 165 | Part 3 #3: "Warn me near crypto ATMs". Scammers keep a person on the phone and walk them to a Bitcoin machine. |
| `Cues.kt` | 62 | GENERATED by tools/gen_cues_kotlin.py from guardian/guardian/guardian_addons/cues.py. Do not edit. |
| `GuardianApp.kt` | 15 | The app's process entry point. Part 6: Android's "Always-on VPN" can start the WireGuard library's VPN service in a |
| `HomeTunnel.kt` | 700 | Part 6 — "Home protection when away": Harbor's own WireGuard tunnel to the home PC, built on the official |
| `IdentityAlerts.kt` | 228 | Part 8 (CONTRACT-PART8.md, Module D) - "Is this really my grandson?" on the CLAIMED person's phone. |
| `InstallGuard.kt` | 160 | Part 3 #11: the app-install guard. When an app is installed or replaced, read ONLY that package's requested |
| `KidPatterns.kt` | 90 | Part 3 #25: grooming / exploitation patterns in a child's chat notifications — ONLY when the parent has given |
| `MainActivity.kt` | 343 | A FragmentActivity so local_auth can show the fingerprint / face prompt (Harbor 2 approvals). |
| `MessageWatch.kt` | 342 | Connected apps: Google Voice, text messages, WhatsApp, Messenger and the other apps a scammer can reach |
| `MoneyWatch.kt` | 150 | Part 3 #1/#3: bank, P2P and retailer notifications → money events. The notification of a bank or payment app |
| `NodeAddress.kt` | 40 | Which node addresses the app's own Kotlin HTTP helpers (PhoneAlerts.request, NodeCheck) may call: the same rule as |
| `PhoneAlerts.kt` | 134 | Plain-words local notifications for the phone-side watchers (accessibility grants, SIM changes, a child's |
| `PhoneChecks.kt` | 87 | Part 7 "My exposure" phone tools ("securitycenter/phonechecks"): |
| `PresenceKey.kt` | 159 | Part 8 (CONTRACT-PART8.md, Module D) - "is it really you?" for identity-sensitive actions. |
| `PurchaseAlerts.kt` | 190 | Harbor 2 (CONTRACT-PART4.md): a purchase waiting for this phone — the member's own L2, or an L3 when this phone is |
| `ScreeningService.kt` | 80 | Android hands every incoming call here before it rings (once the user grants |
| `SimCanary.kt` | 164 | Area 3, phone side: the SIM-swap canary. A thief who moves the person's number to another phone makes this |
| `SuspectCalls.kt` | 115 | Suspect calls, recorded the moment Android hands a call to the screening service. |
| `TeenCues.kt` | 58 | Part 3 #24: the teen cue pack. Cues.kt is generated from the node's cues.py and must not be edited, so the teen |
| `TunnelRoutes.kt` | 162 | AllowedIPs for the home tunnel, as plain math (no Android here, so it is unit-tested on the JVM: TunnelRoutesTest). |
| `UpdateInstaller.kt` | 52 | Hands a downloaded APK to Android's package installer. Android shows its own confirmation and, the |
| `VoicemailPlayer.kt` | 41 | Part 3 #9: plays a shared voicemail recording through the loudspeaker so the listen-along recogniser (microphone |

#### Browser extension

`extension/` · 13 files · 1,399 lines

| File | Lines | What it is |
|---|---:|---|
| `api.js` | 29 | Thin client for the Harbor API. Shared by background + popup + options. |
| `background.js` | 415 | Verdicts are cached per *host*, not per registered domain: on shared apexes (github.io, pages.dev, |
| `blocked.js` | 32 | Manifest V3 forbids inline scripts, so the block page logic lives here. |
| `carthash.js` | 153 | The cart hash, computed exactly the way the server computes it. Mirrors guardian_features/purchases.py cart_hash(): |
| `check-menu.js` | 37 | Right-click > "Check with Harbor" for selected text, links and pages. |
| `checkout.js` | 352 | Checkout guard: "Check purchases before I pay". |
| `content.js` | 87 | Looks at the page the way a careful person would, and reports what it sees. |
| `gpc.js` | 10 | Global Privacy Control, page side: navigator.globalPrivacyControl === true tells every site "do not sell or share |
| `link.js` | 49 | "Link this browser" from the Harbor admin panel (and the web app). Loaded ONLY on the Harbor origins listed in |
| `linkcheck.js` | 67 | "Link this browser" from the admin panel: who may hand the extension its server address and link code, and what |
| `options.js` | 46 | Manifest V3 forbids inline scripts, so the options logic lives here. |
| `popup.js` | 19 | Manifest V3 forbids inline scripts, so the popup logic lives here. |
| `trailalias.js` | 103 | "Use a Harbor alias for this site" (Email Trail). On a sign-up form's email field a small button offers a Harbor |

#### PC sentinel

`agent/sentinel/` · 10 files · 2,672 lines

| File | Lines | What it is |
|---|---:|---|
| `__main__.py` | 466 | Harbor desktop sentinel. |
| `baseline.py` | 111 | learn the person's normal, then notice deviations. |
| `capture.py` | 38 | Tier-2 capture — pixels, only of the remote tool's own window, only once per session. |
| `collector.py` | 376 | Tier-0 telemetry: what is always collected, with content stripped. |
| `config.py` | 69 | Agent configuration, stored at ~/.guardian-agent/config.json. |
| `downloads.py` | 752 | #13 download guard — the PC half. |
| `extensions.py` | 98 | #14 browser-extension audit (PC side). |
| `interrupt.py` | 397 | Area 4: the remote-access interrupt (PC side). |
| `rules.py` | 165 | Hard rules + site categories. |
| `session.py` | 200 | A session is everything that happened between the first trigger and the point where things go quiet. |

#### Analysis

`analysis/` · 3 files · 228 lines

| File | Lines | What it is |
|---|---:|---|
| `derive.py` | 162 | Open envelopes, derive patterns, propose weights. Offline only. |
| `keygen.py` | 35 | Generate the analysis keypair. Run ONCE, on the analysis machine, never on the VPS. |
| `upload.py` | 31 | Push derived, content-free patterns to the dashboard. |

#### Corpus harness

`corpus/` · 3 files · 594 lines

| File | Lines | What it is |
|---|---:|---|
| `__main__.py` | 172 | Accuracy harness CLI. |
| `feeds.py` | 176 | Feed pullers for the accuracy harness. |
| `scoring.py` | 246 | Scoring + metrics for the accuracy harness. |

#### Tools

`tools/` · 6 files · 1,871 lines

| File | Lines | What it is |
|---|---:|---|
| `advisor_eval.py` | 562 | Live evaluation of the Harbor 2 advisor on the home PC's GPU. |
| `build_exposure_catalog.py` | 758 | Build guardian/guardian/guardian_features/data/exposure_catalog.json (Part 7 "My exposure"). |
| `guardian_mcp_stdio.py` | 132 | Harbor MCP stdio shim: lets a desktop AI host that only runs local (stdio) MCP servers talk to Harbor. |
| `rebrand.py` | 214 | Rename an app everywhere people read its name. One command, reviewed as one git diff. |
| `rotate_secrets.py` | 117 | Rotate Harbor secrets that CAN be rotated safely, and print exactly what changed. |
| `testing_phase.py` | 88 | Testing-phase allowances: list them, and refuse to package while any is switched on. |

#### Deploy (Windows)

`deploy/windows/` · 9 files · 1,039 lines

| File | Lines | What it is |
|---|---:|---|
| `ensure-running.ps1` | 88 | start the Harbor server and the sentinel if they are not already running. |
| `firewall.ps1` | 9 | run from an ELEVATED PowerShell once. Opens the resolver and the Harbor to the |
| `install.ps1` | 120 | Harbor on the home PC (Windows 11), re-runnable. Mirrors the deckd-ml installer. |
| `launch.py` | 67 | Windows launcher for the scheduled tasks. Scheduled tasks cannot set environment variables, so this |
| `README.md` | 46 | Harbor on the home PC (Windows 11) |
| `remove-tunnel.ps1` | 213 | undo setup-tunnel.ps1 (steps 2 to 5): turn Harbor's home tunnel off on this PC. |
| `restart-server.ps1` | 49 | restart the Harbor server that the "guardian-server" task runs as SYSTEM, and prove it. |
| `setup-tunnel.ps1` | 409 | Home protection when away (Part 6): set up Harbor's own WireGuard tunnel on this PC. |
| `stop-guardian-server.ps1` | 38 | Stops the Harbor server on this PC: ends the guardian-server scheduled task, kills whatever listens on its port, and ... |
