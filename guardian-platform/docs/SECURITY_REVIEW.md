# Security review and sanity check — 2026-09-30

Scope: every file in the tree (127 files, ~8.9k lines of Python plus the extension, Flutter app,
deploy scripts and pages), read in full by four independent reviewers (core server, add-ons,
agent/analysis/corpus/deploy, extension/mobile), each finding traced through the actual code path.
Test suites were run before and after the fixes: 82 → 109 passing (guardian 96, agent 10, corpus 3).

Verdict: **the tree as shipped did not pass** (three critical, ten high findings). After the fixes
below it passes for the intended first deployment: a home PC plus the Pi 5, shadow mode, one household.
Items under "Still open" are documented risks to close before a second household or a public VPS.

## Fixed in this pass

### Critical
| # | Where | Finding | Fix |
|---|---|---|---|
| C1 | `accounts.py` signup + `api.py` require_auth | Anyone reaching port 8080 could self-signup as an `owner`, and an owner session equals the admin password everywhere (mint tokens, WireGuard configs into the LAN, delete devices, read audit). Publicly reachable in the documented Caddy deployment. | Signup needs the admin session. `ACCOUNTS_OPEN_SIGNUP=1` (hosted mode) allows open signup but then account sessions never satisfy the admin check. Account login/accept/signup are rate-limited. Tests: `test_signup_needs_admin_session`, `test_open_signup_mode_never_grants_admin`. |
| C2 | `agent/sentinel/collector.py` NavFeed | The sentinel's loopback hook accepted events from any web page (no secret, `Access-Control-Allow-Origin: *`, `text/plain` form posts parsed as JSON). A page could open a recording session on a normal day, fire "bank during remote control" alerts at will, poison the baseline, and fingerprint the install. | Per-install `hook_secret` (config.json, `python -m sentinel hook`), required as `X-Guardian-Hook` with `application/json`; no CORS headers, OPTIONS → 404. The extension sends it from its options page. Test: `test_navfeed_listener_roundtrip`. |
| C3 | `extension/popup.html`, `options.html`, `blocked.html` | All page logic was in inline `<script>` blocks, which Manifest V3's fixed CSP refuses: the extension could never be linked. | Moved to `popup.js`, `options.js`, `blocked.js`. |

