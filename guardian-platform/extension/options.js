// Manifest V3 forbids inline scripts, so the options logic lives here.
import { call } from "./api.js";
const $ = (id) => document.getElementById(id);
const s = await chrome.storage.local.get({ server: "", token: "", agentEnabled: false, agentPort: 8377, agentSecret: "", checkPurchases: true, linkedAt: 0, gpc: true, trailOffer: true });
// "Link this browser" in the admin panel (link.js + background.js) records when it linked; a hand-made link clears it.
function showLinkedFromAdmin(at) {
  const el = $("linkedFromAdmin");
  const when = Number(at) > 0 ? new Date(Number(at)) : null;
  el.hidden = !when;
  el.textContent = when ? "Linked from the admin panel on " + when.toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" }) + "." : "";
}
showLinkedFromAdmin(s.linkedAt);
$("server").value = s.server; $("token").value = s.token;
$("agentEnabled").checked = s.agentEnabled; $("agentPort").value = s.agentPort; $("agentSecret").value = s.agentSecret;
$("checkPurchases").checked = s.checkPurchases !== false;
$("checkPurchases").onchange = () => chrome.storage.local.set({ checkPurchases: $("checkPurchases").checked });
// Privacy: Global Privacy Control (background.js turns the header rule and the page signal on/off) and alias offers
$("gpc").checked = s.gpc !== false;
$("gpc").onchange = () => chrome.storage.local.set({ gpc: $("gpc").checked });
$("trailOffer").checked = s.trailOffer !== false;
$("trailOffer").onchange = () => chrome.storage.local.set({ trailOffer: $("trailOffer").checked });
$("agentEnabled").onchange = () => chrome.storage.local.set({ agentEnabled: $("agentEnabled").checked });
$("agentPort").onchange = () => chrome.storage.local.set({ agentPort: Number($("agentPort").value) || 8377 });
$("agentSecret").onchange = () => chrome.storage.local.set({ agentSecret: $("agentSecret").value.trim() });

// [TESTING-PHASE] While the deck and the home PC run over Tailscale, the extension may link to a node over
// plain http:// on a LAN or tailnet address (the tailnet encrypts the wire). Set to false for packaging:
// then only https:// (or localhost) is accepted. tools/testing_phase.py --check verifies it.
const TESTING_PHASE = false;
const privateHost = (h) => h === "localhost" || h === "127.0.0.1"
  || (TESTING_PHASE && (h.endsWith(".local") || /^10\.|^192\.168\.|^172\.(1[6-9]|2\d|3[01])\.|^100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\./.test(h)));
$("save").onclick = async () => {
  const server = $("server").value.trim().replace(/\/$/, ""), token = $("token").value.trim();
  const r = $("result");
  let u;
  try { u = new URL(server); } catch { r.textContent = "Enter the full address, like https://guard.example.com"; r.className = "status stop"; return; }
  if (u.protocol !== "https:" && !privateHost(u.hostname)) {
    r.textContent = "Use https:// for a server outside your home network; the link code would travel in the clear"; r.className = "status stop"; return;
  }
  await chrome.storage.local.set({ server, token });
  await chrome.storage.local.remove(["linkedAt", "linkedFrom"]);
  showLinkedFromAdmin(0);
  r.textContent = "Testing…"; r.className = "status";
  try { await call("/api/ext/policy"); r.textContent = "Linked"; r.className = "status safe"; }
  catch (e) { r.textContent = e.message === "not-linked" ? "That code was not accepted" : "Could not reach the server"; r.className = "status stop"; }
};
