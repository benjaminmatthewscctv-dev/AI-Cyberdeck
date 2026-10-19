// "Link this browser" from the Guardian admin panel (and the web app). Loaded ONLY on the Guardian origins listed in
// manifest.json, at document_start. It marks the page so the admin panel knows the extension is here, and carries one
// message each way between the page and the background worker:
//
//   page -> link.js     window.postMessage({source: "guardian-admin", type: "link", payload}, location.origin)
//   link.js -> worker   chrome.runtime.sendMessage({type: "guardian-link", payload})
//   link.js -> page     window.postMessage({source: "guardian-extension", type: "linked", ok, detail}, location.origin)
//
// Only messages from this very window, from this page's own origin, are read. The payload (server address, link code,
// desktop helper secret) is passed straight through: never logged, never kept here.
(() => {
  "use strict";
  if (window.top !== window || window.__guardianLink) return;
  window.__guardianLink = true;

  // Defence in depth: the manifest already limits where this runs.
  const ORIGINS = ["http://127.0.0.1:8080", "http://localhost:8080", "http://192.168.1.32:8080",
                   "https://laptop-r4uvue36.tail06adb8.ts.net"];
  if (!ORIGINS.includes(location.origin)) return;

  const version = chrome.runtime.getManifest().version;
  const mark = () => { if (document.documentElement) document.documentElement.dataset.guardianExtension = version; };
  mark();
  if (!document.documentElement) document.addEventListener("readystatechange", mark, { once: true });

  let busy = false;
  const answer = (ok, detail) => {
    window.postMessage({ source: "guardian-extension", type: "linked", ok: !!ok, detail: String(detail || "") }, location.origin);
  };

  window.addEventListener("message", (event) => {
    if (event.source !== window || event.origin !== location.origin) return;
    const data = event.data;
    if (!data || typeof data !== "object" || data.source !== "guardian-admin" || data.type !== "link") return;
    if (busy) return answer(false, "Already linking. Wait a moment and try again.");
    busy = true;
    let sent;
    try {
      sent = chrome.runtime.sendMessage({ type: "guardian-link", payload: data.payload });
    } catch (_) {
      busy = false;
      return answer(false, "The extension was just updated. Reload this page and try again.");
    }
    Promise.resolve(sent).then(
      (r) => answer(r && r.ok, (r && r.detail) || "The extension did not answer."),
      () => answer(false, "The extension did not answer. Reload this page and try again."),
    ).finally(() => { busy = false; });
  });
})();
