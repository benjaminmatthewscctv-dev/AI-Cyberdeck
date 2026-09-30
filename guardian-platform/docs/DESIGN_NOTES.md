# Design notes — Memory Palace session, 2026-09-29

The reasoning behind the build, kept next to the code. Sections 2–7 are implemented in this tree;
section 1 is the BiMO side and is design only (see the bimo_personality package for that project).

## 1. BiMO update flow + review pipeline (design)
**Principle:** an update can never leave the brain unbootable, and BiMO can never approve or promote its own change.
- A/B root filesystem on the Pi 5 (`rauc` / `swupdate` + `tryboot`). Slot marked good only after a health gate
  (nodes up, every sensor publishing, drivetrain answers a zero-velocity command) — not on kernel boot.
- ESP32s: native OTA + self-rollback. Pico/UART devices: Pi holds the image, verifies hash, keeps the previous
  image, reflashes if the device stops answering. Never flash while moving; stage, apply docked.
- Every device reports a protocol version at handshake; the brain refuses to start a subsystem out of range
  (same rule as "no ROS 2, no drivetrain").
- Stages: fetch+verify → stage (docked+idle) → gate (versions) → reboot with boot-once flag → health gate → mark good / flip back.
- Review pipeline: proposals in a database (files imported on first run). States
  `submitted → code_reviewed → trial_approved → trialed → observed → awaiting_decision → approved|declined → promoted`.
  Claude code review annotates (severity/file/line), never approves. Trial: 10-minute hard limit on the inactive
  slot with an observer-side watchdog (geofence, heartbeat, speed cap) and a physical estop — the timer is not a
  safety mechanism. Observer BiMO scores against the trial's expected script with measurable findings.
  Signing key for official bundles lives on the home PC. Peer review can add findings or reject, never approve.
- Hardware-in-the-loop: the Wi-Fi CSI node publishes real detections on the live perception topic; the simulated
  body consumes them. Needs one measured static transform between the sensor and the sim world. Recorded CSI
  sessions become the regression suite.

## 2. Corpus harness → `corpus/`
False-positive rate decides sellability. Feeds: PhishTank, OpenPhish, URLhaus, Tranco, plus your own
`legit_extra` (your bank, your utilities) and `phish_extra` regression shapes. URL-only signals: domain age
(RDAP), brand-plus-junk, CT certificate age, punycode/homoglyph, hyphens, subdomain depth, free hosting.
Staged flow: offline on corpora → enriched sample → full pipeline sample → shadow on own devices → enforce on
own devices → second household. A bank in the worst-false-positives list is a release blocker.

## 3. Capture spec → `redact.py`, `attackshape.py`, `agent/`
Redact at capture, never after. Transcribe on device; the redactor runs on the stream before anything is written
or sent. Keep the shape (`asked_routing_number`, `mentioned_bitcoin_atm`, `instructed_stay_on_line`…), never the
content. Desktop: event stream (process, parent, command line, signer cert, domain, remote session, field *type*)
— the sequence is the signature. Phone: own app + DNS only. Triggers only; never continuous. Raw audio never stored:
breach law, subpoenas, two-party-consent states.

## 4. Data protection → `sealed.py`, `ingest.py`, `analysis/`, `deploy/pki`
You can't leak what you don't hold. Retention: envelopes age out in days, derived counts persist. Household
pseudonym, hashed on the server. Mutual TLS with per-device certificates (the "rolling code" = forward secrecy).
Content sealed to the analysis environment's public key: the ingest server stores blobs it cannot open, so
write-only is a property of the maths. Push-only from the box; the server has no route back. Ingest and
analysis are separate environments; no shared admin logins; every export audited. Lawyer's hour before collecting
from outside your own house.

## 5. Tiered screen capture → `agent/sentinel/{baseline,rules,capture}.py`
Tier 0 always: window titles, process names, signer certs, network sessions. Tier 1: learn the person's normal
for two weeks, then log deviations. Tier 2, high confidence only: the remote tool's own window, once, sealed at
once — never the full screen. Hard rules fire regardless of baseline: unsigned remote tool from a browser,
brand-new cert on a brand-like domain, bank site during a live remote session.

## 6. Takedown feed — the backbone → `clusters.py`, `partner.py`
Cluster operations, not people: shared infrastructure, templates, callback numbers, wallets, gift-card patterns,
tool fingerprints. "Same operation as last week" → block the next domain before anyone visits it. Report with
signatures attached to IC3, APWG, registrars and hosts — those pipelines are starved of good data. Leave naming
humans to law enforcement; a wrong attribution points at an innocent person and changes what the company is.

## 7. Carrier pitch → `docs/CARRIER_PITCH.md`, `/api/partner/*`
Their problem in their language (support volume, churn, chargebacks) → the wedge (an RPZ feed their resolver
already consumes; failure mode is "normal DNS") → proof (measured recall and FPR, FPR first) → pennies per
subscriber → the closer: the takedown feed makes them a participant, not a reseller. Nothing else gets a second
meeting.

## Direction
Software first. Near-zero marginal cost, ships over the internet, every user makes detection better for every
other user, and the corpus is the asset nobody can copy once you're ahead. BiMO stays R&D and Scrapwired content —
the credibility engine, not the business. The box is the proving ground that generates the pitch numbers.
