# Harbor restructure plan — front end and back end

Status: **proposal**, written 2026-11-17 after release 0.4.0 (build 18). Nothing in this plan has been done yet.

**In one line:** organise the code by *what it does* (seven domains, the same on the server and in every app)
instead of *when it was built* (`guardian_addons` → `guardian_features` → `g2`), so that each app is built only
from the domains it uses and no single file holds a whole product.

---

## 1. Where things stand

The code grew in waves. Each wave added a new folder instead of extending the last one, so the folder a file
lives in says *which wave* wrote it, not *what it is for*.

### Back end (Python, `guardian/guardian/`)

| Layer today | Files | Lines | What is in it |
|---|---:|---:|---|
| Core (`guardian/*.py`) | 20 | 4,299 | DNS server, decision pipeline, feeds, SQLite `db.py`, FastAPI `api.py`, backup, hardening |
| Add-ons (`guardian_addons/`) | 27 | 9,410 | Extension and phone APIs, circle, accounts and billing, admin, quick setup, releases, intel, partner feed, ingest |
| Features (`guardian_features/`) | 45 | 27,489 | Every protection area from Part 1 on: identity, exposure, trail, purchases, budget, cards, assurance, tunnel, certs... |

Problems this causes:

* **Placed by history, not by subject.** The trusted circle lives in `guardian_addons/circle.py`, but the people
  around it (`people.py`, `covered.py`, `family.py`) live in `guardian_features/`. Accounts *for households*
  (`guardian_addons/accounts.py`) and account *takeover* (`guardian_features/accounts.py`) share a name and live
  in different layers.
* **One router, one mount loop.** All 45 feature modules mount onto one `APIRouter` through `AREA_MODULES` in
  `guardian_features/api.py`, sharing an untyped `deps` dict. Mount order matters (`agents` before `purchases`,
  `assurance` last) and is documented only in comments.
* **Very large files.** Nine modules are over 1,200 lines (`exposure.py` 2,310, `trail.py` 1,763,
  `purchases.py` 1,703, `shield_tools.py` 1,698, `identity.py` 1,590, `advisor.py` 1,570, `assurance.py` 1,447,
  `scamwatch.py` 1,372, `advisor_actions.py` 1,245). Each mixes routes, business rules and SQL.
* **Two databases, shared connections.** `db.py` (core) and `guardian_features/store.py` (features.db) each open
  one SQLite connection with `check_same_thread=False` that thread-pool handlers share. The 30 Sep security review
  lists this as open (concurrent writes can fail). Tables are created on the fly with `ensure()` plus ad hoc
  `ALTER TABLE`, so there is no schema version.
* **Every route is under `/api/f/`.** The prefix says "feature" and nothing else. The app a route belongs to is
  known only to `MONEY_PATHS` in `common.py` (added in Part 11).

### Front end

| Client | Where | Size | Shape |
|---|---|---:|---|
| Harbor + Harbor Money web apps | `static/app.html` | 4,439 lines | One file: CSS, HTML for every view, and all JavaScript in one IIFE; money mode switched by `data-app` |
| Admin panel | `static/admin.html` | 1,206 lines | One file |
| Family page | `guardian_features/web/family.html` | 731 lines | One file, served from a different folder than the others |
| Landing, operations, onboarding | `static/index.html`, `center.html`, `onboard.html` | 985 lines | One file each |
| Phone apps (Flutter) | `mobile/lib/` + `mobile/lib/g2/` | 9,347 + 11,715 lines | Split by generation ("g2" = Guardian 2), not by app or subject; one hand-written `api.dart` (755 lines) for both apps |
| Android native (Kotlin) | `src/main/kotlin/com/guardian/securitycenter/` | 3,838 lines | Protection and money code side by side in `main`, so both APKs ship both |
| Browser extension | `extension/` | 13 files | Small and fine; `background.js` holds every message type |

Problems this causes:

* **The two apps are runtime switches over shared files.** `main.dart` and `main_money.dart` both draw from `lib/`
  and `lib/g2/`, and `app.html` hides tabs with `APP_VIEWS`. Nothing stops a Money screen from importing a
  protection screen, and each app carries code it never shows.
* **Every client calls the API by hand.** The phone app, both web apps, the admin page and the extension each
  spell paths and fields themselves. A renamed field is found only by tests such as
  `test_page_only_calls_existing_routes`.
