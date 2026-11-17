# Harbor — current structure vs proposed structure

As of **2026-11-17** (release 0.4.0, build 18). Compares [`STRUCTURE-CURRENT.md`](STRUCTURE-CURRENT.md) (what is
there) with [`RESTRUCTURE.md`](RESTRUCTURE.md) (what is proposed). Nothing here has been changed in the code.

**The difference in one line:** today a file's folder says *which wave built it* (core → add-ons → features,
`lib` → `lib/g2`); in the proposal it says *what the file does* (one of seven domains), and each app is built only
from the domains it uses.

---

## 1. Summary

| Aspect | Current | Proposed | What it changes for the work |
|---|---|---|---|
| How code is grouped | By build wave: `guardian/*.py`, `guardian_addons/`, `guardian_features/`; `lib/`, `lib/g2/` | By domain: engine, protect, identity, circle, money, home, assist (+ platform), the same names on every side | "Where is the circle code?" has one answer instead of three folders |
| Inside a feature | One file holds schema, SQL, rules and routes (up to 2,310 lines) | `routes.py` → `service.py` → `store.py` per domain, big domains split into `areas/` | Rules can be tested without a web app or database; files shrink |
| Wiring | `integrate.install()` + 27-entry `AREA_MODULES` tuple, order-dependent, shared `deps` dict | `app.py` mounts `platform` + each domain; a typed `NodeContext`; dependencies declared | No hidden mount order; a missing dependency is an error, not a `KeyError` at request time |
| API paths | 394 operations; 216 under `/api/f/`; app ownership only in `MONEY_PATHS` | Same paths kept; OpenAPI tags = domains; each domain declares its app | No client breaks; the tier check follows the domain |
| API clients | Hand-written: `api.dart` (755 lines), `admin_api.dart`, `app.html` `api()`, extension `call()` | Generated from OpenAPI for Dart and JS | A wrong path or field fails at build time, not on a phone |
| Databases | `guardian.db` + `features.db`, each one shared connection, no schema version | One `Database` layer, a connection per request (WAL), numbered migrations per domain; the two files kept | Closes the shared-connection item of the 30 Sep security review; schema changes are recorded |
| Web apps | `app.html`, 4,439 lines, both apps, money mode by `data-app` | `web/app/` and `web/money/`, each its own shell; shared `web/shared/` (tokens, ui, api) | Each web app loads only its own code; edits touch small files |
| Other web pages | `static/` plus `guardian_features/web/family.html` | All under `web/<page>/` | One place for every page the node serves |
| Phone apps | Two entry points over shared `lib/` + `lib/g2/` | `core/`, `domains/<x>/`, `apps/harbor/`, `apps/money/` | The Money app cannot import protection screens (checked by a test) |
| Android native | 25 Kotlin files in `src/main`, shipped in both APKs | 6 in `main`, 18 in `security`, 1 in `money` | The Money APK stops carrying 2,813 lines of protection code |
| Look and feel | Colours restated in `theme.dart` and each HTML page | One token source generates `theme.dart` colours and `tokens.css` | Web and phones stay the same colour after a rebrand |
| Tests | 74 server files in one flat folder, grouped by contract part | Tests next to their domain; plus a route snapshot and import-boundary tests | A move that drops a route or crosses a domain fails a test |

---

## 2. Back end: from layers to domains

### Where each proposed domain's code lives today

Lines are today's lines of the files that move into each domain (from the mapping in section 7).

| Proposed domain | Files | Lines today | Spread across today |
|---|---:|---:|---|
| **platform** | 27 | 8,897 | core 9 · add-ons 11 · features 3 · static pages 4 |
| **identity** | 6 | 8,384 | features 6 |
| **engine** | 25 | 6,383 | core 9 · add-ons 12 · features 4 |
| **protect** | 17 | 5,691 | features 17 |
| **home** | 7 | 4,202 | core 1 · add-ons 2 · features 4 |
| **money** | 5 | 4,032 | features 5 |
| **circle** | 5 | 3,695 | add-ons 1 · features 3 · features/web 1 |
| **assist** | 2 | 2,815 | features 2 |
| both web apps (`app.html`) | 1 | 4,439 | static 1 → splits into `web/app`, `web/money`, `web/shared` |

