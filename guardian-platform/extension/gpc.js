// Global Privacy Control, page side: navigator.globalPrivacyControl === true tells every site "do not sell or share
// my personal information" (the request header Sec-GPC: 1 is set by gpc_rules.json). The background worker registers
// this file in the page's own (MAIN) world at document_start while the "Send Global Privacy Control" switch is on
// (default), and removes it when the switch is turned off. It reads and sends nothing.
(() => {
  try {
    if (navigator.globalPrivacyControl === true) return;
    Object.defineProperty(Navigator.prototype, "globalPrivacyControl", { get: () => true, configurable: true, enumerable: true });
  } catch (_) { /* a page that froze Navigator keeps its own value */ }
})();
