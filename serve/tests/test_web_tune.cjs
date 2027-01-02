"use strict";
/* Auto-tune (tune.js): what the server's job becomes on the page. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { tuneBusy, tuneLine, tuneReport } = require("../web/tune.js");

const web = f => fs.readFileSync(path.join(__dirname, "../web", f), "utf8");
const window = {};
new Function("window", web("i18n-en.js"))(window);
const en = window.BASALT_LOCALES.en.strings;
const t = (k, p = {}) => { assert.ok(k in en, k); return en[k].replace(/\{(\w+)\}/g, (_, n) => p[n]); };
const plain = h => h.replace(/<[^>]+>/g, " ").replace(/[\u2068\u2069]/g, "").replace(/&#39;/g, "'").replace(/\s+/g, " ");

const run = (key, value, conv, struct, prose, vram = 10240, ssd = 0) => ({ key, value, conv, struct, prose, experts: { vram, ssd }, seconds: 20 });
const runs = [run(null, null, 556.6, 1442.1, 476.5), run("spec", 12, 597.4, 1948.5, 471.5), { key: "spec", value: 0, error: "not <b> here", seconds: 2 },
  run("spec", 12, 611.4, 1922.2, 343.2), run(null, null, 596.1, 1448, 486.8)];
const job = { model: "two.basalt", phase: "done", since: new Date(2027, 0, 2, 14, 5) / 1000, changed: false, compared: true, mixed: [], total: 14, current: null, left_s: null, stopping: false, now: {}, power: ["400 W"], runs, error: null, restore_error: null,
  verdict: { key: "spec", value: 12, changes: { conv: { change: 0.0257, clear: false }, struct: { change: 0.3276, clear: true }, prose: { change: -0.03, clear: false } } } };

// only the tests that got clearly faster are said to be, and that it is a part of them
{
  const h = tuneReport(job, t, "en-US"), text = plain(h);
  for (const part of ["two.basalt is faster on this machine with spec 12", "Every run of two.basalt, in tokens", "Started Jan 2, 02:05 PM.", "Every run had 10,240 experts in VRAM.", "Structured JSON: 33% faster", "Conversation: no clear change", "Prose: no clear change", "Only part of the tests got faster.",
    "Current 557 1,442 477", "spec 12 597 1,949 472", "spec 12 611 1,922 343", "Current 596 1,448 487", "Power limit: 400 W."]) assert.ok(text.includes(part), `${part}\n${text}`);
  assert.ok(!/3% slower|-3%|2\.6|3% faster ,/.test(text), "a difference within the noise has no number");
  assert.equal((h.match(/<tr class="sum">/g) || []).length, 2);
  assert.ok(h.includes('<td colspan="3"><bdi dir="auto">not &lt;b&gt; here</bdi></td>'), "a failed setting has its reason, as text");
  const all = { ...job, verdict: { ...job.verdict, changes: Object.fromEntries(["conv", "struct", "prose"].map(k => [k, { change: .3, clear: true }])) } };
  assert.ok(!plain(tuneReport(all, t)).includes("Only part"));
}
// without a winner: nothing gained, one gained here and lost there, and nothing could be compared
{
  const none = more => plain(tuneReport({ ...job, verdict: null, power: [], ...more }, t)), text = none({});
  for (const part of ["No faster setting found for two.basalt", "No setting was clearly faster on one kind of text without being slower on another. Keep the current settings.", "spec 12 597"]) assert.ok(text.includes(part), `${part}\n${text}`);
  assert.ok(!/Power limit|no larger than|slower on another:/.test(text), text);
  const both = none({ mixed: [{ key: "spec", value: 12, changes: { conv: { change: .06, clear: false }, struct: { change: .351, clear: true }, prose: { change: -.118, clear: true } } }] });
  assert.ok(both.includes("spec 12 was faster on one kind of text and slower on another: Conversation: no clear change Structured JSON: 35% faster Prose: 12% slower"), both);
  const failed = none({ compared: false, runs: [runs[0], { ...runs[2], value: 12 }, runs[4]] });
  assert.ok(failed.includes("No other setting could be measured twice") && !failed.includes("No setting was"), failed);
}
// experts that moved between the runs have a column, and a failed run spans it
{
  const h = tuneReport({ ...job, runs: [run(null, null, 50, 60, 40, 798, 0), run("spec", 12, 50, 70, 40, 672, 0), runs[2]] }, t), text = plain(h);
  for (const part of ["Prose Experts in VRAM Current 50 60 40 798 spec 12 50 70 40 672", "The runs had their experts in different places"]) assert.ok(text.includes(part), text);
  assert.ok(h.includes('<td colspan="4">') && !/on SSD|Every run had/.test(text), text);
  const dense = plain(tuneReport({ ...job, runs: [{ ...runs[0], experts: {} }] }, t));
  assert.ok(!dense.toLowerCase().includes("experts"), dense);
}
// a result of settings the config no longer has
{
  const text = plain(tuneReport({ ...job, changed: true }, t));
  assert.ok(text.includes("The settings of two.basalt have changed since this run."), text);
}
// where a run is
const line = more => plain(tuneLine({ ...job, verdict: null, ...more }, t)).trim();
assert.equal(line({ phase: "measuring", runs: runs.slice(0, 1), current: { key: "spec", value: 12 } }), "Run 2 of 14: spec 12");
assert.equal(line({ phase: "measuring", runs: [], current: { key: null, value: null } }), "Run 1 of 14: Current");
assert.equal(line({ phase: "measuring", stopping: true }), "Stopping");
assert.equal(line({ phase: "restoring", stopping: true }), "Loading what was loaded before");
assert.equal(line({ phase: "failed", error: "not enough VRAM" }), "The run for two.basalt failed: not enough VRAM");
assert.equal(line({ phase: "stopped" }), "Stopped measuring two.basalt. Nothing was changed.");
assert.equal(tuneLine(null, t), "");
assert.deepEqual(["starting", "measuring", "restoring", "done", "failed", "stopped"].map(phase => tuneBusy({ phase })), [true, true, true, false, false, false]);
{
  const going = plain(tuneReport({ ...job, phase: "measuring", verdict: null, left_s: 250 }, t));
  assert.ok(going.includes("About 4 min left. You can close this window") && !going.includes("faster on"), going);
  assert.ok(plain(tuneReport({ ...job, phase: "stopped", verdict: null, restore_error: "out of memory" }, t)).includes("did not load again: out of memory"));
}