Read across a row: **engine**, **platform** and **home** each draw on three layers today, which is where finding
code costs the most. **money**, **identity**, **protect** and **assist** already sit in one layer and mostly need
splitting inside their large files, not gathering.

### Start-up

| Step | Current | Proposed |
|---|---|---|
| Entry | `launch.py` → `guardian.main` | Unchanged |
| App object | `api.create_app(Context)` | `app.create_app(NodeContext)` |
| Add-ons | `integrate.install()`: 13 `mount_*` calls, each passed `ctx.db.conn_shared` | `platform` mounts its own parts (admin, releases, accounts, partner, ingest, replication, webapp) |
| Features | `mount_features()`: second database, `deps` dict, 27 modules in tuple order onto one router | Each domain package exposes `ROUTER`, `SERVICE`, `MIGRATIONS`; `app.py` mounts them in dependency order it computes |
| Tier check | `gate_money_routes()` walks the router for `MONEY_PATHS` | Each domain declares its app; `platform/tiers.py` gates the whole domain router |

### Inside a large file, before and after

Example: `guardian_features/purchases.py`, 1,703 lines today.

| Current (one file) | Proposed (`domains/money/`) |
|---|---|
| Schema string + `ensure()` at mount | `migrations/0001_purchases.sql` |
| SQL queries spread through the rules | `store.py`: `purchase_requests`, `purchase_policy` and their queries |
| Levels, `evaluate`, `verify`, cart hash, the AI raise | `service.py`: the rules, no FastAPI, no SQL |
| `/api/f/purchases*` handlers inside `mount(r, deps)` | `routes.py`: thin handlers calling the service |
| Reads other modules' tables through `deps["store"]` | Calls `money.agents` / `circle.people` services only |

### Data

| | Current | Proposed |
|---|---|---|
| Files | `guardian.db`, `features.db` | The same two files (merging is a separate, later decision) |
| Connections | One shared connection per file, `check_same_thread=False`, used from the thread pool | One per request, WAL mode, a write lock |
| Schema | `CREATE TABLE IF NOT EXISTS` + ad hoc `ALTER TABLE` | Numbered `.sql` migrations per domain + a `schema_version` table |
| Who may touch a table | Any module (through `deps["store"]` or `conn_shared`) | Only its domain's `store.py` (checked by the import-boundary test) |

---

## 3. Web front end

| | Current | Proposed |
|---|---|---|
| Harbor `/app` | `static/app.html` (4,439 lines), all views | `web/app/index.html` + `app.js` + `views/{home,check,protect,identity,circle,more}.js` |
| Harbor Money `/app/money` | The same `app.html`, `data-app="money"`, other tabs hidden | `web/money/index.html` + `money.js` + `views/{approvals,budget,cards,assistants,circle,more}.js` |
| Shared code | Copied inside each page | `web/shared/ui.js`, `api.js` (generated), `tokens.css` |
| Admin / family / center / onboard / landing | `static/*.html` and `guardian_features/web/family.html` | `web/admin/`, `web/family/`, `web/center/`, `web/onboard/`, `web/landing/` |
| Build step | None | None (native ES modules); a bundler is an open decision |
| Service worker | One, caches both shells from one file | One, with each app's own file list |
| Tests | `test_webapp.py` reads `static/app.html` and searches its text | Reads the new files; route checks run against the generated client |

---

## 4. Phone apps

### Flutter folders

| Current folder | Files | Lines | → | Proposed folder | Files | Lines |
|---|---:|---:|---|---|---:|---:|
| `lib/` (wave 1) | 41 | 9,347 | | `core/` | 15 | 3,996 |
| `lib/g2/` (wave 2) | 34 | 11,715 | | `domains/identity/` | 9 | 5,508 |
| | | | | `domains/protect/` | 20 | 3,406 |
| | | | | `domains/money/` | 9 | 1,720 |
| | | | | `domains/circle/` | 5 | 1,308 |
| | | | | `domains/assist/` | 3 | 742 |
| | | | | `domains/home/` | 3 | 739 |
| | | | | `apps/harbor/` | 8 | 2,960 |
| | | | | `apps/money/` | 3 | 683 |
| **Total** | **75** | **21,062** | | **Total** | **75** | **21,062** |

