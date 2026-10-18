// The cart hash, computed exactly the way the server computes it. Mirrors guardian_features/purchases.py cart_hash():
//
//   sha256 hex of the canonical cart JSON. The exact bytes (UTF-8, no spaces, keys sorted, non-ASCII kept as is):
//
//       {"currency":"USD","items":[{"name":"Bread","price":"2.50","qty":1},{"name":"Milk","price":"3.49","qty":2}],"merchant":"kroger.com","total":"9.48"}
//
//   for merchant {"name": "Kroger", "domain": "www.Kroger.com"}, items [{"name": "Milk", "qty": 2, "price": 3.49},
//   {"name": "Bread", "qty": 1, "price": 2.5}], total 9.48, currency "usd".
//     * merchant  = the domain if one is given, else the name; white space runs -> one space and trimmed (`budget.ws`:
//                   the characters [ \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]),
//                   lower-cased (JS toLowerCase), one leading "www." removed.
//     * currency  = ws(currency or "USD").toUpperCase().
//     * total, price = amount_str(): floor(x * 100 + 0.5 + 1e-9) / 100 with exactly 2 decimals, as a JSON string
//                   ("$1,234.50" strings: drop '$', ',' and white space first). A missing price is 0.
//     * qty       = a JSON integer: floor(qty + 0.5); missing or not a number -> 1.
//     * name      = ws(name); missing -> "".
//     * items     = sorted by name, then price string, then qty (plain code-unit string order; no locale compare).
//     * keys in each object in sorted order: {"currency","items","merchant","total"} and {"name","price","qty"};
//       separators "," and ":" with no spaces; JSON escaping as JSON.stringify / json.dumps(ensure_ascii=False).
//   No items -> "items":[]. The hex digest is lower-case.
//
// An approval is bound to this hash: if the cart changes after Guardian said yes, the hash changes and the old
// approval no longer matches. A classic script (no import/export) so it loads as a content script ahead of
// checkout.js, and as a CommonJS module under node for the unit tests (extension/test/carthash.test.js and
// guardian/tests/test_ext_carthash.py, which compares against the real Python function).
(function (root) {
  "use strict";

  // budget.ws: exactly these characters are white space; a run becomes one space, then the ends are trimmed.
  const WS_RE = /[ \t\n\r\f\v\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]+/g;
  function ws(v) { return (v == null ? "" : String(v)).replace(WS_RE, " ").replace(/^ +| +$/g, ""); }

  // purchases._num: '$', ',' and white space dropped from strings; not a finite number -> null.
  function num(v) {
    if (v == null || typeof v === "boolean") return null;
    let x;
    if (typeof v === "string") {
      const t = v.replace(/[$,\s]/g, "");
      if (!t || !/^[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?$/i.test(t)) return null;
      x = Number(t);
    } else x = Number(v);
    return Number.isFinite(x) ? x : null;
  }
  // purchases.amount_str: (Math.floor(x * 100 + 0.5 + 1e-9) / 100).toFixed(2)
  function money2(v) {
    const x = num(v);
    if (x === null) throw new Error("An amount is not a number");
    return (Math.floor(x * 100 + 0.5 + 1e-9) / 100).toFixed(2);
  }
  function qtyInt(v) { const x = num(v); return x === null ? 1 : Math.floor(x + 0.5); }

  function merchantKey(m) {
    let raw = m && typeof m === "object" ? (ws(m.domain) || ws(m.name)) : ws(m);
    raw = raw.toLowerCase();
    return raw.startsWith("www.") ? raw.slice(4) : raw;
  }
  // Python compares str by code point; JS "<" compares UTF-16 units (they differ only around astral characters).
  function cmpCodePoints(a, b) {
    const A = Array.from(a), B = Array.from(b);
    for (let i = 0; i < Math.min(A.length, B.length); i++) {
      const d = A[i].codePointAt(0) - B[i].codePointAt(0);
      if (d) return d < 0 ? -1 : 1;
    }
    return A.length === B.length ? 0 : (A.length < B.length ? -1 : 1);
  }

  // The object that is hashed. `merchant` may be a string or {name, domain}.
  function canonicalCart(cart) {
    const c = cart || {};
    const items = (Array.isArray(c.items) ? c.items : []).map((it) => {
      const o = it && typeof it === "object" ? it : { name: it };
      return { name: ws(o.name), price: money2(o.price != null ? o.price : 0), qty: qtyInt(o.qty) };
    }).sort((a, b) => cmpCodePoints(a.name, b.name) || cmpCodePoints(a.price, b.price) || (a.qty - b.qty));
    return { currency: ws(c.currency || "USD").toUpperCase() || "USD", items, merchant: merchantKey(c.merchant), total: money2(c.total) };
  }
  // Keys are already in sorted order above; JSON.stringify escapes exactly like json.dumps(ensure_ascii=False).
  function canonicalJson(cart) {
    const o = canonicalCart(cart);
    return JSON.stringify({ currency: o.currency, items: o.items.map((i) => ({ name: i.name, price: i.price, qty: i.qty })),
      merchant: o.merchant, total: o.total });
  }

  // ---- SHA-256 over the UTF-8 bytes (pure JS: crypto.subtle is missing on plain-http pages and is async).
  const K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  function utf8(s) {
    if (typeof TextEncoder !== "undefined") return new TextEncoder().encode(s);
    const out = [];
    for (const ch of s) {
      let c = ch.codePointAt(0);
      if (c < 0x80) out.push(c);
      else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 63));
      else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
      else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 63), 0x80 | ((c >> 6) & 63), 0x80 | (c & 63));
    }
    return Uint8Array.from(out);
  }
  function sha256Hex(str) {
    const msg = utf8(String(str));
    const bitLen = msg.length * 8;
    const padded = new Uint8Array(((msg.length + 9 + 63) >> 6) << 6);
    padded.set(msg);
    padded[msg.length] = 0x80;
    const dv = new DataView(padded.buffer);
    dv.setUint32(padded.length - 8, Math.floor(bitLen / 0x100000000));
    dv.setUint32(padded.length - 4, bitLen >>> 0);
    const H = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const W = new Uint32Array(64);
    const rotr = (x, n) => (x >>> n) | (x << (32 - n));
    for (let off = 0; off < padded.length; off += 64) {
      for (let i = 0; i < 16; i++) W[i] = dv.getUint32(off + i * 4);
      for (let i = 16; i < 64; i++) {
        const s0 = rotr(W[i - 15], 7) ^ rotr(W[i - 15], 18) ^ (W[i - 15] >>> 3);
        const s1 = rotr(W[i - 2], 17) ^ rotr(W[i - 2], 19) ^ (W[i - 2] >>> 10);
        W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
      }
      let [a, b, c, d, e, f, g, h] = H;
      for (let i = 0; i < 64; i++) {
        const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
        const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (S0 + maj) >>> 0;
        h = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      H[0] = (H[0] + a) >>> 0; H[1] = (H[1] + b) >>> 0; H[2] = (H[2] + c) >>> 0; H[3] = (H[3] + d) >>> 0;
      H[4] = (H[4] + e) >>> 0; H[5] = (H[5] + f) >>> 0; H[6] = (H[6] + g) >>> 0; H[7] = (H[7] + h) >>> 0;
    }
    return Array.from(H, (x) => x.toString(16).padStart(8, "0")).join("");
  }

  function cartHash(cart) { return sha256Hex(canonicalJson(cart)); }

  // Same good-enough public-suffix handling as api.js registeredDomain(): the merchant key the server sees.
  function registeredDomain(host) {
    const parts = String(host || "").toLowerCase().replace(/\.$/, "").split(".");
    const two = new Set(["co.uk", "com.au", "co.jp", "com.br", "co.nz", "org.uk", "gov.uk", "com.mx", "co.in"]);
    const tail = parts.slice(-2).join(".");
    return parts.slice(two.has(tail) ? -3 : -2).join(".");
  }

  const api = { canonicalCart, canonicalJson, cartHash, sha256Hex, money2, ws, merchantKey, registeredDomain };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.GuardianCart = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