### High
| # | Where | Finding | Fix |
|---|---|---|---|
| H1 | `integrate.py` `/dns-query` | DNS-over-HTTPS forwarded every query from 127.0.0.1, bypassing `ALLOWED_CLIENT_NETS`: an open resolver on 443, every unique name running the full detector (page fetch, paid LLM), holds pushed to the trusted contact as "Unknown device (127.0.0.1)", and partner-feed poisoning. `/dns-query/{token}` ignored the token. | Answers now go through the in-process `DNSHandler` with the real client. `/dns-query/<device token>` runs as that linked device from anywhere; bare `/dns-query` only from `ALLOWED_CLIENT_NETS`. 64-query concurrency cap. Test: `test_doh_is_not_an_open_resolver`. |
| H2 | `ingest.py`, `clusters.py` | The household pseudonym was client-supplied and per device, so two phones in one home (or one token posting two strings) satisfied the "two households" rule and a family member's number became a takedown indicator in IC3/APWG exports. | The server derives the household from its own secret: one box = one household; clients cannot claim another. Peers keep their sources prefixed, so the two-household rule now means two nodes. Test: `test_household_is_derived_on_the_server`. |
| H3 | `clusters.py` `tool`/`path` hubs | `tool:anydesk` was an always-attacker indicator that linked every AnyDesk session into one mega-cluster; any co-observed benign domain inherited `known_threat` in the partner feed. Merges also left ghost cluster rows that crashed reports. | `tool` and `path` are recorded but never link or predict (`NON_LINKING`). Ghost rows are deleted on rebuild; empty clusters return no report. IPv6 indicators validated with `ipaddress`. Tests: `test_tool_and_path_never_link_operations`, `test_cluster_merge_drops_ghost_rows`. |
| H4 | `accounts.py` Stripe webhook | Accepted unsigned when `STRIPE_WEBHOOK_SECRET` was empty (the shipped example): anyone could cancel plans or page the trusted contact; replay unlimited. | 503 without a secret; all `v1=` signatures accepted during rotation; robust integer/dict parsing. Test: `test_webhook_refused_without_secret`. |
| H5 | `Caddyfile.template` + `ingest.py` | With no client certificate Caddy forwards the literal placeholder `{http.request.tls.client.subject}`, which passed the non-empty check: `INGEST_REQUIRE_CLIENT_CERT=1` was a no-op. | Caddy answers 403 on `/api/ingest/*` when no certificate was presented; the app requires the header to look like a DN (`CN=`). Test: `test_client_cert_header_must_be_a_dn`. |
| H6 | `heuristics.py` | `brand.<any two-letter TLD>` counted as official: `paypal.tk` scored 0. | Free/abused ccTLDs (`tk ml ga cf gq ws cc to me tv co io …`) no longer make a brand domain official. Test: `test_brand_on_free_cctld_is_not_official`. |
| H7 | `domains.py` + `pipeline.py` | Any TLD newer than the bundled suffix list was skipped before overrides and feeds: always allowed, and impossible to block by hand. | Unknown-suffix names are evaluated; registered domain falls back to the last two labels. Test: `test_unknown_tld_is_still_evaluated`. |
| H8 | `pipeline.py` | A cached `deep` verdict was consulted before the threat feeds, so a host listed since the last check stayed allowed for up to 24 h. | Feeds are checked before the cache. Test: `test_feed_listing_beats_stale_cached_verdict`. |
| H9 | `deploy/auto-update.sh`, `analysis/export.sh` | Every signed update rolled back forever: the health gates hit `127.0.0.1:8080` from the host but the container only exposes it, and the DoH probe lost its NUL bytes in `$(printf)`. Rollback nested a stale `.prev` and `docker tag` had its arguments reversed. `latest.json` was unsigned (downgrade attack). `export.sh` used the wrong DB filename and always exported zero envelopes. | Gates run inside the container with Python; `latest.json.sig` is verified and downgrades refused; stale `.prev` removed; tag direction fixed; `.env` parsed instead of sourced; DB path corrected; `sign-release.sh` signs `latest.json`. |
| H10 | `agent/requirements.txt` | The sentinel imported FastAPI through the add-ons package and `tldextract` through `guardian.domains`; neither was listed, so it could not start from the README's install steps. | Add-ons `__init__` is lazy; `tldextract` pinned in the agent requirements. |

### Medium
- Core admin login rate limit was keyed on the proxy IP behind Caddy (one global bucket): uvicorn now honours forwarded headers from `TRUSTED_PROXIES`; the attempts map is pruned. Non-ASCII cookie values are a 401, not a 500.
- Approving a hold from an unregistered device created a permanent household-wide allow: capped to one day; already-decided holds cannot be re-decided (409).
- `content.py` brand matching was substring-based ("purchase" → Chase, HARD_EVIDENCE the AI could not soften): whole-word matching.
- Sentinel: PowerShell signature errors counted as *signed* (now unknown / anything but `Valid` is unsigned), a console window flashed on every process start (`CREATE_NO_WINDOW`, absolute path), every failed spool flush re-spooled a duplicate (fixed; definitive 4xx quarantines the file), re-linking after a key rotation was impossible (link resets the pinned key), "cancel netflix" opened a 20-minute recording (H7 no longer triggers alone; a 15-minute in-memory ring buffer is prepended when a session does open), full URLs with query strings and process command lines were recorded (origin + path only; command lines dropped), tier-2 capture grabbed any window whose title matched (now matched to the tool's PID), `sentinel run` before `link` crashed, per-second `exe`/`cmdline` reads for every process (only new PIDs are inspected).
- Ingest `EventsBody` accepted unbounded, untyped values that crashed the shape analyser (values are typed and truncated).
- Extension: verdict cache keyed per host, not per apex (github.io siblings); sub-frames are checked; `web_accessible_resources` removed (no fingerprinting); download names read from `onDeterminingFilename`; the block page's "Ask my trusted contact" really calls `/api/ingest/panic` instead of pretending; brand words matched whole; `fake_browser_lock` needs scare words + number + "call" (a bank's "card blocked? call us" page no longer holds); soft signals never reported alone; `https://` required for non-private servers.
- `install.sh` writes `.env` mode 600; Caddy access log deletes the DoH query and masks the DoH token path.
- Mobile: household label from the CSPRNG (server-derived anyway now).
- Housekeeping loop: expired verdicts and overrides are purged hourly, not only at start.

