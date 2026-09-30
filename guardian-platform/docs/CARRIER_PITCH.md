# Partner pitch — the one-page structure

Fill every `[ ]` from `/api/partner/stats` and the corpus report before the meeting. If a number is
missing, the meeting is premature.

## 1. Their problem, in their words
- Fraud-related support contacts per month: `[their number — ask]`
- Average handle time of a "my parent got scammed" call vs. an ordinary call: `[ask]`
- Churn among households that report a scam within 90 days: `[ask]`
- Chargebacks / goodwill credits tied to scam incidents: `[ask]`
Say it back to them: *"Every scam that lands on one of your customers costs you a 40-minute call and
a reason to leave."*

## 2. The wedge — nothing touches their network
- A **Response Policy Zone** their resolvers already consume (`/api/partner/feed.rpz`). BIND, Unbound,
  PowerDNS, Knot, Infoblox: pull, apply, done. Or a JSON/text feed for whatever they run.
- Failure mode: feed unreachable → resolver serves normally. There is no "internet is down".
- Held domains redirect to a friendly page that says *what* was stopped and *who to call*, not a
  browser error. That page is theirs to brand.
- Optional: the phone app and extension white-labelled for the parent market.

## 3. Proof
- Detection rate on `[corpus name, date]`: **`[recall]`%** of `[n]` verified phishing URLs
- **False-positive rate on Tranco top-`[n]` plus a bank/credit-union list: `[fpr]`%**
  (lead with this — it is the question behind every other question)
- Shadow-mode result on real households: `[k]` would-be blocks over `[days]` days, `[m]` confirmed
  false positives, all resolved by feed correction within `[hours]`
- Live feed size today: `[domains]` domains, `[hold]` held, `[block]` blocked

## 4. Economics
- Cost to us per subscriber-month at their scale: `[cents]` (tokens for grey-zone review only; the
  verdict cache means one review protects everyone)
- Proposed price: `[price]` per subscriber-month, or a flat feed licence of `[amount]`
- Break-even for them: prevents `[x]` support calls per `[y]` subscribers per month

## 5. The closer — they become part of stopping it
- The takedown feed (`/api/partner/clusters`): operations, not URLs — the same call centre seen
  across `[households]` households, with callback numbers, payout wallets and tooling attached
- Reports to IC3 / APWG / registrars go out with their name on them if they want it
- Their fraud team gets a monthly "operations we took down" summary: a story for their board, not just
  a line item

## 6. Ask
A 90-day pilot on `[one region / one segment]` with a shadow phase first: feed applied in log-only
mode for two weeks, then enforced. Success criteria agreed up front: `[fpr ceiling]`, `[support-call
reduction]`, `[customer NPS on the block page]`.

## What to bring
- The corpus report (`corpus/runs/<run>.report.md`), worst-false-positives page open
- `/center` on a laptop, with real (redacted) operations visible
- The RPZ file, on a USB stick, so their DNS engineer can load it on the spot
- Privacy policy and terms, reviewed by counsel
