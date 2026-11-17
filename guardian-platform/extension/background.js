import { call, settings, registeredDomain } from "./api.js";
import "./check-menu.js";                 // right-click "Check with Guardian"
import { trustedLinkSender, validateLinkPayload } from "./linkcheck.js";

// ---------------------------------------------------------------- cache
// Verdicts are cached per *host*, not per registered domain: on shared apexes (github.io, pages.dev,
// sites.google.com…) every sibling is a different site. Policy overrides from the household are
// per registered domain, which is what the dashboard edits. Allowed hosts cache long, blocks short
// (so an approval from the trusted contact takes effect quickly).
const TTL = { allow: 6 * 3600e3, warn: 3600e3, block: 300e3, hold: 60e3 };
const cache = new Map();          // host -> {verdict, exp}
let policy = { allow: [], block: [], exp: 0 };

async function refreshPolicy() {
  try {
    const p = await call("/api/ext/policy");
    policy = { allow: Array.isArray(p.allow) ? p.allow : [], block: Array.isArray(p.block) ? p.block : [],
               exp: Date.now() + (Number(p.ttl) || 900) * 1000 };
  } catch (_) { /* keep the old one */ }
}

function skipHost(host) {
  return !host || host === "localhost" || /^(\d+\.){3}\d+$/.test(host) || host.startsWith("[") || host.endsWith(".local");
}

async function verdictFor(url) {
  let host;
  try { host = new URL(url).hostname.toLowerCase(); } catch { return null; }
  if (skipHost(host)) return null;
  const dom = registeredDomain(host);
  if (policy.exp < Date.now()) await refreshPolicy();
  if (policy.allow.includes(dom)) return { action: "allow", score: 0, category: "override" };
  if (policy.block.includes(dom)) return { action: "block", score: 100, category: "override",
    page: { headline: "This site was blocked by your trusted contact", reasons: [], advice: "Ask them if you think this is a mistake." } };

  const hit = cache.get(host);
  if (hit && hit.exp > Date.now()) return hit.verdict;
  try {
    const v = await call("/api/ext/check", { url, context: "navigation" });
    if (cache.size > 2000) cache.clear();
    cache.set(host, { verdict: v, exp: Date.now() + (TTL[v.action] || TTL.allow) });
    return v;
  } catch (e) {
    return null;      // fail open: DNS filtering is still underneath us
  }
}

// ---------------------------------------------------------------- local agent feed
// If the desktop sentinel is running, tell it what the browser sees: site (origin + path, never the
// query), search, download, field *type*. Loopback only, authenticated with the per-install secret
// from `python -m sentinel hook`; silently absent when the agent isn't installed.
const SEARCH = /^(?:www\.)?(google\.[a-z.]+|bing\.com|duckduckgo\.com|search\.yahoo\.com)$/i;
async function agent(ev) {
  const { agentEnabled, agentPort, agentSecret } = await chrome.storage.local.get({ agentEnabled: false, agentPort: 8377, agentSecret: "" });
  if (!agentEnabled || !agentSecret) return;
  try {
    await fetch(`http://127.0.0.1:${agentPort}/event`, { method: "POST",
      headers: { "content-type": "application/json", "x-guardian-hook": agentSecret },
      body: JSON.stringify(ev), signal: AbortSignal.timeout(800) });
  } catch (_) {}
}
function feedNavigation(url, verdict) {
  let u; try { u = new URL(url); } catch (_) { return; }
  if (SEARCH.test(u.hostname)) {
    const q = u.searchParams.get("q") || u.searchParams.get("p") || "";
    if (q) return agent({ kind: "search", query: q.slice(0, 200) });
  }
  agent({ kind: "nav", url: u.origin + u.pathname, verdict: verdict?.action || null });
}

function blockPage(data) {
  return chrome.runtime.getURL("blocked.html") + "#" + encodeURIComponent(JSON.stringify(data));
}

