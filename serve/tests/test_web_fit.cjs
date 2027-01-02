"use strict";
/* The memory check (fit.js): what an answer of the engine becomes on the page, and which change "Use these settings" makes. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { fitGib, fitParts, fitHostParts, fitChange, fitAnswer } = require("../web/fit.js");

const web = f => fs.readFileSync(path.join(__dirname, "../web", f), "utf8");
const window = {};
new Function("window", web("i18n-en.js"))(window);
const en = window.BASALT_LOCALES.en.strings;
const t = (k, p = {}) => { assert.ok(k in en, k); return en[k].replace(/\{(\w+)\}/g, (_, n) => p[n]); };
const plain = h => h.replace(/<[^>]+>/g, " ").replace(/[\u2068\u2069]/g, "").replace(/&#39;/g, "'").replace(/\s+/g, " ");

// an answer of the engine: a mixture of experts on a 32 GB card
const card = { device: 0, visible: 0, role: "main", free: 33179631616, total: 33711521792, reclaimed: 0, reserve: 570425344, weights: 2732589056,
  kv: { bytes: 128368640, per_token: 12097, full: 3246833664 }, workspace: 142096116, runtime: 435177516, vision: 0,
  experts: { count: 10240, full: 10240, bytes: 18122014720, share: 1 }, used: 21560246048 };
const memory = { kv: "int8", context: 262144, verdict: "fits", why: "", experts: { total: 10240, bytes: 18119557120 }, cards: [card],
  host: { experts: 0, expert_bytes: 18119557120, ple_mode: "direct", ple: 0, pinned: 1264386048, total: 19383943168, available: 122246189056, reclaimed: 0 },
  largest_context: { fp16: { starts: 1048576, fits: 537600 }, int8: { starts: 1048576, fits: 0 } } };
const answer = { warning: "", notes: [], kv: { supported: ["fp16", "int8"], default: "fp16", experimental: ["int8"] }, max_context: 1048576, memory,
  memory_reason: null, cards: [{ visible: 1, name: "RTX 5090" }], loaded: null };

assert.equal(fitGib(2 ** 30), "1.0 GiB");
assert.equal(fitParts(card).reduce((n, p) => n + p[1], 0), card.used, "the parts are the card's whole use");
assert.ok(!fitParts(card).some(p => p[0] === "fit.vision"), "nothing of a part is no row");
assert.equal(fitHostParts(memory.host).reduce((n, p) => n + p[1], 0), memory.host.total);

// each verdict is an estimate; the card has its own number and name
for (const [verdict, words] of [["fits", "it fits on the GPU"], ["ram", "it starts, with part of it in RAM"], ["no", "it does not start"]]) {
  const h = fitAnswer({ ...answer, memory: { ...memory, verdict, why: verdict === "no" ? "3.1 GiB short <b>" : "" } }, t);
  assert.ok(plain(h).includes(`Estimate: ${words}`), plain(h));
  assert.ok(!h.includes("<b>"), "the engine's words are text");
}
{
  const h = fitAnswer(answer, t), text = plain(h);
  for (const part of ["int8, 262,144 tokens", "GPU 1, RTX 5090", "Takes 20.1 GiB of 30.9 GiB free", "Experts 16.9 GiB", "KV cache at the full context 3.0 GiB", "Kept free 0.5 GiB",
    "System RAM", "Takes 18.1 GiB of 113.9 GiB free", "fp16 1,048,576 537,600", "int8 experimental 1,048,576 None"]) assert.ok(text.includes(part), `${part}\n${text}`);
  assert.ok(!text.includes("loaded now"), "nothing is loaded: nothing is said of it");
  assert.match(h, /<button type="button" data-kv="fp16" data-n="537600" aria-label="Use 537,600 tokens with fp16">/);
  assert.equal((h.match(/class="sbar" aria-hidden="true"/g) || []).length, 2, "the bars are for the eye: the rows say the same");
}
// what is loaded: counted, or named as not counted; none held is no line
{
  const says = loaded => plain(fitAnswer({ ...answer, loaded }, t));
  assert.ok(says({ vram_mib: 20480, ram_mib: 1024 }).includes("20.0 GiB of VRAM") && says({ vram_mib: 20480, ram_mib: 1024 }).includes("1.0 GiB of RAM"));
  assert.ok(says({ vram_mib: null, ram_mib: 1024 }).includes("The VRAM held by what is loaded now can't be read and is not counted as free."));
  assert.ok(says({ vram_mib: 5, ram_mib: null }).includes("The RAM held by what is loaded now can't be read and is not counted as free."));
  assert.ok(!says({ vram_mib: 0, ram_mib: 0 }).includes("loaded now"));
}
// a model without a dry run is no error
{
  const text = plain(fitAnswer({ ...answer, memory: null, memory_reason: "it sizes as it loads" }, t));
  assert.ok(text.includes("This model can't be checked") && text.includes("it sizes as it loads") && !text.includes("Estimate"));
}
// the change is the planned start's; a flag of the command line is left out, and stands in its way with another value
assert.deepEqual(fitChange(memory, true, {}), { changes: { "max-context": 262144, kv: "int8" }, blocked: [] });
assert.deepEqual(fitChange(memory, false, {}), { changes: { "max-context": 262144 }, blocked: [] });
assert.deepEqual(fitChange(memory, true, { kv: "int8" }), { changes: { "max-context": 262144 }, blocked: [] });
assert.deepEqual(fitChange(memory, true, { kv: "fp8", "max-context": "262144" }), { changes: {}, blocked: ["kv"] });
