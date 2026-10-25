// "Use a Guardian alias for this site" (Email Trail). On a sign-up form's email field a small button offers a Guardian
// alias: an address made for this one site, so Guardian can later show who else the site gave it to. Nothing happens
// until the person clicks the button. Then the background worker asks Guardian for an alias for the tab's own site
// (never a site named by the page) and the alias is put into that ONE field only. The form is never submitted: the
// person still presses the site's own button. Sign-in forms are left alone. Nothing on the page is read or sent except
// the address of the page's own privacy-policy link (so Guardian can save a copy of the policy as it was that day).
(() => {
  if (window.top !== window) return;                              // top frame only
  const SIGNUP = /sign ?up|register|create (an |your |my )?account|join( now| us| free)?\b|get started|subscribe|newsletter|create (a )?profile|enroll/i;
  const SIGNIN = /\b(log ?in|sign ?in)\b/i;
  const offered = new WeakSet();
  let on = false;

  function isEmailField(el) {
    if (!(el instanceof HTMLInputElement) || el.disabled || el.readOnly || el.type === "hidden") return false;
    const t = (el.type || "text").toLowerCase();
    if (t === "email") return true;
    if (t !== "text") return false;
    const hint = `${el.name} ${el.id} ${el.autocomplete} ${el.placeholder} ${el.getAttribute("aria-label") || ""}`.toLowerCase();
    return /e-?mail/.test(hint);
  }

  function words(scope) {
    return [...scope.querySelectorAll('button, input[type="submit"], h1, h2, h3, legend, label, a')].slice(0, 80)
      .map((e) => (e.innerText || e.value || "").slice(0, 80)).join(" ");
  }

  function looksLikeSignup(field) {
    const scope = field.form || field.closest("form, section, main, [role=dialog]") || document.body;
    const pw = scope.querySelectorAll('input[type="password"]').length;
    const text = words(scope);
    const action = (field.form && field.form.getAttribute("action")) || "";
    const signup = SIGNUP.test(text) || SIGNUP.test(action) || SIGNUP.test(location.pathname);
    if (!signup && SIGNIN.test(text) && pw <= 1) return false;     // a sign-in form: the person uses their usual address
    return signup || pw >= 2;
  }

  function privacyUrl() {
    for (const a of document.querySelectorAll("a[href]")) {
      if (/privacy/i.test(a.innerText || "") && /^https?:/i.test(a.href)) return a.href;
    }
    return "";
  }

  function fill(field, value) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    setter.call(field, value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
    field.focus();
  }

  const MESSAGES = {
    "not-linked": "Link this browser to Guardian first (extension settings).",
    "not-set-up": "Email Trail isn't set up on your Guardian yet.",
    "confirm-on-phone": "Guardian wants you to confirm it's you: make the alias in the Guardian app instead.",
    off: "Alias offers are turned off in the extension settings.",
  };

  function offer(field) {
    if (offered.has(field)) return;
    offered.add(field);
    const btn = document.createElement("button");
    btn.type = "button";                                           // never a submit button
    btn.textContent = "Use a Guardian alias for this site";
    btn.setAttribute("data-guardian-trail", "1");
    btn.style.cssText = "display:block;margin:4px 0;padding:4px 10px;font:13px/1.4 system-ui,sans-serif;border-radius:6px;" +
      "border:1px solid #2f7d4f;background:#fff;color:#1f5e3a;cursor:pointer;";
    btn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      btn.disabled = true;
      btn.textContent = "Making an alias…";
      chrome.runtime.sendMessage({ type: "trail-alias", privacy_url: privacyUrl() }, (r) => {
        if (chrome.runtime.lastError) r = null;
        if (r && r.ok && typeof r.alias === "string" && r.alias.includes("@")) {
          fill(field, r.alias);
          btn.textContent = "Guardian alias filled in. Finish the form and press the site's own button.";
        } else {
          btn.disabled = false;
          btn.textContent = MESSAGES[r && r.error] || "Couldn't reach Guardian. Try again in a minute.";
        }
      });
    });
    field.insertAdjacentElement("afterend", btn);
  }

  function scan() {
    if (!on) return;
    for (const el of document.querySelectorAll("input")) {
      if (isEmailField(el) && looksLikeSignup(el)) offer(el);
    }
  }

  let timer = 0;
  chrome.runtime.sendMessage({ type: "trail-offer" }, (r) => {
    if (chrome.runtime.lastError || !r || !r.on) return;
    on = true;
    scan();
    new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(scan, 400); })
      .observe(document.body || document.documentElement, { childList: true, subtree: true });
  });
})();