// ---------------------------------------------------------------- navigation
// Top-level navigations and sub-frames are both checked: a scam kit iframed into an allowed page is
// still a scam kit. Only the top frame feeds the local agent.
chrome.webNavigation.onBeforeNavigate.addListener(async (d) => {
  const { enabled } = await settings();
  if (!enabled) return;
  const v = await verdictFor(d.url);
  if (d.frameId === 0) feedNavigation(d.url, v);
  if (!v) return;
  if (d.frameId === 0) setBadge(d.tabId, v);
  if (v.action === "block" || v.action === "hold") {
    let dom = "";
    try { dom = registeredDomain(new URL(d.url).hostname); } catch (_) {}
    chrome.tabs.update(d.tabId, { url: blockPage({
      headline: v.page?.headline, reasons: v.page?.reasons || v.reasons || [], advice: v.page?.advice,
      action: v.action, domain: dom, frame: d.frameId !== 0 }) });
  }
}, { url: [{ schemes: ["http", "https"] }] });

function setBadge(tabId, v) {
  const map = { allow: ["", "#2f7d4f"], warn: ["!", "#b8860b"], block: ["✕", "#a3231f"], hold: ["…", "#a3231f"] };
  const [text, color] = map[v.action] || ["", "#2f7d4f"];
  chrome.action.setBadgeText({ tabId, text });
  chrome.action.setBadgeBackgroundColor({ tabId, color });
}

// ---------------------------------------------------------------- messages from content.js and our own pages
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  if (!msg || typeof msg !== "object") return;
  if (msg.type === "guardian-link") {
    const origin = trustedLinkSender(sender, chrome.runtime.id);
    if (!origin) { reply({ ok: false, detail: "This page is not allowed to link the extension." }); return; }
    linkFromAdmin(msg.payload, origin).then(reply, () => reply({ ok: false, detail: "Linking did not finish. Try again." }));
    return true;
  }
  if (msg.type === "dom-signals" && sender.tab) {
    call("/api/ext/report", { url: sender.tab.url, signals: msg.signals, title: msg.title })
      .then((r) => {
        if (r.held) {
          try { cache.delete(new URL(sender.tab.url).hostname.toLowerCase()); } catch (_) {}
          let dom = ""; try { dom = registeredDomain(new URL(sender.tab.url).hostname); } catch (_) {}
          chrome.tabs.update(sender.tab.id, { url: blockPage({ headline: "This page was held for review", reasons: msg.labels,
            advice: "Your trusted contact has been told. They can allow it if it's genuine.", action: "hold", domain: dom }) });
        }
        reply(r);
      })
      .catch(() => reply({ ok: false }));
    return true;
  }
  if (msg.type === "status") {
    settings().then((s) => reply({ linked: !!(s.server && s.token), enabled: s.enabled, server: s.server }));
    return true;
  }
  if (typeof msg.type === "string" && msg.type.startsWith("purchase-") && sender.tab) {
    purchaseMessage(msg, sender).then(reply, () => reply({ ok: false }));
    return true;
  }
  if (msg.type === "trail-offer" && sender.tab) {
    trailOfferOn().then((on) => reply({ on }), () => reply({ on: false }));
    return true;
  }
  if (msg.type === "trail-alias" && sender.tab) {
    trailAlias(msg, sender).then(reply, () => reply({ ok: false, error: "unreachable" }));
    return true;
  }
  if (msg.type === "field-focus" && sender.tab) agent({ kind: "field_focus", field: String(msg.field || "").slice(0, 20) });
  if (msg.type === "alert-page" && sender.tab) agent({ kind: "alert_page", title: String(msg.title || "").slice(0, 160) });
});

