// Looks at the page the way a careful person would, and reports what it sees.
// It never blocks on its own; the server decides. Runs once per page, cheaply.
// Only pages with a hard signal (or a brand/sign-in mismatch) are reported at all: an ordinary page
// never leaves a trace, which is the same rule the resolver follows for allowed lookups.
(() => {
  const host = location.hostname.toLowerCase();
  const reg = (h) => h.split(".").slice(-2).join(".");
  const signals = []; const labels = [];

  // 1. Password field whose form posts somewhere other than this site.
  for (const f of document.forms) {
    const pw = f.querySelector('input[type="password"]');
    if (!pw) continue;
    let action = f.getAttribute("action") || "";
    try { action = new URL(action, location.href).hostname; } catch { action = host; }
    if (action && reg(action) !== reg(host)) {
      signals.push("password_form_offdomain"); labels.push("Sign-in form sends your password to a different site"); break;
    }
  }

  // 2. Brand in the page, brand not in the domain (classic phishing kit). Whole words only:
  //    "purchase" is not Chase and "groups" is not UPS.
  const brands = ["paypal", "microsoft", "apple", "amazon", "netflix", "chase", "wells fargo", "bank of america",
                  "capital one", "usps", "fedex", "ups", "irs", "social security", "medicare", "geek squad", "norton", "mcafee"];
  const text = (document.body?.innerText || "").slice(0, 20000).toLowerCase();
  const head = text.slice(0, 3000);
  const title = (document.title || "").toLowerCase();
  const pwPresent = !!document.querySelector('input[type="password"]');
  const word = (b, s) => new RegExp(`(^|[^a-z0-9])${b.replace(/\s+/g, "\\s+")}([^a-z0-9]|$)`, "i").test(s);
  if (pwPresent) {
    for (const b of brands) {
      const key = b.replace(/\s+/g, "");
      if ((word(b, title) || word(b, text.slice(0, 2000))) && !host.replace(/[-.]/g, "").includes(key)) {
        signals.push("brand_mismatch_login"); labels.push(`Asks for a ${b} password but is not ${b}`); break;
      }
    }
  }

  // 3. Fake virus / browser-lock pages: scare words + a phone number + an instruction to call it,
  //    or a forced fullscreen with a call-us message. A bank's "card blocked? call us" page has no
  //    virus talk and no fullscreen, so it does not qualify.
  const phone = /(\+?1[\s-.]?)?\(?\d{3}\)?[\s-.]?\d{3}[\s-.]?\d{4}/;
  const scare = /(virus|infected|hacked|trojan|spyware|windows defender|microsoft security|your (computer|pc|device) (is|has been))/;
  const callUs = /(call (now|us|immediately|this number|support|microsoft|apple|toll)|do not (close|restart|shut down))/;
  if ((scare.test(head) && phone.test(head) && callUs.test(head))
      || (document.fullscreenElement && callUs.test(head) && phone.test(head))) {
    signals.push("fake_browser_lock"); labels.push("Fake virus warning with a phone number");
  }

  // 4. Remote-control download links visible on the page.
  const rc = /(anydesk|teamviewer|ultraviewer|logmein|rustdesk|screenconnect|quicksupport|splashtop)/i;
  for (const a of document.querySelectorAll("a[href]")) {
    if (rc.test(a.href)) { signals.push("remote_control_link"); labels.push("Links to remote-control software"); break; }
  }

  // 5. Soft signals: urgency + gift cards. Only ride along with a hard signal; never reported alone.
  if (signals.length) {
    if (/(within 24 hours|act now|final notice|account (will be )?suspended)/.test(text)) signals.push("urgency_text");
    if (/(gift card|itunes card|google play card|steam card)/.test(text)) signals.push("gift_card_text");
    chrome.runtime.sendMessage({ type: "dom-signals", signals, labels, title: document.title.slice(0, 200) });
  }
})();

// ---------------------------------------------------------------- field types for the local agent
// Only the *type* of field is reported (password / account / card / ssn / otp), never a value.
(() => {
  const classify = (el) => {
    if (!el || el.tagName !== "INPUT") return null;
    if (el.type === "password") return "password";
    const hint = `${el.name} ${el.id} ${el.autocomplete} ${el.placeholder} ${el.getAttribute("aria-label") || ""}`.toLowerCase();
    if (/cc-number|card ?number|cardnumber/.test(hint)) return "card";
    if (/one-time|otp|verification code|passcode|security code/.test(hint)) return "otp";
    if (/\bssn\b|social security/.test(hint)) return "ssn";
    if (/routing|\baba\b/.test(hint)) return "routing";
    if (/account ?(number|no|id)|acct/.test(hint)) return "account";
    return null;
  };
  let last = "";
  document.addEventListener("focusin", (e) => {
    const f = classify(e.target);
    if (f && f !== last) { last = f; try { chrome.runtime.sendMessage({ type: "field-focus", field: f }); } catch (_) {} }
  }, true);
  const t = (document.title || "").slice(0, 160);
  if (/(virus|infected|locked|call (now|immediately|microsoft|apple)|error code|security alert)/i.test(t)) {
    try { chrome.runtime.sendMessage({ type: "alert-page", title: t }); } catch (_) {}
  }
})();
