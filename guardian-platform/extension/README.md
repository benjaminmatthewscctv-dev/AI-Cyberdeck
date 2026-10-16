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