// ---------------------------------------------------------------- "Link this browser" (link.js, admin panel)
// The admin panel hands over the server address, a fresh link code and (when the desktop sentinel has registered)
// its loopback port and secret. link.js only runs on the Guardian origins; trustedLinkSender() checks the sender
// again here. The values go into the same storage keys options.js uses, then the usual "Save and test" check runs;
// if it fails, the earlier settings are put back. Nothing here is logged.
const LINK_KEYS = ["server", "token", "agentEnabled", "agentPort", "agentSecret", "linkedAt", "linkedFrom"];
let linking = false;
async function linkFromAdmin(payload, origin) {
  const v = validateLinkPayload(payload, origin);
  if (!v.ok) return { ok: false, detail: v.detail };
  if (linking) return { ok: false, detail: "Already linking. Wait a moment and try again." };
  linking = true;
  try {
    const before = await chrome.storage.local.get(LINK_KEYS);
    const next = { server: v.server, token: v.token, linkedAt: Date.now(), linkedFrom: origin };
    if (v.agent) Object.assign(next, { agentEnabled: true, agentPort: v.agent.port, agentSecret: v.agent.secret });
    await chrome.storage.local.set(next);
    try {
      await call("/api/ext/policy");
    } catch (e) {
      const gone = LINK_KEYS.filter((k) => !(k in before));
      if (gone.length) await chrome.storage.local.remove(gone);
      await chrome.storage.local.set(before);
      return { ok: false, detail: e && e.message === "not-linked"
        ? "Guardian did not accept the new link code. Press Link this browser again."
        : "The extension could not reach Guardian at that address. Check the PC is on and try again." };
    }
    cache.clear();
    policy.exp = 0;
    refreshPolicy();
    const helper = v.agent ? ` It also tells the desktop helper${v.agent.machine ? " on " + v.agent.machine : ""} what it sees.` : "";
    return { ok: true, detail: "This browser is linked to Guardian." + helper };
  } finally {
    linking = false;
  }
}

// ---------------------------------------------------------------- checkout guard (checkout.js)
// "Check purchases before I pay" (options, default on). The content script reads the cart; the request goes from
// here with the device token, so the page never sees it. The merchant domain is always taken from the tab's own
// address, not from what the page says. Nothing is sent from a page that is not a checkout (checkout.js decides).
async function purchaseGuardOn() {
  const s = await chrome.storage.local.get({ server: "", token: "", enabled: true, checkPurchases: true, moneyOffUntil: 0 });
  // a household without the money app: purchase checks stay quiet, and the node is asked again after an hour
  return !!(s.server && s.token && s.enabled && s.checkPurchases) && !(Date.now() < s.moneyOffUntil);
}
const money2 = (v) => Math.round(Number(v) * 100) / 100;
function cleanPurchase(req, tabUrl) {
  let domain = "";
  try { const u = new URL(tabUrl); if (!/^https?:$/.test(u.protocol)) return null; domain = registeredDomain(u.hostname); } catch (_) { return null; }
  const r = req && typeof req === "object" ? req : {};
  const m = r.merchant && typeof r.merchant === "object" ? r.merchant : {};
  if (String(m.domain || "").toLowerCase() !== domain) return null;     // the hash was made with this domain
  const amount = money2(r.amount);
  if (!(amount > 0) || amount > 1e7) return null;
  const out = { actor: { kind: "human", id: "browser", name: "This browser" }, channel: "web",
    merchant: { name: String(m.name || domain).slice(0, 80), domain }, amount,
    currency: /^[A-Z]{3}$/.test(String(r.currency || "")) ? r.currency : "USD", cart_hash: String(r.cart_hash || "").slice(0, 64) };
  if (Array.isArray(r.items) && r.items.length) {
    out.items = r.items.slice(0, 50).map((i) => ({ name: String((i && i.name) || "").slice(0, 120), qty: Math.max(1, Math.round(Number(i && i.qty) || 1)), price: money2(i && i.price) || 0 }));
  }
  return out;
}
const asList = (d, ...keys) => Array.isArray(d) ? d : (keys.map((k) => d && d[k]).find(Array.isArray) || []);
async function purchaseMessage(msg, sender) {
  if (msg.type === "purchase-guard") return { on: await purchaseGuardOn() };
  if (!(await purchaseGuardOn())) return { ok: false, error: "off" };
  try {
    if (msg.type === "purchase-request") {
      const req = cleanPurchase(msg.req, sender.tab.url);
      if (!req) return { ok: false, error: "bad-request" };
      return { ok: true, decision: await call("/api/f/purchases/request", req) };
    }
    if (msg.type === "purchase-status") {
      // GET /api/f/purchases/{id} (the member's own request); an older server only has the history list.
      const id = String(msg.request_id || "");
      if (!id) return { ok: false };
      try { return { ok: true, item: await call("/api/f/purchases/" + encodeURIComponent(id)) }; }
      catch (e) { if (e && e.message === "not-linked") throw e; }
      const d = await call("/api/f/purchases?days=2&limit=100");
      const item = asList(d, "purchases", "requests", "items").find((x) => x && String(x.request_id ?? x.id) === id);
      return { ok: true, item: item || null };
    }
    if (msg.type === "purchase-ask-family") {
      const req = cleanPurchase(msg.req, sender.tab.url);
      if (!req) return { ok: false, error: "bad-request" };
      // The member asks the circle to look at a purchase Guardian stopped. purchases.py has no "ask the family about
      // a stopped purchase" request yet (re-posting the same cart would only log a second L4 and notify everyone
      // again), so it goes to the circle in words: no card numbers, no address. The page stays covered meanwhile.
      const reason = String(msg.reason || "").slice(0, 160);
      await call("/api/circle/ask", { kind: "other", score: 70,
        summary: `Guardian stopped a purchase of $${req.amount.toFixed(2)} at ${req.merchant.domain}${reason ? " (" + reason + ")" : ""}. Can you take a look before I pay?` });
      return { ok: true, asked_circle: true };
    }
  } catch (e) {
    if (e && e.message === "app-off") {
      await chrome.storage.local.set({ moneyOffUntil: Date.now() + 3600e3 });
      return { ok: false, error: "off" };
    }
    return { ok: false, error: e && e.message === "not-linked" ? "not-linked" : "unreachable" };
  }
  return { ok: false };
}

