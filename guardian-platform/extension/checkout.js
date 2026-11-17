// Checkout guard: "Check purchases before I pay".
// On a page that looks like a checkout (the address says checkout / cart / payment / order review, or the page has a
// card-number field or a "Place order" button) it reads the merchant, the total and the items the page shows, asks
// Security Center (POST /api/f/purchases/request, through the background worker and its device token) and shows the
// answer in a small box on the page. Guardian stopping a purchase (level L4) also covers the "Place order" button.
// On every other page it does nothing at all: no reading, no messages, no storage. Loaded after carthash.js.
(() => {
  "use strict";
  if (window.top !== window || window.__guardianCheckout) return;
  window.__guardianCheckout = true;
  const G = globalThis.GuardianCart;
  if (!G) return;

  // ------------------------------------------------------------------ is this a checkout?
  const PATH_RE = /(checkout|\/cart\b|\/basket\b|payment|order[\/_-]?review|review[\/_-]?order|place[\/_-]?order)/i;
  const PLACE_RE = /^\s*(place (your |my )?order|complete (my |your )?(order|purchase)|submit (my |your )?order|confirm (and pay|order|purchase|payment)|pay now|buy now|pay \$?[\d.,]+|pay with card|complete payment|order now)\b/i;
  const CARD_SEL = 'input[autocomplete="cc-number"], input[name*="cardnumber" i], input[id*="cardnumber" i], input[name*="card_number" i], input[name*="card-number" i]';

  function placeOrderButtons() {
    const out = [];
    for (const b of document.querySelectorAll('button, input[type="submit"], input[type="button"], [role="button"], a[class*="button" i]')) {
      if (out.length >= 4) break;
      const t = (b.tagName === "INPUT" ? b.value : b.textContent) || b.getAttribute("aria-label") || "";
      if (t.length < 60 && PLACE_RE.test(t) && b.getClientRects().length) out.push(b);
    }
    return out;
  }
  function looksLikeCheckout() {
    if (PATH_RE.test(location.pathname)) return true;
    if (document.querySelector(CARD_SEL)) return true;
    return placeOrderButtons().length > 0;
  }

  // ------------------------------------------------------------------ reading the cart
  // A currency figure: "$1,234.56", "US$ 12", "£9.99", "€12.50", or "12,50 €".
  const AMT_RE = /(US\$|C\$|A\$|\$|£|€)\s?(\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)|(\d{1,3}(?:\.\d{3})*,\d{2})\s?€/g;
  const SYM = { "$": "USD", "US$": "USD", "C$": "CAD", "A$": "AUD", "£": "GBP", "€": "EUR" };
  function amountsIn(text) {
    const out = [];
    for (const m of String(text || "").slice(0, 2000).matchAll(AMT_RE)) {
      if (m[2]) out.push({ value: Number(m[2].replace(/,/g, "")), currency: SYM[m[1]] || "USD" });
      else if (m[3]) out.push({ value: Number(m[3].replace(/\./g, "").replace(",", ".")), currency: "EUR" });
    }
    return out.filter((a) => isFinite(a.value) && a.value > 0 && a.value < 1e7);
  }
  const visible = (el) => !!(el && el.getClientRects && el.getClientRects().length);

  // The total: the largest currency figure near the word "total" (not savings or discounts).
  const TOTAL_RE = /\btotal\b|amount due|balance due|you pay/i;
  const NOT_TOTAL_RE = /sav(e|ings)|discount|reward|points|you saved|items? total|per (month|item)|\/mo\b/i;
  function domTotal() {
    const walker = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_TEXT);
    let best = null, seen = 0;
    for (let n = walker.nextNode(); n && seen < 400; n = walker.nextNode()) {
      const t = n.nodeValue;
      if (!t || t.length > 80 || !TOTAL_RE.test(t) || NOT_TOTAL_RE.test(t)) continue;
      const label = n.parentElement;
      if (!visible(label) || label.closest("script,style,noscript,template")) continue;
      seen++;
      let box = label;
      for (let i = 0; i < 4 && box.parentElement && amountsIn(box.innerText || box.textContent).length === 0; i++) {
        if ((box.parentElement.textContent || "").length > 400) break;
        box = box.parentElement;
      }
      for (const a of amountsIn(box.innerText || box.textContent)) if (!best || a.value > best.value) best = a;
    }
    return best;
  }

  // JSON-LD on the page: only an Order says what is actually being bought (a Product block is usually an advert).
  function ldNodes() {
    const out = [];
    const walk = (x, depth) => {
      if (!x || typeof x !== "object" || depth > 6 || out.length > 200) return;
      if (Array.isArray(x)) { for (const y of x) walk(y, depth + 1); return; }
      out.push(x);
      if (x["@graph"]) walk(x["@graph"], depth + 1);
    };
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      try { walk(JSON.parse(s.textContent || ""), 0); } catch (_) {}
    }
    return out;
  }
  const typeIs = (x, t) => [].concat(x && x["@type"] || []).some((y) => String(y).toLowerCase() === t);
  function ldOrder() {
    const order = ldNodes().find((x) => typeIs(x, "order"));
    if (!order) return null;
    const due = order.totalPaymentDue || {};
    const total = Number(due.price ?? due.value ?? order.price ?? NaN);
    const currency = String(due.priceCurrency || order.priceCurrency || "").toUpperCase() || null;
    const items = [];
    for (const it of [].concat(order.orderedItem || [], order.acceptedOffer || []).slice(0, 50)) {
      if (!it || typeof it !== "object") continue;
      const thing = it.orderedItem || it.itemOffered || it;
      const name = typeof thing === "string" ? thing : thing.name;
      const qty = Number(it.orderQuantity ?? it.eligibleQuantity?.value ?? 1) || 1;
      const offer = it.price != null ? it : (thing.offers && !Array.isArray(thing.offers) ? thing.offers : (Array.isArray(thing.offers) ? thing.offers[0] : {})) || {};
      const price = Number(offer.price ?? NaN);
      if (name && isFinite(price)) items.push({ name: String(name).slice(0, 120), qty, price });
    }
    return { total: isFinite(total) && total > 0 ? total : null, currency, items };
  }

  // Common cart markup: rows whose class says cart item / line item / basket item, with a price in them.
  const ROW_SEL = '[class*="cart-item" i], [class*="cart_item" i], [class*="cartitem" i], [class*="cart__item" i], [class*="line-item" i], '
    + '[class*="lineitem" i], [class*="line_item" i], [class*="basket-item" i], [class*="order-item" i], [data-cart-item], [data-line-item], [data-testid*="cart-item" i]';
  function domItems() {
    const rows = [...document.querySelectorAll(ROW_SEL)].slice(0, 200).filter((r) => visible(r) && (r.textContent || "").length < 800);
    const leaves = rows.filter((r) => !rows.some((o) => o !== r && r.contains(o)));
    const items = [];
    for (const r of leaves.slice(0, 50)) {
      const amts = amountsIn(r.innerText || r.textContent);
      if (!amts.length) continue;
      const nameEl = r.querySelector('[class*="name" i], [class*="title" i], h2, h3, h4, a[href]');
      const name = ((nameEl && (nameEl.innerText || nameEl.textContent)) || "").replace(/\s+/g, " ").trim().slice(0, 120);
      if (!name || amountsIn(name).length) continue;
      const qEl = r.querySelector('input[name*="qty" i], input[name*="quantity" i], select[name*="qty" i], select[name*="quantity" i], input[type="number"]');
      let qty = qEl ? Number(qEl.value) : NaN;
      if (!(qty > 0)) { const m = /(?:qty|quantity)\s*[:x]?\s*(\d{1,3})/i.exec(r.innerText || ""); qty = m ? Number(m[1]) : 1; }
      const line = Math.max(...amts.map((a) => a.value));
      const unit = qty > 1 ? (amts.find((a) => Math.abs(a.value * qty - line) < 0.011) || { value: line / qty }).value : line;
      items.push({ name, qty, price: Math.round(unit * 100) / 100 });
    }
    return items;
  }

  function merchantName(domain) {
    const m = document.querySelector('meta[property="og:site_name"], meta[name="application-name"]');
    const v = m && (m.getAttribute("content") || "").trim();
    return (v && v.length <= 80 ? v : domain);
  }

  function readCart() {
    const domain = G.registeredDomain(location.hostname);
    if (!domain) return null;
    const ld = ldOrder();
    const dt = domTotal();
    const total = (ld && ld.total) || (dt && dt.value);
    if (!total) return null;
    const currency = (ld && ld.currency) || (dt && dt.currency) || "USD";
    // Tidy everything before hashing, so what is sent is exactly what was hashed: 2-decimal amounts, whole
    // quantities, single-spaced names.
    const items = (ld && ld.items.length ? ld.items : domItems()).map((i) => ({
      name: String(i.name).replace(/\s+/g, " ").trim().slice(0, 120), qty: Math.max(1, Math.round(Number(i.qty) || 1)), price: Number(G.money2(i.price)) }))
      .filter((i) => i.name);
    return { merchant: { name: merchantName(domain), domain }, total: Number(G.money2(total)), currency, items };
  }

  // ------------------------------------------------------------------ talking to the background worker
  const send = (msg) => new Promise((resolve) => {
    try { chrome.runtime.sendMessage(msg, (r) => { void chrome.runtime.lastError; resolve(r || { ok: false }); }); }
    catch (_) { resolve({ ok: false }); }
  });

  // ------------------------------------------------------------------ the box on the page (a closed shadow root)
  const host = document.createElement("guardian-checkout");
  host.style.cssText = "all:initial; position:fixed; top:0; left:0; width:0; height:0; z-index:2147483647;";
  const shadow = host.attachShadow({ mode: "closed" });
  shadow.innerHTML = `<style>
    :host { all: initial; }
    .box { position: fixed; top: 16px; right: 16px; width: min(380px, calc(100vw - 32px)); box-sizing: border-box;
      font: 17px/1.45 system-ui, -apple-system, "Segoe UI", sans-serif; color: #15202b; background: #fff;
      border: 1px solid #dde3e9; border-left: 10px solid #5d6b78; border-radius: 12px; padding: 14px 16px;
      box-shadow: 0 8px 28px rgba(0,0,0,.18); }
    .box[data-s=ok] { border-left-color: #1f8f63; } .box[data-s=wait] { border-left-color: #b7791f; } .box[data-s=stop] { border-left-color: #c53030; }
    b.h { display: block; font-size: 19px; margin: 0 0 4px; } .who { font-size: 13px; color: #5d6b78; margin: 0 0 4px; }
    p { margin: 4px 0 0; } .why { font-size: 15px; color: #33414e; }
    .row { display: flex; gap: 8px; margin-top: 10px; flex-wrap: wrap; }
    button { font: 600 16px system-ui, sans-serif; border: 0; border-radius: 10px; padding: 10px 14px; cursor: pointer; background: #1f8f63; color: #fff; }
    button.ghost { background: #eef2f5; color: #15202b; } button.bad { background: #c53030; }
    button:focus-visible { outline: 3px solid #15202b; outline-offset: 2px; }
    .cover { position: fixed; box-sizing: border-box; background: rgba(197,48,48,.96); color: #fff; border-radius: 10px; padding: 8px 10px;
      font: 600 15px/1.3 system-ui, sans-serif; display: flex; gap: 8px; align-items: center; justify-content: space-between; min-height: 44px; }
    .cover button { background: #fff; color: #c53030; padding: 6px 10px; font-size: 14px; flex: none; }
    @media (prefers-color-scheme: dark) {
      .box { background: #17222d; color: #e8eef3; border-color: #263544; } .why { color: #c9d4de; } .who { color: #93a3b1; }
      button.ghost { background: #1f2d3a; color: #e8eef3; } }
  </style><div class="box" role="status" aria-live="polite" hidden></div><div class="covers"></div>`;
  const box = shadow.querySelector(".box"), covers = shadow.querySelector(".covers");
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  let hidden = false;
  function attach() { if (!host.isConnected) (document.body || document.documentElement).appendChild(host); }
  function show(kind, title, lines, buttons) {
    if (hidden && kind !== "stop") return;
    attach();
    box.dataset.s = kind;
    box.replaceChildren(mk("p", "who", "Security Center"), mk("b", "h", title),
      ...(lines || []).filter(Boolean).map((l) => mk("p", "why", l)));
    const row = mk("div", "row");
    for (const [label, fn, cls] of (buttons || [])) { const b = mk("button", cls || "", label); b.addEventListener("click", fn); row.append(b); }
    const hide = mk("button", "ghost", "Hide"); hide.addEventListener("click", () => { hidden = true; box.hidden = true; }); row.append(hide);
    box.append(row);
    box.hidden = false;
  }

  // ------------------------------------------------------------------ L4: cover the "Place order" button
  let blocked = null;                         // {reason} while Guardian has stopped this purchase
  function placeCovers() {
    if (!blocked) { covers.replaceChildren(); return; }
    attach();
    const btns = placeOrderButtons();
    while (covers.children.length > btns.length) covers.lastChild.remove();
    btns.forEach((b, i) => {
      let c = covers.children[i];
      if (!c) {
        c = mk("div", "cover"); c.setAttribute("role", "alert");
        c.append(mk("span", "", ""));
        const ask = mk("button", "", "Ask my family"); ask.addEventListener("click", askFamily); c.append(ask);
        covers.append(c);
      }
      c.firstChild.textContent = heldForFamily ? "On hold: waiting for your family to say yes" : "Guardian stopped this: " + blocked.reason;
      c.lastChild.hidden = heldForFamily;
      const r = b.getBoundingClientRect();
      const vw = document.documentElement.clientWidth || innerWidth;
      const w = Math.min(Math.max(r.width + 8, 260), vw - 8);
      Object.assign(c.style, { left: Math.max(4, Math.min(r.left - 4, vw - w - 4)) + "px", top: Math.max(0, r.top - 4) + "px",
        width: w + "px", minHeight: Math.max(r.height + 8, 44) + "px" });
    });
  }
  let coverTimer = 0;
  function setBlocked(reason) {
    blocked = reason ? { reason } : null;
    placeCovers();
    clearInterval(coverTimer);
    if (blocked) coverTimer = setInterval(placeCovers, 700);
  }
  addEventListener("scroll", () => { if (blocked) requestAnimationFrame(placeCovers); }, { passive: true, capture: true });
  addEventListener("resize", () => { if (blocked) requestAnimationFrame(placeCovers); });
  // The cover is the visible part; this is what actually holds the button (clicks, Enter in the form, keyboard).
  const isPlaceOrder = (t) => t && t.closest && placeOrderButtons().some((b) => b === t || b.contains(t));
  document.addEventListener("click", (e) => {
    if (blocked && isPlaceOrder(e.target)) { e.preventDefault(); e.stopImmediatePropagation(); placeCovers(); }
  }, true);
  document.addEventListener("submit", (e) => {
    if (blocked && placeOrderButtons().some((b) => e.target && e.target.contains && e.target.contains(b))) { e.preventDefault(); e.stopImmediatePropagation(); }
  }, true);

  // ------------------------------------------------------------------ the decision, in plain words
  const usd = (v, cur) => { const n = Number(v); if (!isFinite(n)) return ""; const s = n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }); return (cur && cur !== "USD" ? cur + " " : "$") + s; };
  function budgetLine(b) {
    if (!b || typeof b !== "object" || b.limit == null) return "";
    const left = Number(b.limit) - Number(b.after != null ? b.after : b.spent);
    const env = String(b.envelope || "This budget").replace(/_/g, " ");
    if (!isFinite(left)) return "";
    return left >= 0 ? `${env[0].toUpperCase() + env.slice(1)}: ${usd(left)} left this month after this.` : `${env[0].toUpperCase() + env.slice(1)}: this goes ${usd(-left)} over this month's budget.`;
  }
  let last = { hash: null, req: null, id: null, view: null, decision: null };
  let heldForFamily = false;                  // the member asked the family about a purchase Guardian had stopped
  function render(d) {
    const dec = String(d.decision || d.status || "").toLowerCase(), lvl = String(d.level || "").toLowerCase();
    const reason = (Array.isArray(d.reasons) && d.reasons.find(Boolean)) || "";
    const advice = d.advice || "";
    if (dec === "approved") {
      heldForFamily = false; setBlocked(null); last.view = "approved";
      show("ok", "Checked: OK to pay", [lvl === "notify" && reason ? reason : "", budgetLine(d.budget), advice && lvl !== "auto" ? advice : ""]);
    } else if (dec === "pending") {
      // After Guardian stopped it and the member asked the family, the button stays covered until the family says yes.
      setBlocked(heldForFamily ? "waiting for your family to say yes" : null);
      last.view = lvl === "family" ? "family" : "phone";
      if (lvl === "family") show("wait", "Waiting for your family", [reason, "Someone in your trusted circle has been asked to look at this. This box changes by itself when they answer. Please don't pay until then."]);
      else show("wait", "Waiting for your OK on your phone", [reason, "Open Security Center on your phone and tap Approve. This box changes by itself."]);
    } else if (dec === "expired") {
      setBlocked(null); last.view = "expired";
      show("wait", "Nobody answered in time", ["The request ran out of time, so it was not approved."], [["Check again", () => { last.hash = null; evaluate(); }]]);
    } else {
      last.view = "stopped";
      const why = reason || "This purchase doesn't fit your protections.";
      if (lvl === "block") {
        setBlocked(why);
        show("stop", "Guardian stopped this", [why, advice || "If you think this is fine, ask your family to take a look."], [["Ask my family", askFamily, "bad"]]);
      } else {
        setBlocked(null);
        show("stop", "Not approved", [why, advice || "Please don't pay for this one. Ask your family if you're unsure."]);
      }
    }
    if (last.view === "family" || last.view === "phone") startPolling(); else stopPolling();
  }

  // ------------------------------------------------------------------ asking, re-asking when the total changes, polling
  let requests = 0, busy = false;
  async function evaluate() {
    if (busy) return;
    const cart = readCart();
    if (!cart) return;
    const hash = G.cartHash(cart);
    if (hash === last.hash) return;
    if (requests >= 12) return;                                      // a page that keeps changing must not flood the server
    const again = last.view === "approved" || last.view === "family" || last.view === "phone";
    busy = true; requests++;
    last.hash = hash;
    const req = { actor: { kind: "human", id: "browser", name: "This browser" }, channel: "web", merchant: cart.merchant,
      amount: Math.round(cart.total * 100) / 100, currency: cart.currency, cart_hash: hash };
    if (cart.items.length) req.items = cart.items;
    last.req = req;
    show("wait", again ? "The total changed: checking again" : "Checking this purchase…", [usd(req.amount, req.currency) + " at " + cart.merchant.domain]);
    const r = await send({ type: "purchase-request", req });
    busy = false;
    if (r && r.ok && r.decision) { last.id = r.decision.request_id || null; last.decision = r.decision; render(r.decision); }
    else if (r && (r.error === "not-linked" || r.error === "off")) { box.hidden = true; }
    else show("none", "Guardian couldn't check this purchase", ["Security Center didn't answer. If anything about this feels wrong, stop and ask your family before you pay."], [["Try again", () => { last.hash = null; evaluate(); }]]);
  }

  let pollTimer = 0, pollStarted = 0;
  function startPolling() {
    if (pollTimer || !last.id) return;
    pollStarted = Date.now();
    pollTimer = setInterval(async () => {
      if (document.hidden) return;
      if (Date.now() - pollStarted > 30 * 60e3) {                     // after half an hour, stop asking; a tap restarts it
        stopPolling();
        show("wait", "Still waiting for an answer", ["Nobody has answered yet. You can check again in a little while."], [["Check again", () => { startPolling(); }]]);
        return;
      }
      const r = await send({ type: "purchase-status", request_id: last.id });
      if (r && r.ok && r.item) {
        const dec = String(r.item.decision || r.item.status || "").toLowerCase();
        if (dec && dec !== "pending") render({ ...last.decision, ...r.item, decision: dec });
      }
    }, 6000);
  }
  function stopPolling() { clearInterval(pollTimer); pollTimer = 0; }

  async function askFamily() {
    if (!last.req) return;
    heldForFamily = true;
    show("wait", "Asking your family…", []);
    const r = await send({ type: "purchase-ask-family", req: last.req, request_id: last.id, reason: blocked ? blocked.reason : "" });
    if (r && r.ok && r.decision) { last.id = r.decision.request_id || last.id; last.decision = r.decision; render(r.decision); return; }
    if (r && r.ok && r.asked_circle) {
      show("wait", "Your family has been asked", ["Someone in your trusted circle will look at this purchase. Please don't pay until they answer."]);
      return;
    }
    show("stop", "Couldn't reach your family", ["Security Center didn't answer. Call someone you trust before you pay."], [["Try again", askFamily, "bad"]]);
  }

  // ------------------------------------------------------------------ start (only on a checkout page, only when switched on)
  let started = false;
  async function start() {
    if (started || !looksLikeCheckout()) return;
    started = true;
    const st = await send({ type: "purchase-guard" });
    if (!st || !st.on) return;
    evaluate();
    let t = 0;
    new MutationObserver((muts) => {
      if (muts.every((m) => m.target === host || host.contains(m.target))) return;
      if (!t) t = setTimeout(() => { t = 0; evaluate(); }, 1200);    // at most one look every 1.2 s, even on busy pages
    }).observe(document.body || document.documentElement, { childList: true, subtree: true, characterData: true });
  }
  start();
  setTimeout(start, 3000);                                            // carts that draw themselves after the page loads
})();