* **No shared design tokens.** `theme.dart` and the CSS at the top of each HTML page restate the same colours by hand.

---

## 2. Principles

1. **Seven domains, the same names everywhere.** One folder per domain on the server, in Flutter, in the web app
   and in the tests (section 3).
2. **Each domain owns its whole slice:** routes, rules, tables, migrations, tests and screens. Another domain
   reaches it only through that domain's public service, never its tables.
3. **Layers inside a domain:** `routes` (HTTP only, thin) → `service` (rules, no FastAPI, no SQL) → `store`
   (tables and SQL). Rules become testable without a web app or a database.
4. **An app is a list of domains.** Harbor = protect, identity, circle, home, assist + core. Harbor Money = money,
   circle, assist + core. A build or import check enforces the list.
5. **Nothing a person or a phone depends on breaks:**
   * Android `applicationId`s (`com.guardian.securitycenter`, `com.guardian.money`) never change.
   * Every current route path keeps working until no phone runs a build older than the change.
   * Table names, token formats, `X-Guardian-*` headers, task names and the install folder stay the same.
6. **Small, test-gated steps.** Moves are `git mv` plus import fixes, one domain per commit. A move commit never
   also changes behaviour.

---

## 3. The domains

| Domain | Owns | Back end today | Phone today | App |
|---|---|---|---|---|
| **engine** | The detection core: DNS, the decision pipeline, feeds, signals, call cues, caller reputation, AI second opinion, redaction, sealing | core `dns_server`, `pipeline`, `heuristics`, `domains`, `feeds`, `rdap`, `content`, `filescan`, `llm`; add-ons `signals`, `cues`, `callers`, `attackshape`, `tactics`, `intel`, `watch`, `categories`, `corrections`, `shadow`, `redact`, `sealed`; features `checker`, `scanner`, `ai`, `dns_hook` | `cues.dart`, `redact.dart`, `learned_cues.dart` | Node (both) |
| **protect** | What a person uses against scams: checks, calls, messages, letters, computers, downloads, kids, habits, money watch, payment pause, safe word, recovery, weekly brief | features `vision`, `docs`, `computers`, `downloads`, `kids`, `habits`, `marketplace`, `recovery`, `brief`, `breach`, `payment_pause`, `safeword`, `moneywatch`, `bankhook`, `scamwatch`, `mailbox`, `reach` | `check.dart`, `calls.dart`, `messages.dart`, `voicemail.dart`, `photo_check.dart`, `docs_screens.dart`, `computers_screen.dart`, `kids.dart`, `protect_screen.dart`, `g2/protect_grid.dart`, `g2/scamwatch.dart` | Harbor |
| **identity** | Identity Shield, account takeover, My exposure, Opt me out, Email Trail, household-only lookups | features `identity`, `shield_tools`, `exposure`, `covered`, `trail`, `accounts` (takeover) | `g2/identity*.dart`, `g2/exposure*.dart`, `g2/optout.dart`, `g2/trail.dart`, `g2/covered.dart`, `account_health.dart` | Harbor |
| **circle** | The trusted circle, roles, people, family page, assurance and drills | add-on `circle`; features `people`, `family`, `assurance` | `circle.dart`, `assurance.dart`, `drills.dart`, `g2/family.dart` | Both |
| **money** | Approvals, levels, budget, cards, AI assistants and their MCP server | features `purchases`, `budget`, `cards`, `agents`, `mcp_server` | `money_screen.dart`, `g2/money_*.dart`, `g2/manage_money.dart`, `g2/cards.dart`, `g2/agents.dart`, `g2/decision.dart`, `g2/levels.dart`, `g2/how_approvals.dart` | Harbor Money |
| **home** | The home itself: devices, router audit, network watch, the WireGuard tunnel, HTTPS certificates, quick setup, devices left open | features `devices`, `netaudit`, `tunnel`, `certs`; add-ons `netwatch`, `quicksetup`; core `wireguard` | `devices_screen.dart`, `router_screen.dart`, `g2/home_tunnel.dart` | Harbor |
| **assist** | The household's AI helper: Ask Harbor, insights and actions taken for the person | features `advisor`, `advisor_actions` | `g2/ask.dart`, `g2/quick_actions.dart` | Both |
| **platform** (not a product domain) | Accounts and billing, tokens and sessions, tiers and brand, admin panel, app releases, web app hosting, replication, partner feed, ingest and clusters, backup, hardening | core `api`, `config`, `db`, `notify`, `backup`, `hardening`, `brand`; add-ons `accounts`, `tokens`, `admin`, `appupdate`, `webapp`, `replication`, `partner`, `ingest`, `clusters`, `integrate`, `api` | `api.dart`, `admin_api.dart`, `pairing.dart`, `updater.dart`, `settings_tab.dart`, `theme.dart`, `g2/ui.dart`, `g2/shell.dart` | Both |