// ---------------------------------------------------------------- Email Trail aliases (trailalias.js)
// "Offer a Guardian alias on sign-up forms" (options, default on). Only after the person clicks the offer does this ask
// Guardian for an alias; the site is always taken from the tab's own address, never from the page. The page's
// privacy-policy link is passed along only when it is on the same site (Guardian saves a copy of the policy).
async function trailOfferOn() {
  const s = await chrome.storage.local.get({ server: "", token: "", enabled: true, trailOffer: true });
  return !!(s.server && s.token && s.enabled && s.trailOffer);
}
function samePrivacyUrl(raw, host) {
  try {
    const u = new URL(String(raw || ""));
    if (!/^https?:$/.test(u.protocol) || registeredDomain(u.hostname) !== registeredDomain(host)) return null;
    return u.origin + u.pathname;                // no query or fragment
  } catch (_) { return null; }
}
async function trailAlias(msg, sender) {
  if (!(await trailOfferOn())) return { ok: false, error: "off" };
  let host;
  try {
    const u = new URL(sender.tab.url);
    if (!/^https?:$/.test(u.protocol)) return { ok: false, error: "bad-page" };
    host = u.hostname.toLowerCase();
  } catch (_) { return { ok: false, error: "bad-page" }; }
  const body = { site: registeredDomain(host), source: "extension" };
  const pu = samePrivacyUrl(msg.privacy_url, host);
  if (pu) body.privacy_url = pu;
  try {
    const r = await call("/api/f/trail/aliases", body);
    const alias = r && r.alias && r.alias.alias;
    return typeof alias === "string" && alias.includes("@") ? { ok: true, alias } : { ok: false, error: "server" };
  } catch (e) {
    const m = (e && e.message) || "";
    return { ok: false, error: m === "not-linked" ? "not-linked" : m === "server-503" ? "not-set-up"
      : m === "server-403" ? "confirm-on-phone" : "unreachable" };
  }
}

// ---------------------------------------------------------------- Global Privacy Control
// "Send Global Privacy Control" (options, default on): every request carries Sec-GPC: 1 (static ruleset "gpc" in
// gpc_rules.json) and pages see navigator.globalPrivacyControl === true (gpc.js, registered in the page's own world).
// Turning the switch off disables both. Nothing is read or sent.
const GPC_SCRIPT = { id: "guardian-gpc", js: ["gpc.js"], matches: ["http://*/*", "https://*/*"], runAt: "document_start",
                     allFrames: true, world: "MAIN" };
