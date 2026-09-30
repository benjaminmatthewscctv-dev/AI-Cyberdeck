# Build log — what was built, in order, and what was verified

| Part | What | Where | Verified |
|---|---|---|---|
| 1 | URL signals, redaction, attack shapes, sealed envelopes, clusters, push-only ingest, Security Center page, predictive hold | `guardian/guardian/guardian_addons/`, `static/center.html` | tests; page rendered desktop + phone, light + dark |
| 2 | Corpus harness: feeds, three scoring modes, sweep, per-signal lift, ablation, diff, shadow, report upload | `corpus/` | tests; seed run 14/15 phish caught, 0/20 legit flagged |
| 3 | Desktop sentinel: signer telemetry, baseline, hard rules, tier-2 capture, sealed push-only sessions, key-change refusal | `agent/` | tests; synthetic scam end to end |
| 4 | Analysis environment (keygen, export, derive, upload) + device PKI + Caddy mTLS on `/api/ingest/*` + app-side cert check | `analysis/`, `deploy/pki`, `deploy/Caddyfile.template` | e2e on sealed sessions; foreign-key envelope skipped |
| 5 | Extension → local agent hook; Dart redactor generated from Python; Dart sealing byte-compatible; call-record prompt | `extension/`, `mobile/` | JS parse; 16 Dart regexes validated; `redact_test.dart` mirrors Python test |
| 6 | Accounts, roles, invites, onboarding state machine, plans, Stripe checkout + webhooks, QR + iOS profile endpoints | `accounts.py`, `static/onboard.html` | tests incl. webhook signature/replay; flow walked in a browser |
| 7 | Partner keys + RPZ/JSON/text feeds + bulk check + takedown feed + stats; signed health-gated auto-update with rollback; privacy policy, terms, pitch | `partner.py`, `deploy/auto-update.sh`, `docs/` | tests incl. rate limit + revoke; `bash -n`; systemd units |
| — | Shadow mode, content-free `/api/ingest/events`, panic button (arrived in the tree from a parallel write; kept, tested, documented) | `shadow.py`, `ingest.py` | tests |

Final: 125 files, ~12.2k lines, 82/82 tests, all scripts/pages/manifests syntax-checked.

## Still on your machine
- Flutter build (`mobile/README.md`), then `flutter test`
- `python -m analysis.keygen` and `deploy/pki/make-ca.sh` on the home PC; copy only the public halves to the VPS
- First live `python -m corpus pull && python -m corpus score --mode offline --run r1` — the number you quote
- Counsel pass on `docs/PRIVACY_POLICY.md` and `docs/TERMS.md`
- BiMO: rewrite `data/seed_lines.txt` / `data/phrases.json` in your own words (separate package)
