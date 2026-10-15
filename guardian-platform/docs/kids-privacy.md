# Kids protection: privacy review input

Status: **message-pattern detection is not built.** This note is the input for the privacy review
that has to happen before it is. What *is* built today (area 5, `guardian_features/kids.py`) is listed
first so the review can see the line between the two.

## What Guardian does for a child's phone today

| Feature | What is read | What is kept | Who sees it |
|---|---|---|---|
| Gaming-scam blocking (DNS category `gaming_scams`) | Every website name the phone looks up, in memory, for the instant it takes to match a list | A daily *count* of blocked lookups. Never which site, never which device | Parents see the weekly count on the family page |
| Purchase alerts | Google Play / app-store receipt notifications on the child's phone: app name, amount, currency. Parsed on the phone; the notification text itself never leaves it | Amount and time of every purchase. The app name only when the purchase was over the family limit | Parents' phones get the alert. The child sees "your parents have been told" |
| Child profile | Nothing read | A label (first name is enough), the purchase limit | The household |
| Kid card | Nothing read | Nothing | The child |

No contacts, no messages, no location, no browsing history. The DNS category applies to the whole
household (Guardian blocks by name for every device), so switching it on for a child also blocks
"free Robux" sites on grandma's tablet, which nobody minds.

## What message-pattern detection would mean (NOT built)

The idea: spot the opening moves of a grooming or scam conversation ("don't tell your parents",
"send me a photo and I'll give you Robux", "add me on this other app", "what's your address"), the way
Guardian already spots scam texts for adults.

### What would be read
* Incoming and outgoing notifications from chat apps on the child's phone (Discord, Roblox chat, game
  chats, SMS), through the same notification listener the purchase alerts use. Only notifications:
  Guardian cannot read inside an app.
* Each notification would be matched **on the phone** against a fixed list of phrase patterns. The
  text would not be sent anywhere unless a pattern matched.

### What would be kept
* Nothing for ordinary messages. Not the text, not who it was from, not a count.
* For a matched message: the pattern category (for example "secrecy", "off-platform move",
  "gift for a photo"), the app, the time, and the matched phrase itself (so a parent can recognise it).
  Never the whole message, never the other person's name or handle.
* Kept for 30 days, then deleted.

### Who would see it
* The parents' phones get an alert with the category and the matched phrase.
* The child gets the kid card ("this looks like a scam, here's why") at the same time: the goal is
  that the child learns the pattern, not that the parent reads over their shoulder.
* Nobody else: not the admin panel, not the trusted circle, not the AI node (the phrase list is
  rules only; nothing is sent to a model).

### Parent-consent flow (proposed)
1. Only an adult device in the household can switch it on, from the family page, per child.
2. The switch shows this page's summary ("What is read / kept / who sees it") and needs a tap on
   "I understand".
3. The child's phone shows a plain-words notice when it is on ("Guardian is watching for scam patterns
   in chat notifications on this phone. It does not read your messages.") and the setting is visible
   in the child's Guardian app, not hidden.
4. Teenagers (13+) should be asked too: the child's app shows the same notice with "OK, I know".
   Guardian cannot verify age; the parent chooses.
5. Switching it off deletes everything kept.

### Open questions for the review
* Is "matched phrase only" enough context for a parent, or does it invite more reading?
* Should alerts go to the child first, with a delay before the parent, for older children?
* Which apps? Game chats are where gaming scams start; family group chats should never be in scope.
* False positives ("don't tell mum about her birthday present") — how calm can the parent alert be?
* Legal: COPPA (US) treats notification text as personal information when a service processes it;
  on-device matching with nothing stored for non-matches is the design that keeps Guardian out of
  that, and it must stay that way.

Until the review answers these, Guardian does not read a child's messages, full stop.