async function applyGpc() {
  const { gpc } = await chrome.storage.local.get({ gpc: true });
  try {
    await chrome.declarativeNetRequest.updateEnabledRulesets(gpc ? { enableRulesetIds: ["gpc"] } : { disableRulesetIds: ["gpc"] });
  } catch (_) {}
  try {
    const have = await chrome.scripting.getRegisteredContentScripts({ ids: [GPC_SCRIPT.id] });
    if (gpc && !have.length) await chrome.scripting.registerContentScripts([GPC_SCRIPT]);
    if (!gpc && have.length) await chrome.scripting.unregisterContentScripts({ ids: [GPC_SCRIPT.id] });
  } catch (_) {}
}
chrome.storage.onChanged.addListener((changes, area) => { if (area === "local" && "gpc" in changes) applyGpc(); });
if (chrome.runtime.onStartup) chrome.runtime.onStartup.addListener(() => applyGpc());
applyGpc();

// ---------------------------------------------------------------- screen share
// An extension cannot see getDisplayMedia from the outside, and tabCapture is not ours. What it can see
// is a tab whose title says it is sharing ("<site> is sharing your screen", "Stop sharing", "Screen share
// - Meet"): relay that to the sentinel, which also watches Chrome's own "is sharing your screen" bar via
// the desktop window titles. One relay per tab per title, so a long call does not spam the loopback.
const SHARING = /is sharing your screen|stop sharing|screen share/i;
const sharedTabs = new Map();      // tabId -> last title relayed
function screenShareTitle(tabId, title) {
  if (!title || !SHARING.test(title) || sharedTabs.get(tabId) === title) return;
  sharedTabs.set(tabId, title);
  if (sharedTabs.size > 200) sharedTabs.clear();
  agent({ kind: "screen_share", title: String(title).slice(0, 160) });
}
chrome.tabs.onUpdated.addListener((tabId, change, tab) => {
  if (change.title !== undefined) screenShareTitle(tabId, change.title);
  else if (change.audible || change.status === "complete") screenShareTitle(tabId, tab && tab.title);
});
chrome.tabs.onRemoved.addListener((tabId) => sharedTabs.delete(tabId));

// ---------------------------------------------------------------- downloads
// Remote-control installers are the single most damaging thing a scam page can hand someone. Pause
// them, always, and let the trusted contact decide. The file name is usually unknown at onCreated
// (it arrives in onDeterminingFilename on Chrome / onChanged elsewhere), so both are watched.
const RC = /(anydesk|teamviewer|ultraviewer|logmein|supremo|rustdesk|screenconnect|connectwise|gotoassist|splashtop|zoho ?assist|quicksupport)/i;
const seen = new Set();
async function stopRemoteTool(item, name) {
  if (seen.has(item.id)) return;
  seen.add(item.id);
  if (seen.size > 500) seen.clear();
  try { await chrome.downloads.cancel(item.id); } catch (_) {}
  try { await chrome.downloads.erase({ id: item.id }); } catch (_) {}
  try { await call("/api/ext/report", { url: item.referrer || item.url, signals: ["remote_control_download"], title: name }); } catch (_) {}
  chrome.tabs.create({ url: blockPage({
    headline: "A remote-control program was stopped from downloading",
    reasons: ["Programs like this let a caller take over your computer", "No bank or tech company needs this"],
    advice: "If someone on the phone asked you to do this, hang up. Your trusted contact has been told.",
    action: "block", domain: "" }) });
}
function baseName(s) { return (s || "").split(/[\\/]/).pop().split("?")[0].slice(0, 120).toLowerCase(); }
// Where the bytes came from, as scheme + host only (never the path or query): the sentinel's download
// guard adds it to the file's expected servers and the server shows it next to the verdict.
function originOf(url) { try { const u = new URL(url || ""); return /^https?:$/.test(u.protocol) ? u.origin : ""; } catch (_) { return ""; } }
async function inspectDownload(item, filename) {
  const { enabled } = await settings();
  if (!enabled) return;
  const name = baseName(filename || item.filename) || baseName(item.url);
  if (name) {
    const ev = { kind: "download", name };
    const origin = originOf(item.finalUrl || item.url) || originOf(item.referrer);
    if (origin) ev.url = origin;
    agent(ev);
  }
  if (RC.test(name) || RC.test(baseName(item.url))) stopRemoteTool(item, name);
}
chrome.downloads.onCreated.addListener((item) => inspectDownload(item));
if (chrome.downloads.onDeterminingFilename) {
  chrome.downloads.onDeterminingFilename.addListener((item, suggest) => { inspectDownload(item, item.filename); suggest(); });
} else {
  chrome.downloads.onChanged.addListener(async (delta) => {
    if (!delta.filename?.current) return;
    const [item] = await chrome.downloads.search({ id: delta.id });
    if (item) inspectDownload(item, delta.filename.current);
  });
}

