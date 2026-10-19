// node extension/test/linkcheck.test.mjs
// "Link this browser" from the admin panel: the background worker must accept the hand-over only from link.js on a
// Guardian origin, and only a well-formed payload. Also checks link.js / manifest.json stay in step with the list.
// The tokens and secrets below are made-up test values.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { GUARDIAN_ORIGINS, guardianOrigin, trustedLinkSender, validateLinkPayload } from "../linkcheck.js";

const here = dirname(fileURLToPath(import.meta.url));
const TOKEN = "gd_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0-_x";
const SECRET = "s3cr3t_test-value-0123456789abcdef";
const TAIL = "https://laptop-r4uvue36.tail06adb8.ts.net";
const RID = "abcdefghijklmnopabcdefghijklmnop";
let n = 0;
const t = (name, fn) => { fn(); n++; };

// ------------------------------------------------------------------ origins
t("origins", () => {
  assert.equal(guardianOrigin(TAIL + "/admin#quick"), TAIL);
  assert.equal(guardianOrigin("http://127.0.0.1:8080/app/"), "http://127.0.0.1:8080");
  assert.equal(guardianOrigin("http://127.0.0.1:8081/admin"), "");
  assert.equal(guardianOrigin("http://127.0.0.1/admin"), "");
  assert.equal(guardianOrigin("https://laptop-r4uvue36.tail06adb8.ts.net.evil.com/admin"), "");
  assert.equal(guardianOrigin("http://laptop-r4uvue36.tail06adb8.ts.net/admin"), "");   // wrong scheme
  assert.equal(guardianOrigin("https://evil.example/admin"), "");
  assert.equal(guardianOrigin("not a url"), "");
  assert.equal(guardianOrigin(undefined), "");
});

// ------------------------------------------------------------------ sender
t("sender", () => {
  const ok = { id: RID, url: TAIL + "/admin", origin: TAIL, frameId: 0, tab: { id: 3 } };
  assert.equal(trustedLinkSender(ok, RID), TAIL);
  assert.equal(trustedLinkSender({ id: RID, url: "http://localhost:8080/admin" }, RID), "http://localhost:8080");
  assert.equal(trustedLinkSender({ ...ok, id: "someotherextensionidxxxxxxxxxxxx" }, RID), "");
  assert.equal(trustedLinkSender({ ...ok, id: undefined }, RID), "");
  assert.equal(trustedLinkSender(ok, ""), "");
  assert.equal(trustedLinkSender({ ...ok, url: "https://evil.example/admin", origin: "https://evil.example" }, RID), "");
  assert.equal(trustedLinkSender({ ...ok, origin: "https://evil.example" }, RID), "");      // url and origin disagree
  assert.equal(trustedLinkSender({ ...ok, frameId: 2 }, RID), "");                         // an iframe
  assert.equal(trustedLinkSender(null, RID), "");
});

// ------------------------------------------------------------------ payload
t("payload accepted", () => {
  const r = validateLinkPayload({ server: TAIL + "/", token: TOKEN, agent: { port: 8377, secret: SECRET, machine: "LAPTOP-R4UVUE36" } }, TAIL);
  assert.deepEqual(r, { ok: true, server: TAIL, token: TOKEN, agent: { port: 8377, secret: SECRET, machine: "LAPTOP-R4UVUE36" } });
  const r2 = validateLinkPayload({ server: "http://127.0.0.1:8080", token: TOKEN, agent: null }, "http://127.0.0.1:8080");
  assert.equal(r2.ok, true);
  assert.equal(r2.agent, null);
  assert.equal(r2.server, "http://127.0.0.1:8080");
  // a different Guardian origin than the page (admin opened on 127.0.0.1, server reported as the tailnet name)
  assert.equal(validateLinkPayload({ server: TAIL, token: TOKEN }, "http://127.0.0.1:8080").ok, true);
  // a path on the server address is dropped: only the origin is stored
  assert.equal(validateLinkPayload({ server: TAIL + "/admin?x=1", token: TOKEN }, TAIL).server, TAIL);
  // the machine name is cleaned and cut short
  const long = validateLinkPayload({ server: TAIL, token: TOKEN, agent: { port: 1024, secret: SECRET, machine: "PC\n\u0000" + "x".repeat(200) } }, TAIL);
  assert.equal(long.ok, true);
  assert.equal(long.agent.machine.length, 80);
  assert.ok(!/[\n\u0000]/.test(long.agent.machine));
  assert.equal(validateLinkPayload({ server: TAIL, token: TOKEN, agent: { port: 65535, secret: SECRET } }, TAIL).agent.machine, "");
});

