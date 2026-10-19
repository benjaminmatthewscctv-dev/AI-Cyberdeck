// "Link this browser" from the admin panel: who may hand the extension its server address and link code, and what
// a valid hand-over looks like. Used by background.js (the only place that acts on it) and by
// test/linkcheck.test.mjs. Keep GUARDIAN_ORIGINS in step with the link.js entries in manifest.json.
//
// The admin page posts {server, token, agent: {port, secret, machine} | null} to link.js (same origin only), link.js
// forwards it here through chrome.runtime.sendMessage. Nothing in this file logs or keeps the values.

// [TESTING-PHASE] the plain-http LAN origin (192.168.1.32:8080) is a testing-phase allowance like options.js's.
export const GUARDIAN_ORIGINS = Object.freeze([
  "http://127.0.0.1:8080",
  "http://localhost:8080",
  "http://192.168.1.32:8080",
  "https://laptop-r4uvue36.tail06adb8.ts.net",
]);

// The origin of a URL when it is one of the Guardian origins, else "".
export function guardianOrigin(url) {
  try {
    const u = new URL(String(url || ""));
    return GUARDIAN_ORIGINS.includes(u.origin) ? u.origin : "";
  } catch (_) {
    return "";
  }
}

// Is this message really from link.js on a Guardian admin or web-app page? `sender` is chrome.runtime.MessageSender.
export function trustedLinkSender(sender, runtimeId) {
  if (!sender || typeof sender !== "object" || !runtimeId || sender.id !== runtimeId) return "";
  if (sender.frameId !== undefined && sender.frameId !== 0) return "";       // top frame only
  const origin = guardianOrigin(sender.url);
  if (!origin) return "";
  if (sender.origin !== undefined && sender.origin !== origin) return "";    // Chrome 80+ also reports the origin
  return origin;
}

const TOKEN_RE = /^gd_[A-Za-z0-9_-]{20,200}$/;
const SECRET_RE = /^[A-Za-z0-9_-]{16,200}$/;

// Returns {ok: true, server, token, agent: {port, secret, machine} | null} or {ok: false, detail}.
// `senderOrigin` is the (already trusted) origin of the admin page that sent it.
export function validateLinkPayload(payload, senderOrigin) {
  const bad = (detail) => ({ ok: false, detail });
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return bad("The link details were missing.");

  let u;
  try { u = new URL(String(payload.server || "")); } catch (_) { return bad("The Guardian address was not a web address."); }
  if (u.protocol !== "http:" && u.protocol !== "https:") return bad("The Guardian address must start with http:// or https://.");
  if (u.username || u.password) return bad("The Guardian address must not carry a user name or password.");
  if (u.origin !== senderOrigin && !GUARDIAN_ORIGINS.includes(u.origin)) return bad("That Guardian address is not one this extension knows.");
  const server = u.origin;

  const token = typeof payload.token === "string" ? payload.token : "";
  if (!TOKEN_RE.test(token)) return bad("The link code was not in the right form.");

  let agent = null;
  if (payload.agent !== null && payload.agent !== undefined) {
    const a = payload.agent;
    if (typeof a !== "object" || Array.isArray(a)) return bad("The desktop helper details were not in the right form.");
    const port = a.port;
    if (!Number.isInteger(port) || port < 1024 || port > 65535) return bad("The desktop helper port must be between 1024 and 65535.");
    const secret = typeof a.secret === "string" ? a.secret : "";
    if (!SECRET_RE.test(secret)) return bad("The desktop helper secret was not in the right form.");
    const machine = typeof a.machine === "string" ? a.machine.replace(/[\u0000-\u001f\u007f]/g, "").slice(0, 80) : "";
    agent = { port, secret, machine };
  }
  return { ok: true, server, token, agent };
}