// ---------------------------------------------------------------- installed extensions (weekly audit)
// A browser add-on that can read every site, alter traffic, run code in tabs or talk to native programs
// is as dangerous as a remote tool, and scam "support" installs them. Once a week (and on every new
// install) the list goes to the local sentinel, which scores it with the same rules and reports only the
// risky ones to the server. Benign extensions' names never leave the PC. Everything is guarded so a
// browser without the `management` API is a no-op.
const EVERY_SITE = /^(<all_urls>|\*:\/\/\*\/\*|https?:\/\/\*\/\*|file:\/\/\/\*)$/;
export function scoreExtension(x) {
  const perms = [...(x.permissions || []), ...(x.hostPermissions || [])];
  const has = (p) => perms.includes(p);
  let points = 0; const reasons = [];
  if (perms.some((p) => EVERY_SITE.test(p))) { points += 2; reasons.push("can read and change every site you visit"); }
  if (has("webRequest") || has("webRequestBlocking") || has("declarativeNetRequestWithHostAccess")) { points += 1; reasons.push("can watch or alter web traffic"); }
  if (has("tabs") && has("scripting")) { points += 1; reasons.push("can run its own code in your open tabs"); }
  if (has("nativeMessaging")) { points += 2; reasons.push("can talk to programs installed on this computer"); }
  const sideloaded = x.installType === "development" || x.installType === "sideload";
  if (sideloaded) { points += 3; reasons.push("was not installed from the browser's own store"); }
  const risky = x.enabled !== false && ((sideloaded && reasons.length > 1) || points >= 4);
  return { points, reasons, risky };
}
function extensionItem(x) {
  return { id: x.id, name: String(x.name || "").slice(0, 80), perms: [...(x.permissions || []), ...(x.hostPermissions || [])].slice(0, 60),
           installType: x.installType || "", enabled: x.enabled !== false };
}
async function auditExtensions(event) {
  if (!chrome.management?.getAll) return;
  let all;
  try { all = await chrome.management.getAll(); } catch (_) { return; }
  const items = all.filter((x) => x.type === "extension" && x.id !== chrome.runtime.id).map(extensionItem);
  for (let i = 0; i < items.length; i += 12) agent({ kind: "extensions", items: items.slice(i, i + 12), event });   // stays under the feed's body limit
}
if (chrome.management?.onInstalled) {
  chrome.management.onInstalled.addListener((x) => {
    if (x.type !== "extension" || x.id === chrome.runtime.id) return;
    if (scoreExtension(x).risky) agent({ kind: "extensions", items: [extensionItem(x)], event: "installed" });
  });
}

chrome.alarms.create("policy", { periodInMinutes: 15 });
chrome.alarms.create("extensions", { periodInMinutes: 7 * 24 * 60 });
chrome.alarms.onAlarm.addListener((a) => {
  if (a.name === "policy") refreshPolicy();
  if (a.name === "extensions") auditExtensions("audit");
});
chrome.runtime.onInstalled.addListener(() => { refreshPolicy(); auditExtensions("audit"); applyGpc(); });