## Testing-phase allowances (deliberate, marked, removable)
While the deck and the home PC run over Tailscale from remote networks, the tree permits tailnet DNS
clients, `http://` peers and phone links, and cleartext HTTP in the app. Each spot is tagged
`[TESTING-PHASE]`, gated by one switch per component, listed by `tools/testing_phase.py`, and
`sign-release.sh` refuses to package while a shipped default is on. See the README section of the same name.

## Still open (documented, not fixed here)
- **Mobile app**: bearer token in `SharedPreferences` (use secure storage), no certificate pinning and the mTLS claim in `mobile/README.md` is not implemented, the analysis public key is trusted on first fetch from the same server (add an out-of-band fingerprint check like the sentinel's), the QR link flow accepts any scanned server, iOS Call Directory sync is never invoked, `READ_PHONE_STATE` is unused, offline screening cache is never populated. Transcript chunks reach `/api/calls/analyze` in the clear (redacted) — say so in the privacy text.
- **Caller hashing**: one global `CALLER_SALT`, 10^10 number space: brute-forceable from a DB + env leak. `/api/calls/hot` hashes are unusable by phones without the salt. `caller_reports` is never pruned.
- **Tokens are not kind- or household-scoped** (a phone token can post desktop sessions); any device token can push unlimited panic/escalate/report notifications (no per-token rate limit). Add per-token limits before a second household.
- **Privacy claims vs reality**: every non-popular lookup lands in the on-disk `verdicts` cache for 1–24 h (a browsing log of unknown sites) and its registered domain is sent to RDAP; deep-check failures log hostnames at ERROR. Phone/email indicators sit in plaintext for 30 days. Decide the retention you can defend before collecting outside your own house.
- **WireGuard**: `apply_firewall` flushes then rebuilds (fail-open window); INPUT on the box is unfiltered for tunnel peers; shared PSK temp file races on concurrent creates.
- **Shared SQLite connection** used from threadpool handlers without the core lock: concurrent ingest of the same new indicator can 500. Wrap add-on stores in the core lock or move to per-request connections.
- **Sessions are not revocable** (HMAC of an expiry; logout is client-side). Cookies lack `secure`.
- **Extension** still holds `<all_urls>` at install; `tabs` permission unnecessary; naive two-label registered-domain helper.
- `attackshape.py` scores (`asked_ssn` on bare "social", "wire" +35) inflate the ≥75 notify threshold. Tune with the corpus harness and the shadow labels.
- `docs/PRIVACY_POLICY.md` / `TERMS.md` still need counsel; `CARRIER_PITCH.md` numbers come from `/api/partner/stats`.

## Verified as sound
- `sealed.py`: fresh X25519 ephemeral per envelope, HKDF info binds both public keys, AAD covers the header; byte-compatible with the Dart implementation. No route returns an envelope.
- SQL is fully parameterised everywhere; no path traversal; `FileResponse` paths fixed; subprocess use is list-argument only.
- Static pages escape all free text; both cookies `samesite=strict` with JSON bodies (CSRF-resistant).
- "AI can raise a score but never clear hard evidence" holds (`pipeline._apply_llm`). Alerts name device and threat type, never the site or number.
- Redaction runs on the device before anything is written or sent; audio never leaves the phone.
- Dependency pins all exist on PyPI.

## How to re-run
```
cd guardian && python -m pytest -q          # 96
cd agent    && python -m pytest -q tests     # 10
python -m pytest -q corpus/tests             # 3
```
