// node extension/test/trail.test.mjs
// Global Privacy Control (Sec-GPC header rule + navigator.globalPrivacyControl) and the Email Trail alias offer:
// the files exist, the manifest declares them, the page signal really is true, and the alias offer never submits a form.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const read = (f) => readFileSync(join(here, "..", f), "utf8");
let n = 0;
const t = (name, fn) => { fn(); n++; };

t("manifest", () => {
  const m = JSON.parse(read("manifest.json"));
  assert.equal(m.manifest_version, 3);
  for (const p of ["declarativeNetRequest", "scripting", "storage"]) assert.ok(m.permissions.includes(p), p);
  const rr = m.declarative_net_request.rule_resources;
  assert.deepEqual(rr.map((r) => [r.id, r.enabled, r.path]), [["gpc", true, "gpc_rules.json"]]);
  const cs = m.content_scripts.find((c) => c.js.includes("trailalias.js"));
  assert.ok(cs && cs.run_at === "document_idle" && !cs.all_frames);
});

t("Sec-GPC header rule", () => {
  const rules = JSON.parse(read("gpc_rules.json"));
  assert.equal(rules.length, 1);
  assert.equal(rules[0].action.type, "modifyHeaders");
  assert.deepEqual(rules[0].action.requestHeaders, [{ header: "Sec-GPC", operation: "set", value: "1" }]);
  assert.ok(rules[0].condition.resourceTypes.includes("main_frame") && rules[0].condition.resourceTypes.includes("xmlhttprequest"));
});

t("navigator.globalPrivacyControl", () => {
  class Navigator {}
  const ctx = { Navigator, navigator: new Navigator() };
  vm.runInNewContext(read("gpc.js"), ctx);
  assert.equal(ctx.navigator.globalPrivacyControl, true);
  vm.runInNewContext(read("gpc.js"), ctx);              // twice is harmless
  assert.equal(ctx.navigator.globalPrivacyControl, true);
});

t("background wires the switch and the alias call", () => {
  const bg = read("background.js");
  assert.ok(bg.includes('updateEnabledRulesets(gpc ? { enableRulesetIds: ["gpc"] } : { disableRulesetIds: ["gpc"] })'));
  assert.ok(bg.includes('world: "MAIN"') && bg.includes('js: ["gpc.js"]'));
  assert.ok(bg.includes('call("/api/f/trail/aliases", body)') && bg.includes('source: "extension"'));
  assert.ok(bg.includes("registeredDomain(host)"), "the site comes from the tab's own address");
});

t("alias offer fills one field and never submits", () => {
  const src = read("trailalias.js");
  assert.ok(!/\.submit\(|requestSubmit|new Event\(["']submit/.test(src), "never submits");
  assert.ok(src.includes('btn.type = "button"'), "the offer is not a submit button");
  assert.ok(src.includes("setter.call(field, value)"), "fills only the field it was offered on");
  assert.ok(!/console\./.test(src) && !/console\./.test(read("gpc.js")), "logs nothing");
  assert.ok(!/fetch\(|XMLHttpRequest/.test(src), "the page script talks only to the extension");
});

console.log(`trail.test: ${n} checks passed`);
