# Design notes — Memory Palace session, 2026-09-29

The reasoning behind the build, kept next to the code. Sections 2–7 are implemented in this tree;
section 1 is the BiMO side and is design only (see the bimo_personality package for that project). Section 8 (Guardian 2,
2026-10-18) records the approvals design.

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

## 8. Guardian 2 — approvals, budget, cards and agents (2026-10-18) → `purchases.py`, `budget.py`, `cards.py`, `agents.py`, `advisor.py`
**Principle:** approve before the money moves, through one function, with the family on the risky ones. Every channel
(checkout guard, agent over MCP, card authorization, "I'm about to buy") calls `purchases.evaluate`; no channel has its
own rules, so a protection added once is a protection everywhere.

**Five levels, not a score.** People act on a decision, not on a number: L0 auto (silent, counted), L1 notify (approved,
told), L2 confirm (the person's own tap), L3 family (a verifier; never the person themselves, never a caregiver), L4 block
(declined with one next step). The level is `max(rule, budget, risk, agent, AI)` and every contributing reason is kept,
so "why" is always answerable and no single signal can quietly cancel another. Waiting requests expire into a logged
decline (30 min on a card or in a store, 24 h on the web or for an agent) — an approval that waits forever is a hole, and
a family approval still waiting after 24 h fails the certificate's C5 WORKERS check because something is not running.

**Cart binding and single-use tokens.** An approval is for a cart, not for a merchant. The cart hash is sha256 of
canonical JSON (currency, items sorted by name with qty and price, merchant, total; two-decimal strings, sorted keys,
no spaces) so the extension and the server agree byte for byte, and the server recomputes it rather than trusting the
client's. The token is an HMAC over request id, cart hash, amount, merchant and expiry: tampering with any of them breaks
it without a database lookup. It lives 15 minutes and is marked used on first consumption — a replay, or the same token
against a cart that grew after approval, is refused (and a changed cart is itself an L4 reason). Tolerance on the amount
is zero online and 20 % only where tips are normal (in store, restaurant MCCs), which is the one place a correct charge
legitimately differs from the approved one. The daily drill replays a token against a changed cart through the real
`verify` to keep this honest.

**Why the AI never lowers a level.** The rules see hard evidence (a known-bad merchant, a remote session, an armed pause,
an agent outside its limits); the model sees words. A model that could lower a level becomes the attack surface: a
merchant page, a cart note or an agent's prompt can be written to talk it down, and a fluent explanation would make the
lowered level look trustworthy. So the advisor may raise a level with a reason and must otherwise only explain and
suggest the best option; the merge is enforced in code (`max`) and tested, and the eval run counts never-lower violations
(the target is zero). Same rule as the rest of Guardian: rules first, AI second, the AI can add caution but never remove it.

**Why the card path is rules-only.** A card authorization has a hard deadline (the processor declines or stands in if
the answer is late), so the webhook must answer in well under a second, every time, whether or not the home PC's GPU is
busy. It therefore matches a live approval token first, else runs `evaluate(channel="card")` on rules and the advisor's
*cached* posture only; the model is never awaited. An L2/L3 on a card is a decline that creates the pending request —
"approve it on your phone and try again" — so the slow, human part happens off the authorization path and the retry
matches the fresh token.

**The adapter boundary.** Everything card-specific sits behind `IssuerAdapter` (`authorize`, `set_controls`,
`list_cards`); the rest of Guardian sees approvals, levels and controls, never a processor's message format. The
`SandboxIssuer` implements the whole contract locally with virtual cards (random last 4, network "sandbox", no real card
number, no money movement) so the apps, the Try-a-tap simulator, the budget and the drill all run end to end today. The
webhook is signed the way the bank hook is (key id, timestamp ± 5 min, single-use nonce, HMAC-SHA256), so the partner
integration is a new adapter and a key, not a rebuild.

**Deliberately left until the partner's API documentation exists** (the `ProcessorAdapter` stub raises
`NotImplementedError` and carries these as TODOs): which sponsor bank and program model; whether the issuing processor
offers real-time authorization decisions (gateway / just-in-time funding) and its deadline and stand-in behaviour;
the controls API and how it maps to MCC / merchant / velocity rules; the card display widget (Guardian must never hold a
PAN — display has to be the processor's hosted component); disputes and chargeback flow; webhook signing and key
rotation as the processor does it; certification steps. No code claims processor certification, and nothing guesses
at a format that has not been published to us.

**Agents are members with a leash.** An agent has its own token (hashed at rest, revocable at once) and its own limits;
its floor is L1 (never silent), a new merchant L2, over its per-purchase maximum L3, over its daily maximum L4, and gift
cards / crypto / money transfers L4 unless explicitly allowed (then still L3 — an allowance moves the purchase to the
family, never to auto). The MCP server speaks the standard protocol so any agent host can use it, and the agent receives
the same Decision a person would, including the cart-bound token it must present at checkout.

**Privacy, changed on purpose.** Budgeting cannot work on buckets alone, so purchase records keep merchant name, domain,
category, amount, currency, member and actor for 13 months; items keep name, qty and price only; card and account numbers
are never stored. This is stated in the transparency report's retention table and in the privacy policy draft.
