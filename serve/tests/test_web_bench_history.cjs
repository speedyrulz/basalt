"use strict";
/* The Benchmark history: the sentence for each of the server's answers, and the dialog with its runs, failures and late answers. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = f => fs.readFileSync(path.join(__dirname, "../web", f), "utf8");
const lang = code => { const c = {}; c.window = c; vm.runInNewContext(web(`i18n-${code}.js`), c); return c.BASALT_LOCALES[code].strings; };
const word = strings => (k, p) => { assert.ok(k in strings, k); return strings[k].replace(/\{(\w+)\}/g, (m, n) => p?.[n] ?? m); };
const num = (v, d = 0) => v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const buildOf = /^const buildOf = .*$/m.exec(web("topbar.js"))[0];

function boot(answer, { code = "en", key = "" } = {}) {
  const asked = [], hosts = [], listeners = {};
  let redraw = null, covered = 0;
  const node = () => { const kids = {}; return { kids, innerHTML: "", textContent: "", hidden: false, focus() {}, addEventListener() {}, querySelector(s) { return kids[s] ??= node(); }, remove() { this.gone = true; } }; };
  const ctx = { console, URLSearchParams, coverPage: () => { covered++; return () => { covered--; }; }, BTLock: { key: () => key },
    BTI18N: { tag: "en-US", t: word(lang(code)), num, apply() {}, onChange: f => { redraw = f; } },
    document: { createElement: node, body: { append: h => hosts.push(h) }, addEventListener: (k, f) => { listeners[k] = f; }, removeEventListener: k => { delete listeners[k]; } },
    fetch: async (url, opts) => { asked.push([url, opts.headers.Authorization]); return answer(); } };
  vm.runInNewContext(`${buildOf}\n${web("bench-history.js")}\nglobalThis.H = BTBenchHistory; globalThis.sentence = benchSentence;`, ctx);
  const part = s => hosts.at(-1).kids[s];
  return { ctx, H: ctx.H, asked, hosts, listeners, part, covered: () => covered, redraw: () => redraw() };
}
const plain = s => s.replace(/[\u2068\u2069]/g, "");
const OLD = { version: "0.11.0", commit: "aaaa" }, NEW = { version: "0.12.0", commit: null };
const run = (build, more = {}) => ({ at: 1767000000, build, setup: "s", shared: false, rev: 1, took_s: 60,
  rows: { conv: { tps: 88, n: 9, acc: 70, len: 2, est: false }, struct: { tps: 90.04, n: 9, acc: null, len: null, est: false }, prose: { tps: 1, n: 9, acc: null, len: null, est: false }, prefill: { tps: 4200, n: 16000, est: false } },
  facts: { cards: ["RTX 5090", "RTX 5090"], power_limits: [575, 575], driver: "595", kv: "fp8", slots: 4, context: 32768 }, ...more });
const compared = { status: "compared", build: OLD, at: 1, decode: -12.4, prefill: .3, rows: { conv: -12.4, struct: 3.2, prose: .2, prefill: .3 } };

(async () => {
  // every status has words in every language, and none of them names a cause or leaves a placeholder open
  const statuses = ["setup", "prompts", "first", "unknown_build", "shared", "estimated", "not_kept"];
  for (const code of ["ar", "en", "es", "fr", "hu", "it", "ko", "ru", "tr", "zh"]) {
    const { ctx } = boot(null, { code });
    for (const c of [null, compared, ...statuses.map(status => ({ status, build: OLD }))]) {
      const s = ctx.sentence(c, word(lang(code)), num);
      assert.ok(s && !/[{}]|undefined/.test(s), `${code} ${c && c.status}: ${s}`);
      if (c && ["compared", "setup", "prompts"].includes(c.status)) assert.ok(s.includes("\u2068v0.11.0 \u00b7 aaaa\u2069"), `${code}: the build keeps its direction`);
    }
  }
  {
    const { H } = boot(null);
    assert.equal(plain(H.say(compared)), "Decode: 12% slower. Prefill: about the same. Compared with v0.11.0 \u00b7 aaaa, same settings. "
      + "One run is a single pass, and speeds vary from run to run. Run it again before you trust a difference.");
    assert.equal(H.say({ status: "first" }), "No earlier run of another build to compare with.");
    assert.equal(H.say({ status: "not_kept" }), "This run was not added to the history.");
  }

  // the dialog: the sentence and what else changed, then the runs with the newest one's differences
  {
    const answer = { model: "M & <b>", saved: true, compare: { ...compared, power_limits: [[575, 575], [400, 400]], driver: ["595", "600"] },
      runs: [run(NEW), run({ version: "<i>", commit: "" }, { setup: "other", shared: true }), run(null, { rows: { ...run(OLD).rows, prefill: { tps: 9, n: 1, est: true } } })] };
    const t = boot(() => ({ ok: true, json: async () => answer }), { key: "k" });
    const opening = t.H.open("M & <b>");
    assert.match(t.part("#bh-say").innerHTML, /Reading the history/);
    assert.equal(t.part("#bh-runs").hidden, true);
    await opening;
    assert.deepEqual(t.asked, [["api/bench?model=M%20%26%20%3Cb%3E", "Bearer k"]]);
    const say = plain(t.part("#bh-say").innerHTML), runs = t.part("#bh-runs").innerHTML.split("</li>");
    assert.match(say, /^<p class="bhs">Decode: 12% slower/);
    assert.match(say, /Power limit: 575 W \+ 575 W before, 400 W \+ 400 W now\./);
    assert.match(say, /Driver: 595 before, 600 now\./);
    assert.match(say, /single pass/);
    assert.ok(!say.includes("Not saved"));
    assert.equal(runs.length, 4);
    for (const s of ["v0.12.0", "88.0 <i>tok/s</i> <small>\u221212%</small>", "90.0 <i>tok/s</i> <small>+3%</small>", "4,200 <i>tok/s</i> <small>0%</small>", "RTX 5090 + RTX 5090", "KV fp8", "Context 32,768", "4 slots"]) assert.ok(runs[0].includes(s), s);
    assert.ok(!runs[0].includes("bht") && !runs[1].includes("<small>"));
    assert.ok(runs[1].includes("v&lt;i&gt;") && runs[1].includes("Different settings") && runs[1].includes("Other requests ran"));
    assert.ok(runs[2].includes("<b>-</b>") && runs[2].includes("No server timings"));
    assert.equal(t.part(".bhm").textContent, "M & <b>");
    t.redraw();
    t.listeners.keydown({ key: "Escape", stopPropagation() {} });
    assert.deepEqual([t.hosts[0].gone, t.covered(), Object.keys(t.listeners)], [true, 0, []]);
    t.redraw();                                       // a language switch with the dialog closed draws nothing
  }

  // a half is rounded the same way in the sentence and in the newest run's rows
  for (const [v, words, row] of [[-12.5, "13% slower", "\u221213%"], [-.5, "1% slower", "\u22121%"], [-.4, "about the same", "0%"], [.5, "1% faster", "+1%"], [12.5, "13% faster", "+13%"]]) {
    const compare = { ...compared, decode: v, rows: { conv: v, struct: v, prose: v, prefill: v } };
    const t = boot(() => ({ ok: true, json: async () => ({ model: "M", saved: true, compare, runs: [run(NEW), run(OLD)] }) }));
    await t.H.open("m");
    assert.ok(t.part("#bh-say").innerHTML.includes(`Decode: ${words}.`), `${v}`);
    assert.equal(t.part("#bh-runs").innerHTML.split(`<small>${row}</small>`).length, 5, `${v}`);
  }

  // no run yet, and a history that is not on disk; no model loaded asks for the server's own
  {
    const t = boot(() => ({ ok: true, json: async () => ({ model: "M", saved: false, compare: null, runs: [] }) }));
    await t.H.open("");
    assert.deepEqual(t.asked, [["api/bench", undefined]]);
    assert.match(t.part("#bh-say").innerHTML, /No runs yet\..*Not saved to disk/);
    assert.equal(t.part("#bh-runs").hidden, true);
  }

  // an error is named, as text; an answer after the dialog closed is dropped
  for (const [answer, want] of [[() => ({ ok: false, status: 404, json: async () => ({ error: { message: "<b>no" } }) }), /&lt;b&gt;no/],
    [() => ({ ok: false, status: 502, json: async () => { throw new Error("html"); } }), /HTTP 502/], [() => { throw new Error("offline"); }, /offline/]]) {
    const t = boot(answer);
    await t.H.open("m");
    assert.match(t.part("#bh-say").innerHTML, want);
  }
  {
    const t = boot(() => ({ ok: true, json: async () => ({ model: "M", saved: true, compare: null, runs: [] }) }));
    const opening = t.H.open("m");
    t.H.close();
    await opening;
    assert.match(t.part("#bh-say").innerHTML, /Reading the history/);
  }
  console.log("test_web_bench_history: ok");
})().catch(e => { console.error(e); process.exit(1); });