Where a module sits on a boundary, the table puts it where its *routes* are used. These calls are worth a second look:

* `moneywatch` and `bankhook` are protections (they stay on in every tier), so they belong to **protect**, not **money**.
* `breach` could sit in **identity** instead of **protect**.
* `assurance` measures every area; it sits in **circle** because the family reads it.

---

## 4. Target back end

The Python package keeps its import name `guardian`. The install, `launch.py`, the tests and the Docker image all
import it, and a person never sees it. The tree inside changes:

```
guardian/guardian/
  app.py                    create_app(): builds NodeContext, mounts platform + each domain's router
  platform/
    context.py              NodeContext: a typed dataclass (settings, db, notify, ai, auth deps, tier) replacing `deps`
    db.py                   one Database: a connection per request (WAL), a lock-free read path, migrations runner
    auth.py                 device tokens, sessions (revocable), presence step-up, caregiver guard
    tiers.py                brand names, GUARDIAN_APPS, require_app(app) (today's require_money_app, generalised)
    admin/  releases/  accounts/  partner/  ingest/  replication/  webapp/
    backup.py  hardening.py  notify.py  config.py
  engine/
    dns/  pipeline/  feeds/  signals/  calls/  ai/  sealing/
  domains/
    protect/
      __init__.py           ROUTER, SERVICE, MIGRATIONS: the domain's public face
      routes.py             APIRouter, thin: parse, auth, call the service, shape the reply
      service.py            the rules: no FastAPI, no SQL
      store.py              tables and SQL for this domain only
      migrations/0001_initial.sql ...
      areas/                one file per area when a domain is big (vision.py, docs.py, kids.py ...)
    identity/  circle/  money/  home/  assist/
  web/                      the pages the node serves (section 5)
tests/
  engine/  platform/  domains/<domain>/   (today's test files, moved next to what they test)
```

### What changes inside

* **`NodeContext` replaces the `deps` dict.** Each domain's `mount()` takes the context and declares what it needs.
  Mount order becomes explicit dependencies (money's `purchases` needs `agents`; `assurance` reads the others
  through their services), not a position in a tuple.
* **Routes, rules and SQL separate.** The big modules split along those lines first. Example for `purchases.py`
  (1,703 lines): `routes.py` (the `/api/f/purchases*` handlers), `service.py` (levels, evaluate, verify, cart hash)
  and `store.py` (`purchase_requests`, `purchase_policy` and their SQL). Behaviour does not change, so the tests
  that exist keep proving it.
* **One database layer with migrations.** Both `db.py` and `store.py` become one `Database` that gives each request
  its own connection (SQLite in WAL mode allows concurrent readers) and takes a write lock. This closes the
  shared-connection item from the security review. Each domain ships numbered `.sql` migrations; a
  `schema_version` table records what ran. The two files (`guardian.db`, `features.db`) stay where they are at
  first; merging them is a later, separate step.
