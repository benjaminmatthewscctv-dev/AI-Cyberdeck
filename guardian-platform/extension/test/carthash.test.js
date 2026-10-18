// node extension/test/carthash.test.js
// Checks the browser's cart hash (carthash.js) against the server's purchases.cart_hash(). If the two ever differ,
// every web approval would be refused as "the cart changed", so this must stay byte-for-byte.
// The expected values below were produced by the real Python function (regenerate them if purchases.py changes);
// guardian/tests/test_ext_carthash.py also compares a few carts against it live.
//
//   node carthash.test.js                 run the checks (exit 1 on a mismatch)
//   node carthash.test.js --hash '<json>' print the canonical JSON and hash of one cart {merchant, items, total, currency}
"use strict";
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const path = require("node:path");
const G = require(path.join(__dirname, "..", "carthash.js"));

if (process.argv[2] === "--hash") {
  const cart = JSON.parse(process.argv[3] || "{}");
  process.stdout.write(JSON.stringify({ canonical: G.canonicalJson(cart), hash: G.cartHash(cart) }) + "\n");
  process.exit(0);
}

// Produced by purchases.canonical_cart() / cart_hash() (Python), keyword arguments = the cart's keys.
const CASES = [
  {
    "cart": {
      "merchant": {
        "name": "Kroger",
        "domain": "www.Kroger.com"
      },
      "items": [
        {
          "name": "Milk",
          "qty": 2,
          "price": 3.49
        },
        {
          "name": "Bread",
          "qty": 1,
          "price": 2.5
        }
      ],
      "total": 9.48,
      "currency": "usd"
    },
    "canonical": "{\"currency\":\"USD\",\"items\":[{\"name\":\"Bread\",\"price\":\"2.50\",\"qty\":1},{\"name\":\"Milk\",\"price\":\"3.49\",\"qty\":2}],\"merchant\":\"kroger.com\",\"total\":\"9.48\"}",
    "hash": "a298d0723692ab9205406c606279ebb6147b2e7a70e4cadd785b617fa421e2ef"
  },
  {
    "cart": {
      "merchant": "Example-Shop.com",
      "items": [
        {
          "name": "Tea kettle",
          "qty": 1,
          "price": "34.00"
        },
        {
          "name": "Caf\u00e9 mug \u2615",
          "qty": 2,
          "price": 11.75
        }
      ],
      "total": 57.5,
      "currency": "USD"
    },
    "canonical": "{\"currency\":\"USD\",\"items\":[{\"name\":\"Caf\u00e9 mug \u2615\",\"price\":\"11.75\",\"qty\":2},{\"name\":\"Tea kettle\",\"price\":\"34.00\",\"qty\":1}],\"merchant\":\"example-shop.com\",\"total\":\"57.50\"}",
    "hash": "b771d3be73e9e59b67c2b813c3621819698fe2d6a362b1c1bd2cb450c8f6c6a8"
  },
  {
    "cart": {
      "merchant": "kroger.com",
      "items": [],
      "total": "42",
      "currency": "USD"
    },
    "canonical": "{\"currency\":\"USD\",\"items\":[],\"merchant\":\"kroger.com\",\"total\":\"42.00\"}",
    "hash": "9c5c5a38af124ee02831d40d9caa17737bf4481ff85510ebb16d3917f65babf9"
  },
  {
    "cart": {
      "merchant": {
        "name": "  Corner\u00a0 Shop "
      },
      "items": [
        {
          "name": "b  x",
          "qty": "2.5",
          "price": "$1,234.505"
        },
        {
          "name": "b x",
          "qty": null,
          "price": null
        },
        {
          "name": "\ud83d\ude00 tee",
          "qty": 1,
          "price": 0.125
        }
      ],
      "total": "$1,236.005",
      "currency": " gbp "
    },
    "canonical": "{\"currency\":\"GBP\",\"items\":[{\"name\":\"b x\",\"price\":\"0.00\",\"qty\":1},{\"name\":\"b x\",\"price\":\"1234.51\",\"qty\":3},{\"name\":\"\ud83d\ude00 tee\",\"price\":\"0.13\",\"qty\":1}],\"merchant\":\"corner shop\",\"total\":\"1236.01\"}",
    "hash": "f64f6ce0cc42b439ac4aba75182fba5a157653905ac73add1773eb10f9a164e3"
  },
  {
    "cart": {
      "merchant": {
        "name": "Shop",
        "domain": "shop.example"
      },
      "items": [
        {
          "name": "Quote \" and \\ back\nslash",
          "qty": 1,
          "price": 1
        }
      ],
      "total": 1,
      "currency": "USD"
    },
    "canonical": "{\"currency\":\"USD\",\"items\":[{\"name\":\"Quote \\\" and \\\\ back slash\",\"price\":\"1.00\",\"qty\":1}],\"merchant\":\"shop.example\",\"total\":\"1.00\"}",
    "hash": "7cb3247d38b34cccf2448c3d9451ee2ea2d24e8efb9d2c3b26f67d5d44144db2"
  }
];

let n = 0;
function check(name, fn) { fn(); n++; console.log("ok - " + name); }

for (const [i, c] of CASES.entries()) {
  check("canonical JSON matches Python, case " + (i + 1), () => assert.equal(G.canonicalJson(c.cart), c.canonical));
  check("hash matches Python, case " + (i + 1), () => assert.equal(G.cartHash(c.cart), c.hash));
}
check("the pure-JS sha256 agrees with node:crypto", () => {
  for (const s of ["", "abc", "a".repeat(55), "a".repeat(56), "a".repeat(64), "a".repeat(1000), CASES[1].canonical, CASES[3].canonical]) {
    assert.equal(G.sha256Hex(s), crypto.createHash("sha256").update(s, "utf8").digest("hex"));
  }
});
check("item order on the page does not change the hash", () => {
  const a = { currency: "USD", merchant: "x.com", total: 3, items: [{ name: "b", qty: 1, price: 1 }, { name: "a", qty: 1, price: 2 }] };
  assert.equal(G.cartHash(a), G.cartHash({ ...a, items: [...a.items].reverse() }));
});
check("a changed total changes the hash", () => {
  assert.notEqual(G.cartHash({ merchant: "x.com", total: 10 }), G.cartHash({ merchant: "x.com", total: 10.01 }));
});
check("amounts round half up to 2-decimal strings, like amount_str()", () => {
  assert.equal(G.money2(5), "5.00"); assert.equal(G.money2("$1,234.5"), "1234.50"); assert.equal(G.money2(0.1 + 0.2), "0.30");
  assert.equal(G.money2(19.999), "20.00"); assert.equal(G.money2(0.125), "0.13"); assert.equal(G.money2(1.005), "1.01");
});
console.log(`${n} checks passed`);
