"use strict";
/* Speeds by day: a chart's marks, and the dialog with its groups, its list and its empty and unsaved states. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = f => fs.readFileSync(path.join(__dirname, "../web", f), "utf8");
const lang = code => { const c = {}; c.window = c; vm.runInNewContext(web(`i18n-${code}.js`), c); return c.BASALT_LOCALES[code].strings; };
const word = strings => (k, p) => { assert.ok(k in strings, k); return strings[k].replace(/\{(\w+)\}/g, (m, n) => p?.[n] ?? m); };
const buildOf = /^const buildOf = .*$/m.exec(web("topbar.js"))[0];

function boot(answer, code = "en") {
  const asked = [], hosts = [];
  let redraw = [];
  const node = () => { const kids = {}; return { kids, innerHTML: "", textContent: "", hidden: false, classList: { add() {} }, focus() {}, addEventListener() {}, querySelector(s) { return kids[s] ??= node(); }, remove() {} }; };
  const ctx = { console, coverPage: () => () => {}, BTLock: { key: () => "k" },
    BTI18N: { tag: "en-US", t: word(lang(code)), num: (v, d = 0) => v.toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }), apply() {}, onChange: f => redraw.push(f) },
    document: { createElement: node, body: { append: h => hosts.push(h) }, addEventListener() {}, removeEventListener() {} },
    fetch: async url => { asked.push(url); return { ok: true, json: async () => answer }; } };
  vm.runInNewContext(`${buildOf}\n${web("console-kit.js")}\n${web("bench-history.js")}\n${web("daily-speeds.js")}\nglobalThis.S = BTDailySpeeds; globalThis.dayChart = dayChart;`, ctx);
  return { ctx, S: ctx.S, asked, part: s => hosts.at(-1).kids[s], redraw: () => redraw.forEach(f => f()) };
}
const speed = (tok_s, n = 3) => ({ n, tok_s, low: tok_s * .8, high: tok_s * 1.2 });
const A = { version: "0.11.0", commit: "aaaa" }, B = { version: "0.12.0", commit: "<b>" };
const day = (d, more = {}) => ({ day: d, build: A, setup: "now", size: 0, beside: false, decode: speed(50), prefill: null, ...more });

(async () => {
  // the marks: calendar places, a line for each setup, a mark where a build is first seen
  {
    const { dayChart } = boot(null).ctx;
    const rows = [day("2026-03-28", { setup: "old" }), day("2026-03-29", { setup: "old" }), day("2026-03-30"), day("2026-04-01", { decode: null, prefill: speed(9) }), day("2026-04-07", { build: B })];
    const c = dayChart(rows, "decode", "now", () => 100);
    assert.deepEqual([...c.points].map(p => [+p.x.toFixed(1), p.y, +p.top.toFixed(1), +p.low.toFixed(1), p.now]), [[1, 50, 40, 60, false], [10.8, 50, 40, 60, false], [20.6, 50, 40, 60, true], [99, 50, 40, 60, true]]);
    assert.deepEqual([...c.lines].map(l => l.length), [2, 2]);
    assert.deepEqual([...c.builds], [99]);
    const one = dayChart([day("2026-03-28")], "decode", "now", () => 100);
    assert.deepEqual([one.points[0].x, one.lines.length, one.builds.length, one.days.length], [50, 0, 0, 1]);

    // two setups and two builds on every day: a line each, and one mark
    const both = [1, 2, 3, 4].flatMap(d => [day(`2026-03-0${d}`, { setup: "old" }), day(`2026-03-0${d}`, d > 1 ? { build: B } : {})]);
    const ab = dayChart(both, "decode", "now", () => 100);
    assert.deepEqual([...ab.lines].map(l => l.length), [4, 4]);
    assert.deepEqual([...ab.builds].map(x => +x.toFixed(1)), [33.7]);

    // 30 calendar days up to the newest, whatever is kept: a year of days, or one from a clock that was wrong
    const date = i => new Date(Date.UTC(2026, 0, 1 + i)).toISOString().slice(0, 10);
    for (const rows of [Array.from({ length: 400 }, (_, i) => day(date(i))), [day("1970-01-01"), ...Array.from({ length: 31 }, (_, i) => day(date(369 + i)))]]) {
      const c = dayChart(rows, "decode", "now", () => 100), xs = [...c.points].map(p => p.x);
      assert.deepEqual([xs.length, xs[0], xs[29], ...c.days], [30, 1, 99, date(370), date(399)]);
      assert.ok(xs.every((x, i) => !i || x - xs[i - 1] > 3), "the days are spread out");
      assert.equal(c.builds.length, 0);
    }
    assert.deepEqual([...dayChart([day("2025-01-01"), day("2026-03-28", { build: B })], "decode", "now", () => 100).builds], [50], "a build that is new since an older day");
  }

  // the group of the newest day is shown first; the menus show another, also after a language switch
  {
    const t = boot({ model: "M", saved: true, setup: "now", days: [day("2026-03-29", { size: 8192, beside: true, build: B, prefill: speed(4000.4, 1234) }),
      day("2026-03-29"), day("2026-03-28", { size: 8192, beside: true, setup: "old", build: null })] });
    await t.S.open("M x");
    assert.deepEqual(t.asked, ["api/speeds?model=M%20x"]);
    const list = () => t.part("#bh-runs").innerHTML.split("</li>").slice(0, -1);
    assert.equal(list().length, 2);
    for (const s of ["Mar 29, 2026", "v0.12.0 \u00b7 &lt;b&gt;", "50.0 <i>tok/s</i>", "40.0\u00a0\u2013\u00a060.0", "4,000 <i>tok/s</i>", "Requests: 1,234"]) assert.ok(list()[0].includes(s), s);
    assert.ok(!list()[0].includes("Different settings") && list()[1].includes("Different settings") && list()[1].includes("<span>-</span>"));
    assert.match(t.part("#ds-size").innerHTML, /value="8192" selected>8,192 to 32,767 tokens</);
    assert.match(t.part("#ds-beside").innerHTML, /value="1" selected>Ran beside others</);
    assert.equal(t.part("#ds-charts").innerHTML.split("<figure>").length, 3);
    assert.match(t.part("#bh-say").innerHTML, /has not been measured/);
    t.part("#ds-size").onchange({ target: { value: "0" } });
    assert.match(t.part("#ds-charts").innerHTML, /No requests in this group yet/);
    assert.equal(t.part("#bh-runs").hidden, true);
    t.part("#ds-beside").onchange({ target: { value: "0" } });
    t.redraw();
    assert.equal(list().length, 1);
    assert.equal(t.part("#ds-charts").innerHTML.split("<figure>").length, 2, "no chart without a figure");
    // no verdict anywhere: no percentage, no warning colour
    const all = t.part("#ds-charts").innerHTML.replace(/(left|top|height):[^;"]+/g, "") + list().join("") + t.part("#bh-say").innerHTML;
    assert.ok(!/%|slower|--warn|--err|--accent/.test(all.replace(/width="100%"/g, "")), all);
  }

  // the button in the Stats tab opens the dialog for the model shown
  {
    const t = boot({ model: "M", saved: true, setup: "now", days: [day("2026-03-29")] }), app = web("app.js");
    const click = /^\$\("#p-stats"\)\.addEventListener\("click", .*$/m.exec(app)[0];
    assert.match(app, /<button type="button" class="[^"]*" data-k="speeds">\$\{esc\(BTI18N\.t\('dailySpeeds\.title'\)\)\}/);
    let on;
    Object.assign(t.ctx, { M: { engine: { model: "M" } }, $: s => (assert.equal(s, "#p-stats"), { addEventListener: (_, f) => { on = f; } }) });
    vm.runInContext(click, t.ctx);
    on({ target: { closest: () => null } });
    assert.equal(t.asked.length, 0);
    on({ target: { closest: s => s === '[data-k="speeds"]' } });
    await new Promise(setImmediate);
    assert.deepEqual(t.asked, ["api/speeds?model=M"]);
    assert.match(t.part("#bh-runs").innerHTML, /Mar 29, 2026/);
  }

  // nothing yet and nothing saved, in every language
  for (const code of ["ar", "en", "es", "fr", "hu", "it", "ko", "ru", "tr", "zh"]) {
    const t = boot({ model: "M", saved: false, setup: "now", days: [] }, code), s = lang(code);
    await t.S.open("");
    assert.deepEqual(t.asked, ["api/speeds"]);
    assert.ok(t.part("#bh-say").innerHTML.includes(s["dailySpeeds.memory"].replace(/'/g, "&#39;")), code);
    assert.deepEqual([t.part("#ds-pick").hidden, t.part("#ds-charts").hidden, t.part("#bh-runs").hidden], [true, true, true]);
    for (const [k, names] of Object.entries({ sizeUnder: ["to"], sizeBetween: ["from", "to"], sizeFrom: ["from"], range: ["range"], requests: ["n"], legend: ["days"] }))
      for (const n of names) assert.ok(s[`dailySpeeds.${k}`].includes(`{${n}}`), `${code} ${k}`);
  }
  console.log("test_web_daily_speeds: ok");
})().catch(e => { console.error(e); process.exit(1); });