The same 75 files and lines, regrouped. The line counts change only when `api.dart` and `admin_api.dart` are
replaced by the generated client.

### What each app is built from

| | Current | Proposed |
|---|---|---|
| Harbor | `main.dart` → anything in `lib/` and `lib/g2/` | `apps/harbor/` + `core/` + protect, identity, circle, home, assist (+ money's "waiting purchases" model for the Today card) |
| Harbor Money | `main_money.dart` → anything in `lib/` and `lib/g2/` | `apps/money/` + `core/` + money, circle, assist |
| Enforced by | Nothing (convention) | A Dart test that fails on a forbidden import |

### Android native (Kotlin)

| Source set | Current | Proposed | Lines |
|---|---|---|---:|
| `src/main/kotlin` (both APKs) | 25 files, 3,838 lines | 6 files: `AppLinks`, `GuardianApp`, `MainActivity`, `NodeAddress`, `PresenceKey`, `UpdateInstaller` | 835 |
| `src/security/kotlin` (Harbor only) | none | 18 files: call screening, message and money watch, tunnel, SIM canary, install guard, kids, identity alerts ... | 2,813 |
| `src/money/kotlin` (Harbor Money only) | none | `PurchaseAlerts` | 190 |

`AppLinks.kt` stays shared because each app holds one side of the hand-off (borrowing the link, opening the other
app at a screen). Whether parts of it can move into the two flavours is checked during the move.

---

## 5. What does not change

| Thing | Stays |
|---|---|
| Android application ids | `com.guardian.securitycenter`, `com.guardian.money` |
| Route paths and fields | Every current path; new ones only added |
| Python import name | `guardian` |
| Database files and table names | `guardian.db`, `features.db`, every table |
| Protocol names | `X-Guardian-*` headers, `Guardian/...` User-Agents and mail labels, `guardian://` links |
| Install | `D:\Guardian\sentinel`, tasks `guardian-server` / `guardian-sentinel`, `server.env` |
| Signing | The release key and `build.ps1 -Publish` path |
| Names people see | Harbor and Harbor Money (from `brand.json`) |

---

## 6. Judgement calls in the mapping

These placements are reasonable either way. They are listed so they can be decided once, not argued file by file.

| File | Placed in | Could also go in | Reason for the placement |
|---|---|---|---|
| `moneywatch.py`, `bankhook.py`, `MoneyWatch.kt` | protect | money | They stay on in every tier (the tier gate leaves them open), so they are protections |
| `breach.py` | protect | identity | Leak alerts run from the watch list, beside the other alerts |
| `assurance.py` | circle | platform | It measures every area, and the family reads the result |
| `scamwatch.py` | protect | identity | Lookalike-domain watch blocks sites; it reads identity's tools |
| `intervention_card.dart` | circle | apps/harbor | It shows a circle member's urgent request |
| `onboarding.dart` (advisor questions) | assist | apps/harbor | The questions feed the advisor's profile |
| `SimCanary.kt`, `PhoneChecks.kt` | identity (Harbor flavour) | protect | SIM swap and phone checks are account takeover / exposure tools |
| `guardian_addons/api.py` | split | platform | It holds the extension's and the phone's routes; each moves to the domain it serves |

---

## 7. File-by-file mapping

Generated from the files on 2026-11-17. Every current file is listed once. "Proposed place" follows
[`RESTRUCTURE.md`](RESTRUCTURE.md) sections 4 and 5; `areas/` means the file moves whole first and is split into
routes / service / store after.

### Back end and web pages

| Current file | Lines | Domain | Proposed place (under `guardian/guardian/`) |
|---|---:|---|---|
| `api.py` | 354 | platform | `app.py + platform/` |
| `backup.py` | 343 | platform | `platform/backup.py` |
| `brand.py` | 81 | platform | `platform/tiers.py` |
| `config.py` | 235 | platform | `platform/config.py` |
| `content.py` | 235 | engine | `engine/pipeline/content.py` |
| `db.py` | 306 | platform | `platform/db.py (one Database, migrations)` |
| `demo.py` | 51 | platform | `platform/demo.py` |
| `dns_server.py` | 445 | engine | `engine/dns/server.py` |
| `domains.py` | 76 | engine | `engine/dns/names.py` |
| `feeds.py` | 281 | engine | `engine/feeds/feeds.py` |
| `filescan.py` | 468 | engine | `engine/pipeline/filescan.py` |
| `hardening.py` | 317 | platform | `platform/hardening.py` |
| `heuristics.py` | 276 | engine | `engine/pipeline/heuristics.py` |
| `llm.py` | 125 | engine | `engine/ai/llm.py` |
| `main.py` | 150 | platform | `main.py (unchanged)` |
| `notify.py` | 50 | platform | `platform/notify.py` |
| `pipeline.py` | 242 | engine | `engine/pipeline/pipeline.py` |
| `rdap.py` | 49 | engine | `engine/feeds/rdap.py` |
| `wireguard.py` | 213 | home | `domains/home/areas/wireguard.py` |
| `guardian_addons/accounts.py` | 557 | platform | `platform/accounts/` |
| `guardian_addons/admin.py` | 992 | platform | `platform/admin/` |
| `guardian_addons/api.py` | 282 | platform | `split: extension + phone routes into their domains` |
| `guardian_addons/appupdate.py` | 350 | platform | `platform/releases/` |
| `guardian_addons/attackshape.py` | 237 | engine | `engine/calls/attackshape.py` |
| `guardian_addons/callers.py` | 98 | engine | `engine/calls/callers.py` |
| `guardian_addons/categories.py` | 361 | engine | `engine/dns/categories.py` |
| `guardian_addons/circle.py` | 651 | circle | `domains/circle/ (routes, service, store)` |
| `guardian_addons/clusters.py` | 358 | platform | `platform/ingest/clusters.py` |
| `guardian_addons/corrections.py` | 296 | engine | `engine/feeds/corrections.py` |
| `guardian_addons/cues.py` | 320 | engine | `engine/calls/cues.py` |
| `guardian_addons/ingest.py` | 538 | platform | `platform/ingest/` |
| `guardian_addons/integrate.py` | 305 | platform | `app.py (replaced by NodeContext + domain mounting)` |
| `guardian_addons/intel.py` | 404 | engine | `engine/feeds/intel.py` |
| `guardian_addons/netwatch.py` | 199 | home | `domains/home/areas/netwatch.py` |
| `guardian_addons/partner.py` | 279 | platform | `platform/partner/` |
| `guardian_addons/quicksetup.py` | 997 | home | `domains/home/areas/quicksetup.py` |
| `guardian_addons/redact.py` | 154 | engine | `engine/sealing/redact.py` |
| `guardian_addons/replication.py` | 261 | platform | `platform/replication/` |
| `guardian_addons/sealed.py` | 97 | engine | `engine/sealing/sealed.py` |
| `guardian_addons/shadow.py` | 201 | engine | `engine/pipeline/shadow.py` |
| `guardian_addons/signals.py` | 269 | engine | `engine/signals/signals.py` |
| `guardian_addons/tactics.py` | 481 | engine | `engine/feeds/tactics.py` |
| `guardian_addons/tokens.py` | 74 | platform | `platform/auth.py` |
| `guardian_addons/watch.py` | 410 | engine | `engine/feeds/watch.py` |
| `guardian_addons/webapp.py` | 224 | platform | `platform/webapp/` |
| `guardian_features/accounts.py` | 226 | identity | `domains/identity/areas/takeover.py` |
| `guardian_features/advisor.py` | 1,570 | assist | `domains/assist/areas/advisor.py` |
| `guardian_features/advisor_actions.py` | 1,245 | assist | `domains/assist/areas/advisor_actions.py` |
| `guardian_features/agents.py` | 463 | money | `domains/money/areas/agents.py` |
| `guardian_features/ai.py` | 242 | engine | `engine/ai/node.py` |
| `guardian_features/api.py` | 340 | platform | `app.py (AREA_MODULES loop replaced by domain mounting)` |
| `guardian_features/assurance.py` | 1,447 | circle | `domains/circle/areas/assurance.py` |
| `guardian_features/bankhook.py` | 336 | protect | `domains/protect/areas/bankhook.py` |
| `guardian_features/breach.py` | 125 | protect | `domains/protect/areas/breach.py` |
| `guardian_features/brief.py` | 115 | protect | `domains/protect/areas/brief.py` |
| `guardian_features/budget.py` | 859 | money | `domains/money/areas/budget.py` |
| `guardian_features/cards.py` | 555 | money | `domains/money/areas/cards.py` |
| `guardian_features/certs.py` | 842 | home | `domains/home/areas/certs.py` |
| `guardian_features/checker.py` | 409 | engine | `engine/pipeline/checker.py` |
| `guardian_features/common.py` | 161 | platform | `platform/auth.py + platform/tiers.py` |
| `guardian_features/computers.py` | 232 | protect | `domains/protect/areas/computers.py` |
| `guardian_features/covered.py` | 797 | identity | `domains/identity/areas/covered.py` |
| `guardian_features/devices.py` | 601 | home | `domains/home/areas/devices.py` |
| `guardian_features/dns_hook.py` | 82 | engine | `engine/dns/habits_hook.py` |
| `guardian_features/docs.py` | 572 | protect | `domains/protect/areas/docs.py` |
| `guardian_features/downloads.py` | 355 | protect | `domains/protect/areas/downloads.py` |
| `guardian_features/exposure.py` | 2,310 | identity | `domains/identity/areas/exposure.py` |
| `guardian_features/family.py` | 41 | circle | `domains/circle/areas/family.py` |
| `guardian_features/habits.py` | 225 | protect | `domains/protect/areas/habits.py` |
| `guardian_features/identity.py` | 1,590 | identity | `domains/identity/areas/identity.py` |
| `guardian_features/kids.py` | 416 | protect | `domains/protect/areas/kids.py` |
| `guardian_features/mailbox.py` | 765 | protect | `domains/protect/areas/mailbox.py` |
| `guardian_features/marketplace.py` | 57 | protect | `domains/protect/areas/marketplace.py` |
| `guardian_features/mcp_server.py` | 452 | money | `domains/money/mcp.py` |
| `guardian_features/moneywatch.py` | 413 | protect | `domains/protect/areas/moneywatch.py` |
| `guardian_features/netaudit.py` | 499 | home | `domains/home/areas/netaudit.py` |
| `guardian_features/payment_pause.py` | 126 | protect | `domains/protect/areas/payment_pause.py` |
| `guardian_features/people.py` | 825 | circle | `domains/circle/areas/people.py` |
| `guardian_features/purchases.py` | 1,703 | money | `domains/money/areas/purchases.py` |
| `guardian_features/reach.py` | 175 | protect | `domains/protect/areas/reach.py` |
| `guardian_features/recovery.py` | 122 | protect | `domains/protect/areas/recovery.py` |
| `guardian_features/safeword.py` | 70 | protect | `domains/protect/areas/safeword.py` |
| `guardian_features/scamwatch.py` | 1,372 | protect | `domains/protect/areas/scamwatch.py` |
| `guardian_features/scanner.py` | 125 | engine | `engine/pipeline/scanner.py` |
| `guardian_features/shield_tools.py` | 1,698 | identity | `domains/identity/areas/shield_tools.py` |
| `guardian_features/store.py` | 98 | platform | `platform/db.py (merged into one Database)` |
| `guardian_features/trail.py` | 1,763 | identity | `domains/identity/areas/trail.py` |
| `guardian_features/tunnel.py` | 851 | home | `domains/home/areas/tunnel.py` |
| `guardian_features/vision.py` | 215 | protect | `domains/protect/areas/vision.py` |
| `guardian_features/web/family.html` | 731 | circle | `web/family/` |
| `static/admin.html` | 1,206 | platform | `web/admin/` |
| `static/app.html` | 4,439 | both apps | `web/app/ + web/money/ + web/shared/` |
| `static/center.html` | 306 | platform | `web/center/` |
| `static/index.html` | 421 | platform | `web/landing/` |
| `static/onboard.html` | 258 | platform | `web/onboard/` |

### Phone apps (Flutter)

| Current file | Lines | Proposed place (under `mobile/lib/`) |
|---|---:|---|
| `account_health.dart` | 129 | `domains/identity/screens/account_health.dart` |
| `accounts_extras.dart` | 161 | `domains/identity/screens/accounts_extras.dart` |
| `admin_api.dart` | 244 | `core/api/admin_api.dart` |
| `admin_tab.dart` | 715 | `apps/harbor/admin/admin_tab.dart` |
| `api.dart` | 755 | `core/api/api.dart` (generated client replaces it) |
| `apps.dart` | 110 | `core/apps/apps.dart` |
| `assurance.dart` | 408 | `domains/circle/screens/assurance.dart` |
| `caller_id.dart` | 47 | `domains/protect/screens/caller_id.dart` |
| `calls.dart` | 313 | `domains/protect/screens/calls.dart` |
| `check.dart` | 128 | `domains/protect/screens/check.dart` |
| `circle.dart` | 436 | `domains/circle/screens/circle.dart` |
| `computers_screen.dart` | 148 | `domains/protect/screens/computers_screen.dart` |
| `corrections.dart` | 128 | `core/support/corrections.dart` |
| `cues.dart` | 136 | `domains/protect/data/cues.dart` (generated) |
| `devices_screen.dart` | 238 | `domains/home/screens/devices_screen.dart` |
| `docs_screens.dart` | 262 | `domains/protect/screens/docs_screens.dart` |
| `drills.dart` | 169 | `domains/circle/screens/drills.dart` |
| `home_tab.dart` | 320 | `apps/harbor/home_tab.dart` |
| `install_card.dart` | 129 | `domains/protect/widgets/install_card.dart` |
| `kids.dart` | 177 | `domains/protect/screens/kids.dart` |
| `learned_cues.dart` | 56 | `domains/protect/data/learned_cues.dart` |
| `listen_along.dart` | 224 | `domains/protect/screens/listen_along.dart` |
| `main.dart` | 580 | `apps/harbor/main.dart` |
| `main_money.dart` | 245 | `apps/money/main.dart` |
| `messages.dart` | 197 | `domains/protect/screens/messages.dart` |
| `money_screen.dart` | 123 | `domains/money/screens/money_screen.dart` |
| `pairing.dart` | 559 | `core/link/pairing.dart` |
| `phone_guard.dart` | 102 | `domains/protect/data/phone_guard.dart` |
| `photo_check.dart` | 156 | `domains/protect/screens/photo_check.dart` |
| `protect_screen.dart` | 367 | `domains/protect/screens/protect_screen.dart` |
| `redact.dart` | 79 | `domains/protect/data/redact.dart` (generated) |
| `router_screen.dart` | 77 | `domains/home/screens/router_screen.dart` |
| `scan.dart` | 42 | `core/link/scan.dart` |
| `session_submit.dart` | 126 | `domains/protect/data/session_submit.dart` |
| `settings_tab.dart` | 347 | `apps/harbor/settings_tab.dart` |
| `testing_phase.dart` | 35 | `core/testing_phase.dart` |
| `theme.dart` | 376 | `core/ui/theme.dart` |
| `transparency.dart` | 149 | `core/support/transparency.dart` |
| `update_dialog.dart` | 57 | `core/update/update_dialog.dart` |
| `updater.dart` | 207 | `core/update/updater.dart` |
| `voicemail.dart` | 90 | `domains/protect/screens/voicemail.dart` |
| `g2/agents.dart` | 210 | `domains/money/screens/agents.dart` |
| `g2/ambient_pulse_shield.dart` | 128 | `domains/protect/widgets/ambient_pulse_shield.dart` |
| `g2/ask.dart` | 169 | `domains/assist/screens/ask.dart` |
| `g2/cards.dart` | 307 | `domains/money/screens/cards.dart` |
| `g2/covered.dart` | 555 | `domains/identity/screens/covered.dart` |
| `g2/decision.dart` | 213 | `domains/money/widgets/decision.dart` |
| `g2/explore.dart` | 288 | `apps/harbor/explore.dart` |
| `g2/exposure.dart` | 1,035 | `domains/identity/screens/exposure.dart` |
| `g2/exposure_tools.dart` | 536 | `domains/identity/screens/exposure_tools.dart` |
| `g2/family.dart` | 212 | `domains/circle/screens/family.dart` |
| `g2/first_run.dart` | 270 | `apps/harbor/first_run.dart` |
| `g2/home_tunnel.dart` | 424 | `domains/home/screens/home_tunnel.dart` |
| `g2/how_approvals.dart` | 119 | `domains/money/screens/how_approvals.dart` |
| `g2/identity.dart` | 732 | `domains/identity/screens/identity.dart` |
| `g2/identity_tools.dart` | 784 | `domains/identity/screens/identity_tools.dart` |
| `g2/intervention_card.dart` | 83 | `domains/circle/widgets/intervention_card.dart` |
| `g2/levels.dart` | 71 | `domains/money/widgets/levels.dart` |
| `g2/manage_money.dart` | 98 | `domains/money/screens/manage_money.dart` |
| `g2/models.dart` | 292 | `core/api/models.dart` (shared shapes) |
| `g2/money_app.dart` | 141 | `apps/money/shell.dart` |
| `g2/money_app_screens.dart` | 297 | `apps/money/money_app_screens.dart` |
| `g2/money_hub.dart` | 457 | `domains/money/screens/money_hub.dart` |
| `g2/money_model.dart` | 122 | `domains/money/data/money_model.dart` |
| `g2/onboarding.dart` | 218 | `domains/assist/screens/onboarding.dart` |
| `g2/optout.dart` | 1,029 | `domains/identity/screens/optout.dart` |
| `g2/presence.dart` | 278 | `core/auth/presence.dart` |
| `g2/protect_grid.dart` | 257 | `domains/protect/widgets/protect_grid.dart` |
| `g2/quick_actions.dart` | 355 | `domains/assist/widgets/quick_actions.dart` |
| `g2/scamwatch.dart` | 284 | `domains/protect/screens/scamwatch.dart` |
| `g2/shell.dart` | 116 | `apps/harbor/shell.dart` |
| `g2/today.dart` | 324 | `apps/harbor/today.dart` |
| `g2/trail.dart` | 547 | `domains/identity/screens/trail.dart` |
| `g2/ui.dart` | 685 | `core/ui/ui.dart` |
| `g2/unlock.dart` | 79 | `core/auth/unlock.dart` |

### Android native (Kotlin)

| Current file (`src/main/kotlin/...`) | Lines | Proposed source set | Used by |
|---|---:|---|---|
| `AccessibilityWatch.kt` | 53 | `src/security/kotlin` | protect |
| `AppLinks.kt` | 226 | `src/main/kotlin` | both apps (each side of the hand-off) |
| `CallerBridge.kt` | 22 | `src/security/kotlin` | protect |
| `CryptoAtm.kt` | 165 | `src/security/kotlin` | protect |
| `Cues.kt` | 62 | `src/security/kotlin` | protect (generated) |
| `GuardianApp.kt` | 15 | `src/main/kotlin` | both apps |
| `HomeTunnel.kt` | 700 | `src/security/kotlin` | home |
| `IdentityAlerts.kt` | 228 | `src/security/kotlin` | identity |
| `InstallGuard.kt` | 160 | `src/security/kotlin` | protect |
| `KidPatterns.kt` | 90 | `src/security/kotlin` | protect |
| `MainActivity.kt` | 343 | `src/main/kotlin` | both apps |
| `MessageWatch.kt` | 342 | `src/security/kotlin` | protect |
| `MoneyWatch.kt` | 150 | `src/security/kotlin` | protect (money watch) |
| `NodeAddress.kt` | 40 | `src/main/kotlin` | both apps |
| `PhoneAlerts.kt` | 134 | `src/security/kotlin` | protect |
| `PhoneChecks.kt` | 87 | `src/security/kotlin` | identity |
| `PresenceKey.kt` | 159 | `src/main/kotlin` | both apps (approvals need it) |
| `PurchaseAlerts.kt` | 190 | `src/money/kotlin` | money |
| `ScreeningService.kt` | 80 | `src/security/kotlin` | protect |
| `SimCanary.kt` | 164 | `src/security/kotlin` | identity |
| `SuspectCalls.kt` | 115 | `src/security/kotlin` | protect |
| `TeenCues.kt` | 58 | `src/security/kotlin` | protect |
| `TunnelRoutes.kt` | 162 | `src/security/kotlin` | home |
| `UpdateInstaller.kt` | 52 | `src/main/kotlin` | both apps |
| `VoicemailPlayer.kt` | 41 | `src/security/kotlin` | protect |
