# Kids protection: what Guardian reads, keeps and shows

Status: **message-pattern detection is built (item #25, October 2026), behind a parent's consent switch.**
This page describes exactly what it does. The code is `guardian/guardian_features/kids.py` (server) and the
phone's MessageWatch; the phrase list is `KID_PATTERNS` in `kids.py`, mirrored to the phone by
`GET /api/f/kids/patterns`.

## What Guardian does for a child's phone

| Feature | What is read | What is kept | Who sees it |
|---|---|---|---|
| Gaming-scam blocking (DNS category `gaming_scams`) | Every website name the phone looks up, in memory, for the instant it takes to match a list | A daily *count* of blocked lookups. Never which site, never which device | Parents see the weekly count on the family page |
| Purchase alerts | Google Play / app-store receipt notifications on the child's phone: app name, amount, currency. Parsed on the phone; the notification text itself never leaves it | Amount and time of every purchase. The app name only when the purchase was over the family limit | Parents' phones get the alert. The child sees "your parents have been told" |
| Child profile | Nothing read | A label (first name is enough), the purchase limit, and the parent's consent flag for message patterns (on/off, when, from which phone) | The household |
| Kid card | Nothing read | Nothing | The child |
| **Message patterns** (off until a parent switches it on) | See below | See below | See below |
| Teen cue pack (#24) | Only what the teen chooses to paste into "Is this legit?" | The same as any check: a score and a category, never the text | The teen; the family page shows a weekly count per teen |

No contacts, no location, no browsing history. The DNS category applies to the whole household (Guardian
blocks by name for every device), so switching it on for a child also blocks "free Robux" sites on grandma's
tablet, which nobody minds.

## Message patterns: exactly what happens

### What is read
* Chat notifications on the child's phone (Discord, Roblox chat, Snapchat, game chats, SMS), through the
  same Android notification listener the purchase alerts use. Only the notification text: Guardian cannot
  read inside an app, and reads nothing when the setting is off.
* Each notification is matched **on the phone** against the fixed phrase list below. The text itself is never
  sent to the server, never sent to the AI node, never written to disk on the phone.
* The phone may only scan when `GET /api/f/kids/patterns` reports `consent: true` for that phone. The server
  refuses (`403`) any pattern report from a phone without consent, so a phone that scans without it gains
  nothing.

### The phrase list (`KID_PATTERNS`)
| id | Category shown to the parent | Examples of phrases matched |
|---|---|---|
| `move_private` | Wants to move the chat somewhere private | "add me on snap / discord / telegram", "let's talk somewhere private", "text me instead" |
| `secrecy` | Asks to keep it secret | "don't tell your parents", "our secret", "keep this between us", "delete this chat" |
| `photo_request` | Asks for a photo or the camera | "send a pic", "turn on your camera", "show me your face", "pics for robux" |
| `currency_ask` | Asks for game currency codes or gift cards | "robux code", "gift card code", "v-bucks code", "send me the code" |

The whole list is visible to the child in their Guardian app. There is no hidden list.

### What is sent and kept
* For an ordinary message: **nothing**. Not the text, not who it was from, not a count.
* For a matched message the phone posts `POST /api/f/kids/pattern {pattern_ids: ["secrecy"], app: "Discord"}`.
  The server keeps **the category (or categories), the app name and the time** in `kid_pattern_hits`.
  Never the message, never the matched phrase, never the other person's name or handle.
* Kept for **30 days**, then deleted automatically. Switching consent off deletes everything kept for that
  child immediately.

### Who sees it
* **The child**, first and at the same moment: the calm card ("Something about that message looks like a
  scam. Here's why.") with one plain line per pattern that matched. The aim is that the child learns the
  pattern, not that a parent reads over their shoulder.
* **The parents' phones** (every non-child phone in the household): one line with the category, the app and
  the time, for example *"Ellie's phone saw a message in Discord at 4:12 PM with the signs of a scam: asks to
  keep it secret. Nothing to do right now; Guardian showed them why it looks wrong."*
  The alert is loud (`escalate`, goes through the assurance court like every serious alert) **only** for a
  photo request, or for a move-to-private-chat together with secrecy in the same message. Everything else is
  a quiet note.
* **The family page** shows, per child, that patterns are on and how many hits there were this week.
* **Nobody else**: not the trusted circle, not a caregiver, not the AI node (the list is rules only), not the
  admin panel beyond the weekly count.

### The consent toggle
1. Only a **parent's phone** (any household phone that is not a child's) or the **family page** (admin
   session) can switch it on, per child: `POST /api/f/kids/profile {patterns: true, device: <child's phone>}`.
   A child's phone trying to switch it on for itself or for another child gets `403`.
2. The switch shows this summary (the server returns it as `consent_text`) and needs a tap on "I understand".
3. The server records who switched it on and when (`patterns_consent_by`, `patterns_consent_ts`).
4. The child's phone shows a plain-words notice while it is on: *"Guardian is watching for scam patterns in
   chat notifications on this phone. It does not read your messages."* The setting is visible in the child's
   app, not hidden, and the full phrase list is one tap away.
5. Teenagers (13+) should be told too: the child's app shows the same notice with "OK, I know". Guardian
   cannot verify age; the parent chooses.

### How to turn it off
* From a parent's phone or the family page: `POST /api/f/kids/profile {patterns: false, device: <child's phone>}`.
* Or remove the child profile altogether (`{child: false}` from the child's phone).
* Either way every stored pattern hit for that child is deleted at once, and the phone stops scanning at its
  next sync (it re-reads `consent` from `GET /api/f/kids/patterns`).

### What we decided from the earlier review questions
* **Matched phrase or category only?** Category only. The phrase is not kept or sent; the child sees which
  line of the card applied, the parent sees the category.
* **Child first?** Both at the same time, but the parent's line is quiet unless it is a photo request or
  private-move-plus-secrecy. A quiet note does not demand a conversation.
* **Which apps?** Whatever the notification listener sees; family group chats will trigger false positives
  ("don't tell mum about her present"), which is why the parent's message is calm and never includes the text.
* **COPPA.** Matching happens on the device; the service receives and stores no message content, only
  category / app / time with a parent's recorded consent. It must stay that way: any change that sends text
  to the server needs this page updated first.