* **The tier check is per domain.** `platform/tiers.py` gives `require_app("money")` (today's gate) and
  `require_app("security")` for symmetry. A domain declares its app once, in `__init__.py`. `MONEY_PATHS` goes away.
* **Route paths stay.** Each domain router keeps its `/api/f/...` paths; OpenAPI tags become the domain names.
  New routes may use `/api/<domain>/...`. Moving old paths is a separate decision (section 8), because every
  client and every installed phone would need to follow.

### Guard rails added before anything moves

1. **Route snapshot test:** the full list of `(method, path)` from `app.openapi()` is saved in
   `tests/routes.snapshot`. A move that drops or renames a route fails the test.
2. **Import-boundary test:** a test walks `domains/*` imports. A domain may import `platform`, `engine` and another
   domain's package `__init__` (its service), never another domain's `store` or `routes`. Money may not import
   protect at all.
3. **Baselines:** 962 server tests passing (+2 skipped), 302 app tests, 3 extension tests, as of 17 Nov 2026.

---

## 5. Target front end

### Web (the pages the node serves)

The node has no Node.js build step today, and none is needed. Browsers load native ES modules directly, so the
single files split into modules served as static files.

```
guardian/guardian/web/
  shared/
    tokens.css             colours, type, spacing: the one place they are defined (generated from brand.json + theme)
    ui.js                  el(), toast(), cards, lists: the helpers app.html defines inline today
    api.js                 generated client (section 6) + failover across nodes (today's loadNodes / api())
  app/                     Harbor (/app)
    index.html             shell: header, nav, view outlets; loads app.js
    app.js                 router + views for Harbor's tabs
    views/home.js  check.js  protect.js  identity.js  circle.js  more.js
  money/                   Harbor Money (/app/money)
    index.html             its own shell and manifest; loads money.js
    money.js
    views/approvals.js  budget.js  cards.js  assistants.js  circle.js  more.js
  admin/  family/  center/  onboard/  landing/
  sw.js                    one service worker, with each app's own list of files to cache
```

* **Two web apps, two shells.** Harbor and Harbor Money stop being one page with a `data-app` switch. Each has its
  own `index.html` and loads only its own views. Shared parts (circle, more, linking) come from `shared/` and
  `views/circle.js`, imported by both.
* **One set of tokens.** `tokens.css` is written from the same source as Flutter's `theme.dart`. One script, run by
  `rebrand.py` and `build.ps1`, regenerates both, so the web pages and the phones stay the same colour.
* **The family page moves** out of `guardian_features/web/` into `web/family/`, next to the other pages.
* **Tests change with it.** `tests/test_webapp.py` reads `static/app.html` today. It reads the new files instead,
  and the "page only calls existing routes" check runs against the generated client.

### Phone apps (Flutter)

```
mobile/lib/
  core/                    api/ (generated client + failover), link/ (pairing, tokens), storage/, update/,
                           ui/ (today's theme.dart + g2/ui.dart), testing_phase.dart
  domains/
    protect/   data/ (calls to the node, models)  screens/  widgets/
    identity/  circle/  money/  home/  assist/
  apps/
    harbor/    main.dart  shell.dart  routes.dart     the protection app: core + protect, identity, circle, home, assist
    money/     main.dart  shell.dart  routes.dart     the money app: core + money, circle, assist
```

* **`g2/` goes away.** Its files move into the domain they serve (section 3 table).
* **Entry points move:** `lib/main.dart` → `lib/apps/harbor/main.dart`, `lib/main_money.dart` →
  `lib/apps/money/main.dart`. `build.ps1` and `build.gradle.kts` follow, and the flavours stay as they are.
* **Import rule as a test:** a Dart test lists every import under `apps/money` and `domains/money` and fails if one
  reaches `domains/protect`, `domains/identity` or `domains/home`. Harbor may import `money`'s small "waiting
  purchases" model only, for the Today card.
* **No new state-management package is needed.** The apps use plain `StatefulWidget`s and stores today. The
  restructure moves code; it does not change how screens hold state.

### Android native (Kotlin)

* Classes move to the flavour that uses them: `PurchaseAlerts` to `src/money/kotlin`; the 18 protection classes
  (`HomeTunnel`, `MessageWatch`, `MoneyWatch`, call screening, `InstallGuard`, `SimCanary` ...) to
  `src/security/kotlin`; 6 shared ones (`AppLinks`, `MainActivity`, `PresenceKey`, `NodeAddress`, `GuardianApp`,
  `UpdateInstaller`) stay in `main`. The Money APK then stops carrying 2,813 lines of protection code. The full list
  is in [`STRUCTURE-COMPARISON.md`](STRUCTURE-COMPARISON.md) section 7.
* The Kotlin package name `com.guardian.securitycenter` may stay. It is separate from the `applicationId` and nobody
  sees it. Renaming it is optional and only touches the manifest's class names.

### Browser extension

* `background.js` splits by message type into `checks.js`, `checkout.js` (money) and `aliases.js` (identity),
  using the generated `api.js`. It is small enough that this is tidying, not restructuring.

---

## 6. One API contract, generated clients

Today four clients hand-write the same paths and fields. After the back end is in domains:

1. `GET /openapi.json` (FastAPI already produces it) is the contract. Each route gets a response model where it
   lacks one, starting with the routes the apps call most (`/api/circle/dashboard`, `/api/f/purchases/pending`,
   `/api/app/catalog`).
2. A small generator in `tools/` writes `mobile/lib/core/api/` (Dart) and `web/shared/api.js` (JS) from it. Both are
   committed, and a test fails when they are out of date.
3. The phone apps' `api.dart` and `admin_api.dart`, the web app's `api()` calls and the extension's `call()` move
   to the generated clients one domain at a time.

This replaces "test that the page only calls routes that exist" with "a call that does not exist does not compile
or load".

---

## 7. Order of work

Each phase ends with every suite green, the route snapshot unchanged, both APKs building with the release key,
and the live node restarted and checked on `/app`, `/app/money` and a linked phone. Effort is relative
(S = a sitting, M = a few sittings, L = a week of sittings).

| Phase | What | Effort | Gate to start the next |
|---|---|---|---|
| 0 | Guard rails: route snapshot, import-boundary tests (server and Dart), baselines recorded | S | Snapshot and boundary tests in the suites and passing |
| 1 | Platform core: `NodeContext`, one `Database` with per-request connections and migrations, `tiers.py` | M | All 962 tests pass; concurrent-write test added and passing |
| 2 | Back end into domains, one per commit: **money first** (smallest, already isolated by the tier gate), then circle, assist, home, identity, protect, engine. Big files split into routes/service/store as they move | L | Route snapshot unchanged; old import paths re-exported for one release |
| 3 | Generated API clients (Dart, JS) from OpenAPI; response models on the most-used routes | M | Generated clients up to date; one domain's clients switched over |
| 4 | Flutter by domain: `core/`, `domains/`, `apps/`; `g2/` removed; Kotlin split by flavour | L | 302 app tests pass; both APKs build; Harbor APK no longer contains money classes |
| 5 | Web split: `web/shared`, `web/app`, `web/money`, `tokens.css`; family page moved; extension tidied | M | Web tests read the new files; both web apps checked at phone width and installable |
| 6 | Cleanup: remove re-export shims, update `rebrand.py` scopes, `build.ps1` entry points, READMEs; refresh the codebase index (`cbm.py sync AI-Cyberdeck`) | S | No imports of old paths left |

Money goes first in phase 2 on purpose. It is the most self-contained domain, it already has a tier gate and a
route list (`MONEY_PATHS`), and it proves the pattern before the larger protect and identity domains move.

---

## 8. Decisions for the owner

1. **API paths.** Keep `/api/f/...` for good (recommended: no client churn), or move to `/api/<domain>/...` with
   the old paths kept as aliases until every phone runs a build that uses the new ones.
2. **Python package name.** Keep `guardian` internally (recommended), or rename it to `harbor`. A rename touches
   the install, `launch.py`, the Docker image and every test import, for no visible gain.
3. **Web build step.** No build step with native ES modules (recommended), or a bundler (Vite/esbuild) on the home
   PC that produces the served files.
4. **One database file or two.** Keep `guardian.db` and `features.db` (recommended for this restructure), or merge
   them in a later migration.
5. **Kotlin package rename.** Leave `com.guardian.securitycenter` as the Kotlin namespace (recommended), or rename
   it to match Harbor.

## 9. Risks and how each is handled

| Risk | Handling |
|---|---|
| A move silently drops a route a phone still calls | Route snapshot test (phase 0) |
| Big move commits hide behaviour changes | Moves are `git mv` + imports only; behaviour changes go in separate commits |
| `git blame` history is lost | `git mv` keeps it; `git log --follow` traces it |
| The live node runs from this checkout, so a half-done move breaks the household | Work on a branch; the live checkout only moves at the end of a phase, followed by `restart-server.ps1` and a check |
| Tools that name paths break (`rebrand.py` SCOPES, `build.ps1` entry points, `test_webapp.py`, the codebase index) | Listed in phase 6; each one is checked when its folder moves |
| Two apps drift apart in look | One token source for CSS and Flutter (section 5) |
| Phones on old builds | Routes and fields only ever added, never removed, until the release channel shows no phone below the build that changed them |
