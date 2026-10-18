# Privacy Policy — Guardian Security Center (draft)

> **Draft for counsel review.** This describes what the software actually does, so a lawyer can turn
> it into a policy for your jurisdiction. Do not publish as-is. Nothing here is legal advice.

_Last updated: [date]. Operated by [legal entity], Huntsville, Alabama._

## The short version
- We block scam websites and warn about scam calls. To do that we look at **where** your devices
  connect, not **what** you do there.
- Sites we allow are **counted, never logged**. Only blocked or held sites are recorded, with the
  device name and the reason.
- Your trusted contact is told the device and the kind of threat — **never the site or the number**.
- Call listening happens **on your phone**. No audio is recorded or uploaded, ever.
- If you choose to send a scam record, personal details are **removed on your device first**, and the
  record is **sealed so our servers cannot read it**.
- If you use purchase approvals and budgeting, Guardian keeps **what you bought from whom and for how much**
  (merchant, category, amount) for 13 months, so it can keep your budget. Never a card or account number.
- We do not sell data, show ads, or share your information with advertisers.

## What we collect and why
| Data | Why | Where it lives | How long |
|---|---|---|---|
| Account email, password hash, household name | to sign you in and bill you | our server | until you delete the account |
| Device names and link codes (hashed) | to know which device asked | our server | until you unlink |
| **Blocked or held** site addresses, with device and reason | so your trusted contact can decide, and so you can see what was stopped | our server | 90 days, or until you delete them |
| **Allowed** site addresses | — | **not stored** | — |
| Daily counts of lookups and blocks | to show you a summary | our server | 1 year |
| Caller reputation reports (phone numbers, **salted and hashed**) | to warn everyone about numbers hitting many people | our server | 30-day decay |
| Scam records you choose to send (see below) | to improve detection and report scam operations | sealed envelope on our server; opened only on an offline analysis machine | envelope deleted after 7 days; derived patterns (counts only) kept |
| Desktop sentinel telemetry (program names, signers, window titles with details removed) | to spot remote-control scams in progress | your PC; sent only inside a sealed scam record | see above |
| **Purchase records** (Guardian 2): merchant name, website, category, amount, currency, which family member, and who acted (the person, an AI assistant or a card); item lines keep only name, quantity and price | to approve purchases before they happen and to keep the family's budget | the household's Guardian | 13 months |
| Budget envelopes and approval limits (category, monthly limit, rollover; the three approval thresholds, blocked categories, allowed / blocked merchants) | to decide which purchases need a tap or a family sign-off | the household's Guardian | until you change or delete them |
| Approval tokens (stored as a hash, bound to one cart) | to prove at checkout that this exact cart was approved | the household's Guardian | 1 day (each is usable once, for 15 minutes) |
| AI-assistant ("agent") tokens (stored as a hash) and their spending limits | so an assistant can ask before it buys | the household's Guardian | until you revoke the assistant |
| Card controls (lock, limits, allowed / blocked merchant types) for a Guardian card | to apply the family's rules to every charge | the household's Guardian | until the card is removed |
| Your onboarding answers and spending profile (comfort with technology, money goals, who signs off; spend by category, hour and weekday, usual merchants) | so explanations and suggestions fit you | the household's Guardian | until you change them; the profile is recomputed from purchase records |

### Budgeting and purchase approvals (Guardian 2)
Approving purchases and keeping a budget cannot work on counts alone, so — unlike the rest of Guardian — purchase
records keep the **merchant name and the amount**. They never keep a card number, an account number, a card security
code or a delivery address. A purchase made by a Guardian card in sandbox mode is simulated; no real card number exists.
When a card partner is connected, the partner's issuing processor holds the card number and Guardian sees only the
merchant, the amount and the decision. Your purchase records are visible to you and, for purchases that need a family
sign-off, to the verifiers in your trusted circle; a caregiver can see them but cannot approve. The AI that writes the
explanations runs on the household's own PC and reads only your own records (or, for a verifier, the records they are
asked to sign off). [Counsel: confirm whether purchase records and agent authorisations bring any consumer-finance
disclosure obligations once a card program is live.]

## Scam records
When a call or a desktop session looks like a scam, the app may ask whether to send a record. Before
anything leaves the device, we remove: names, Social Security numbers, card and account numbers,
routing numbers, one-time codes, gift card codes, dates of birth, street addresses, and any long
number. Dollar amounts and the caller's own callback numbers, email addresses and cryptocurrency
addresses are kept because they identify the **scammer**, not you. The record is then encrypted to a
key that exists only on an offline machine. Our internet-facing server stores a blob it cannot open.
Declining sends nothing. You can turn the prompt off in Settings.

## What we share, and with whom
- **Your trusted contact:** device name, kind of threat, time. Not the site or number.
- **Payment processor (Stripe):** email and plan, if you pay. We never see your card number.
- **Law enforcement and anti-fraud organisations (IC3, APWG, registrars, hosting providers):**
  attacker infrastructure only — scam domains, hosting addresses, callback numbers, payout wallets,
  tools used. These reports contain no victim data. We do not identify individuals.
- **Partners (carriers, credit unions) who license our feed:** the same attacker-infrastructure list,
  and aggregate accuracy statistics. Never household data.
- We do not sell personal information and do not use it for advertising.

## Call recording and consent
Listen-along transcribes on your phone; nothing is recorded. Some US states require every party's
consent to record a call. Transcription for your own real-time warning is generally treated
differently from recording, but **you are responsible for compliance where you live**, and the app
shows a notice before listening starts. [Counsel: confirm treatment of on-device transcription in
two-party-consent states; list them.]

## Children
Not directed at children under 13. [Counsel: COPPA language.]

## Your choices
Delete a device, a held record, a household member, or the whole account from the dashboard. Deleting
the account removes everything except records already sent to law-enforcement or partner feeds, which
contain no personal information. Export your data from Settings.

## Security
Encryption in transit (TLS), device certificates for capture uploads, encryption at rest for scam
records, no shared administrator logins, and an audit log of every export. We will notify you of a
breach affecting your data within [72 hours / statutory period]. [Counsel: state breach-notification
obligations; Alabama Data Breach Notification Act 2018.]

## Contact
[email] · [postal address]
