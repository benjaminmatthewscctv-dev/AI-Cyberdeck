# Security Center — browser extension (Chrome, Edge, Firefox)

Fixes the two DNS blind spots: it sees the full URL, and it shows a friendly
block page instead of a browser error.

What it does
- Before a page loads, asks `/api/ext/check` and redirects to `blocked.html` on
  block/hold. Verdicts are cached per domain (allow 6 h, block 5 min so
  trusted-contact approvals take effect fast). Overrides from the dashboard are
  pulled every 15 min (`/api/ext/policy`).
- On each page, `content.js` looks for: password forms posting off-domain, brand
  name + password field on a non-brand domain, fake virus/browser-lock pages
  with a phone number, remote-control download links. Hard signals are sent to
  `/api/ext/report`, which holds the page and notifies the trusted contact.
- Cancels downloads of remote-control installers (AnyDesk, TeamViewer, …) and
  reports them. This is the single highest-value action in the whole product.
- Fails open if the server is unreachable: DNS filtering is still underneath.

Install (developer mode)
- Chrome/Edge: `chrome://extensions` → Developer mode → Load unpacked → this folder.
- Firefox: `about:debugging#/runtime/this-firefox` → Load Temporary Add-on → `manifest.json`.
Then open the extension's Settings, paste the server address and the link code
from the dashboard (Devices → Link a browser), and Save and test.

Link from the admin panel (no pasting): with the extension loaded, open the Guardian admin panel in the same
browser (`http://127.0.0.1:8080/admin`, or the tailnet address), go to **Quick setup** and press **Link this browser**.
`link.js` runs only on the Guardian origins (`http://127.0.0.1:8080`, `http://localhost:8080`, `http://192.168.1.32:8080`,
`https://laptop-r4uvue36.tail06adb8.ts.net`, paths `/admin*` and `/app*`), marks the page
(`document.documentElement.dataset.guardianExtension = <version>`) and carries one same-origin message each way:
page → `{source: "guardian-admin", type: "link", payload: {server, token, agent}}`, answer →
`{source: "guardian-extension", type: "linked", ok, detail}`. The background worker accepts it only from its own
content script on one of those origins, checks the payload (`linkcheck.js`: server on the list, token `gd_…`, helper
port 1024–65535), stores it in the same keys the options page uses (plus the desktop helper's port and secret when the
sentinel has registered), runs the "Save and test" check and puts the old settings back if it fails. The options page
then shows "Linked from the admin panel on <date>". Nothing is logged. Test: `node extension/test/linkcheck.test.mjs`.

Publishing: zip this folder for the Chrome Web Store / AMO. Managed deployment
(credit-union laptops): push `server` and `token` via `chrome.storage.managed`
policy; `api.js` reads `chrome.storage.local` — swap to `managed` first for fleets.

## Local agent (optional)
With the desktop sentinel (`agent/`) running on the same PC, turn on **Send browser events to the local agent**
in the options page. The extension then posts to `http://127.0.0.1:8377/event`:
site visited (origin + path, with the verdict), search query, download file name, the *type* of a
focused sensitive field (password / card / otp / ssn / routing / account — never its value), and the
title of a page that looks like a fake virus alert. Loopback only; if the agent is not running the
request fails silently and nothing changes.
Two more things go over the same loopback: each download also carries where it came from as
scheme + host only (`url: "https://dl.example.com"`, never the path or query) so the sentinel's download
guard can list it among the file's expected servers; and once a week (plus on every new install) the
list of installed extensions (`chrome.management.getAll()`: id, name, permissions, install type, enabled
— the `management` permission) so the sentinel can report the risky ones. The sentinel scores them;
names of ordinary extensions never leave the PC.

## Checkout guard: "Check purchases before I pay" (Guardian 2)
On by default; the switch is in the options page. `checkout.js` (loaded after `carthash.js`) runs on every page but
does nothing unless the page looks like a checkout: the address contains checkout / cart / basket / payment /
order review, or the page has a card-number field or a "Place order" button. On a checkout page it reads:
- the merchant: the shop's registered domain (the background worker always re-derives it from the tab's address),
- the total: the largest currency figure next to the word "total" (savings and discounts are skipped), or a
  JSON-LD `Order`'s `totalPaymentDue`,
- the items, when the page shows them: a JSON-LD `Order` (`orderedItem` / `acceptedOffer`) or common cart rows
  (`cart-item`, `line-item`, `basket-item`… with a price in them): name, quantity, price. Nothing else: never card
  numbers, addresses or form values.

It computes the cart hash exactly like `purchases.cart_hash()` (see the comment at the top of `carthash.js`), and the
background worker posts `{actor: human, channel: "web", merchant, amount, currency, items, cart_hash}` to
`/api/f/purchases/request` with the device token. A small box on the page shows the answer: OK to pay (with the budget
left), waiting for your OK on your phone, waiting for your family, or stopped with the reason. Pending answers are
re-read every 6 s from `GET /api/f/purchases/{id}` for up to 30 minutes. If the total or the items change, it asks
again (at most 12 times per page). A stopped purchase (L4) also covers the "Place order" button and holds its clicks
and form submit; "Ask my family" sends the circle a question about it (`/api/circle/ask`) and keeps the button covered.

Tests: `node extension/test/carthash.test.js` (expected hashes produced by the Python function), and
`guardian/tests/test_ext_carthash.py`, which compares carts against `purchases.cart_hash()` live.

## Privacy: Global Privacy Control and Email Trail aliases (Part 8B)
- **Send Global Privacy Control** (options, on by default): every request carries `Sec-GPC: 1` (static
  declarativeNetRequest ruleset `gpc`, `gpc_rules.json`) and pages see `navigator.globalPrivacyControl === true`
  (`gpc.js`, registered by the background worker in the page's own world at document_start). Turning the switch off
  disables the ruleset and unregisters the script. Permissions added: `declarativeNetRequest`, `scripting`.
- **Offer a Guardian alias on sign-up forms** (options, on by default): `trailalias.js` puts a small "Use a Guardian
  alias for this site" button under the email field of a sign-up form (not on sign-in forms). Only when it is clicked
  does the background worker post `{site: <the tab's registered domain>, source: "extension", privacy_url?: <the page's
  own privacy link, same site, no query>}` to `/api/f/trail/aliases` with the device token; the alias that comes back
  is filled into that one field. The form is never submitted.

Tests: `node extension/test/trail.test.mjs` and `guardian/tests/test_trail.py::test_extension_sends_gpc_and_offers_aliases`.