const refused = (p, origin = TAIL) => {
  const r = validateLinkPayload(p, origin);
  assert.equal(r.ok, false, JSON.stringify(p));
  assert.equal(typeof r.detail, "string");
  assert.ok(r.detail.length > 0);
  assert.ok(!r.detail.includes(TOKEN) && !r.detail.includes(SECRET), "a refusal never echoes the values");
  return r;
};

t("payload refused: shape", () => {
  for (const p of [null, undefined, "x", 42, [], [TAIL, TOKEN]]) refused(p);
});

t("payload refused: server", () => {
  refused({ server: "https://evil.example", token: TOKEN });
  refused({ server: "http://127.0.0.1:9999", token: TOKEN }, "http://127.0.0.1:8080");
  refused({ server: "ftp://127.0.0.1:8080", token: TOKEN }, "http://127.0.0.1:8080");
  refused({ server: "javascript:alert(1)", token: TOKEN });
  refused({ server: "https://user:pw@laptop-r4uvue36.tail06adb8.ts.net", token: TOKEN });
  refused({ server: "", token: TOKEN });
  refused({ token: TOKEN });
  refused({ server: 7, token: TOKEN });
});

t("payload refused: token", () => {
  refused({ server: TAIL, token: "" });
  refused({ server: TAIL, token: "abc_" + TOKEN.slice(3) });
  refused({ server: TAIL, token: "gd_short" });
  refused({ server: TAIL, token: TOKEN + " " });
  refused({ server: TAIL, token: TOKEN + "\n" });
  refused({ server: TAIL, token: "gd_" + "a".repeat(300) });
  refused({ server: TAIL, token: { toString: () => TOKEN } });
});

t("payload refused: agent", () => {
  const base = { server: TAIL, token: TOKEN };
  for (const port of [0, 80, 1023, 65536, 8377.5, "8377", NaN, null, undefined, -1]) {
    refused({ ...base, agent: { port, secret: SECRET, machine: "PC" } });
  }
  refused({ ...base, agent: { port: 8377, secret: "", machine: "PC" } });
  refused({ ...base, agent: { port: 8377, secret: "short", machine: "PC" } });
  refused({ ...base, agent: { port: 8377, secret: SECRET + "\r\n", machine: "PC" } });
  refused({ ...base, agent: { port: 8377, machine: "PC" } });
  refused({ ...base, agent: "8377" });
  refused({ ...base, agent: [8377, SECRET] });
});

// ------------------------------------------------------------------ manifest + link.js agree with the list
t("manifest", () => {
  const m = JSON.parse(readFileSync(join(here, "..", "manifest.json"), "utf8"));
  const cs = m.content_scripts.find((c) => c.js.includes("link.js"));
  assert.ok(cs, "link.js is a content script");
  assert.equal(cs.js.length, 1);
  assert.equal(cs.run_at, "document_start");
  const want = GUARDIAN_ORIGINS.flatMap((o) => [o + "/admin*", o + "/app*"]).sort();
  assert.deepEqual([...cs.matches].sort(), want);
  assert.ok(!cs.all_frames, "top frame only");
  for (const other of m.content_scripts) if (other !== cs) assert.ok(!other.js.includes("link.js"));
  const src = readFileSync(join(here, "..", "link.js"), "utf8");
  for (const o of GUARDIAN_ORIGINS) assert.ok(src.includes(JSON.stringify(o)), "link.js lists " + o);
  assert.ok(src.includes("event.source !== window") && src.includes("event.origin !== location.origin"));
  assert.ok(src.includes('data.source !== "guardian-admin"') && src.includes('data.type !== "link"'));
  assert.ok(!/console\./.test(src), "link.js logs nothing");
  assert.ok(!/postMessage\([^)]*,\s*["']\*["']/.test(src), "never posts to any origin");
});

t("nothing logged", () => {
  for (const f of ["linkcheck.js", "link.js"]) {
    assert.ok(!/console\./.test(readFileSync(join(here, "..", f), "utf8")), f + " logs nothing");
  }
  const bg = readFileSync(join(here, "..", "background.js"), "utf8");
  const start = bg.indexOf("async function linkFromAdmin"), end = bg.indexOf("// ----", start);
  assert.ok(start > 0 && end > start);
  assert.ok(!/console\./.test(bg.slice(start, end)), "the link handler logs nothing");
});

process.stdout.write(`linkcheck: ${n} groups passed\n`);
