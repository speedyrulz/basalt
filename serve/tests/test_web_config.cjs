"use strict";
const assert = require("node:assert/strict");
const { cfgPending, cfgReload, cfgFailed, CFG_OLD, cfgPaint, cfgDiff, cfgLines, cfgAdded, cfgField, cfgIn, cfgOut, cfgDraft, cfgHolds, cfgKeyAt } = require("../web/config.js");

// every line keeps its letters: the field lies over them
const plain = h => h.replace(/<[^>]+>/g, "").replace(/&quot;/g, '"').replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&#39;/g, "'").replace(/&amp;/g, "&");
for (const line of ['  "kv": "int8", // "a": 1 <b>', '"open', 'true, -1.5e3 tfn / x', '"a\\"b": [0, 1],', "\t}", "é // ü", "gpu0 'x' &amp;"]) assert.equal(plain(cfgPaint(line)), line);
assert.equal(cfgPaint('"kv": 1 // x'), '<b class="jk">&quot;kv&quot;</b>: <b class="jn">1</b> <b class="jc">// x</b>');
assert.match(cfgPaint('"http://x"'), /^<b class="js">/, "slashes in a text are no comment");
assert.ok(!cfgPaint('"<img>"').includes("<img"));

// numbers follow the new file; an old line has none
const rows = [[" ", "{"], ["-", "a"], ["+", "b"], ["+", "c"], [" ", "}"]];
assert.deepEqual([...cfgLines(rows).matchAll(/<i>(.*?)<\/i>/g)].map(m => m[1]), ["1  ", "-", "2 +", "3 +", "4  "]);
assert.deepEqual([...cfgAdded(rows)], [2, 3]);
assert.match(cfgLines([["-", "a"], ["+", "b"], ["?", "0"], ["-", "c"], ["?", "1"]], { pick: [["mine", "M"], ["theirs", "T"]] }), /data-a="mine">M<.*data-a="theirs">T<\/button><\/span><\/div><div class="cl rm">/);
assert.ok(!cfgLines([["?", "1"]], { pick: [["mine", "M"]] }), "one place is asked about at a time");
assert.match(cfgLines([[" ", "a"], ["+", "b"]], { bad: new Set([2]), done: new Set([1]) }), /class="cl ad done".*class="cl ad bad"/);

// the lines of a change: a comma that comes with the line below is none
assert.deepEqual(cfgDiff("a\nb\nc", "a\nx\nc"), [[" ", "a"], ["-", "b"], ["+", "x"], [" ", "c"]]);
assert.deepEqual(cfgDiff("{\n1 // n\n}", "{\n1, // n\n2\n}"), [[" ", "{"], [" ", "1, // n"], ["+", "2"], [" ", "}"]]);
assert.deepEqual(cfgDiff("a", "a,"), [["-", "a"], ["+", "a,"]]);
assert.deepEqual(cfgDiff("a\nb", "a\nb"), [[" ", "a"], [" ", "b"]]);

// an entry that goes or comes is drawn from its own opening line
const entry = x => `  {\n    "m": ${x}\n  }`, list = (...xs) => `[\n${xs.map(entry).join(",\n")}\n]`;
for (const [old, now, op] of [[list(1, 2, 3), list(1, 3), "-"], [list(1, 3), list(1, 2, 3), "+"], [list(1, 2), list(1), "-"], [list(1), list(1, 2), "+"]]) {
  const r = cfgDiff(old, now), run = r.filter(x => x[0] !== " ");
  assert.deepEqual(run.map(x => x[0] + x[1].replace(",", "")), [`${op}  {`, `${op}    "m": 2`, `${op}  }`]);
  assert.equal(r.filter(x => x[0] !== "-").map(x => x[1]).join("\n"), now);
}

// the field holds a mark for each old line; places in it and in the draft lead to each other
for (const [old, now] of [["a\nbb\nc", "a\nxyz\nc"], ["a\nb\nc", "c"], ["a\nb", "a"], ["", "x\n"], ["q\nw", ""]]) {
  const r = cfgDiff(old, now), field = cfgField(r);
  assert.equal(cfgDraft(field), now);
  for (let i = 0; i <= now.length; i++) assert.equal(cfgOut(field, cfgIn(r, i)), i, JSON.stringify([old, now, i]));
}
assert.equal(cfgDraft(`a\n${CFG_OLD}typed\nb`), "a\ntyped\nb");
assert.equal(cfgOut(`a\n${CFG_OLD}\nb`, 3), 2, "an old line stands for the start of the next");

// Salty's change put on an edit is in the saved text, or is not any more
{
  const mine = '{\n"a": 1,\n"b": 2\n}', both = '{\n"a": 1,\n"b": 3,\n"kv": 4\n}', r = cfgDiff(mine, both);
  assert.ok(cfgHolds(r, both, both) && cfgHolds(r, both, '{\n"a": 9,\n"kv": 4,\n"b": 3\n}'));
  for (const text of [mine, both.replace('"kv": 4', '"kv": 5'), both.replace("3", "2")]) assert.ok(!cfgHolds(r, both, text), text);
}

// which block a key is typed in
const at = s => cfgKeyAt(s.replace("|", ""), s.indexOf("|"));
assert.deepEqual(at('{ "server": {\n  "po|"'), { block: "server", word: "po" });
assert.deepEqual(at('{ "models": [ { "model": "a{" }, // {\n { "gpu|'), { block: "entry", word: "gpu" });
assert.deepEqual(at('{ "server": { "port": 1 }, "engine": {\n "kv": 1, "max|'), { block: "engine", word: "max" });
assert.equal(at('{ "engine": { "kv": "in|'), null); assert.equal(at('{ "ser|'), null);

// text on its ground is at least 4.5:1: line numbers and old lines on the field's, error text on the page's grounds
{
  const css = f => require("node:fs").readFileSync(require("node:path").join(__dirname, "../web", f), "utf8"), app = css("app.css"), cfg = css("config.css");
  const hex = v => { const m = /^var\((--[\w-]+)\)$/.exec(v); return m ? hex(new RegExp(`${m[1]}:\\s*([^;]+);`).exec(app)[1]) : v; };
  const light = v => [1, 3, 5].map(i => parseInt(hex(v).slice(i, i + 2), 16) / 255).map(x => x <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4)
    .reduce((a, x, i) => a + x * [.2126, .7152, .0722][i], 0);
  const ratio = (a, b) => { const [x, y] = [light(a), light(b)].sort((p, q) => q - p); return (x + .05) / (y + .05); };
  const field = /\.cl i \{[^}]*background: (#\w+)/.exec(cfg)[1];
  for (const rule of [/\.cl i \{[^}]*?[^-]color: ([^;]+);/, /\.cl\.rm span \{ color: ([^;]+);/]) assert.ok(ratio(rule.exec(cfg)[1], field) >= 4.5, String(rule));
  for (const ground of ["--bg", "--surface", "--basalt-800"]) assert.ok(ratio("var(--err)", `var(${ground})`) >= 4.5, ground);
}

// what waits for a reload or a restart: each model and the whole server, the settings by name; nothing for a file that can't be read
{
  const t = k => k, html = cfgPending({ reload: { "a<b>": ["kv", "spec"], B: ["<i>"] }, restart: ["port"], invalid: false }, t);
  assert.match(html, /^<dl><div><dt><bdi>a&lt;b&gt;<\/bdi><\/dt><dd><code>kv<\/code><code>spec<\/code><\/dd><\/div>.*<code>&lt;i&gt;<\/code>.*reload\.server<\/bdi><\/dt><dd><code>port<.*<p>reload\.how<\/p>$/);
  assert.ok(!cfgPending({ reload: { B: ["kv"] }, restart: [], invalid: false }, t).includes("reload.server"));
  assert.equal(cfgPending(null, t) + cfgPending({ reload: {}, restart: [], invalid: true }, t), "");
  assert.ok(!html.includes("<button"), "a browser that may not reload has no button");
  // a button for each model; the one that waits for its replies can be cancelled, and no other starts meanwhile
  const two = { reload: { "a<b>": ["kv"], B: ["kv"] }, restart: ["port"], invalid: false }, buttons = job => [...cfgPending(two, (k, p) => k + (p ? p.name : ""), job).matchAll(/data-a="(\w+)" data-m="([^"]+)" aria-label="([^"]+)"( aria-disabled)?/g)].map(m => m.slice(1, 5).join("|"));
  assert.deepEqual(buttons({ running: false }), ["reload|a&lt;b&gt;|reload.modela&lt;b&gt;|", "reload|B|reload.modelB|"]);
  for (const phase of ["checking", "waiting"]) assert.deepEqual(buttons({ running: true, model: "B", phase }), ["reload|a&lt;b&gt;|reload.modela&lt;b&gt;| aria-disabled", "cancel|B|reload.stopB|"]);
  assert.deepEqual(buttons({ running: true, model: "B", phase: "loading" }), ["reload|a&lt;b&gt;|reload.modela&lt;b&gt;| aria-disabled", "reload|B|reload.modelB| aria-disabled"]);
  const words = (phase, more) => cfgReload({ model: "M", phase, ...more }, (k, p) => `${k} ${p.name} ${p.n}`);
  assert.deepEqual([words("waiting", { requests: 2 }), words("done", { loaded: true })[1], words("done", { loaded: false })[1], words("failed")[0]],
    [["busy", "reload.waiting M 2"], "reload.done M undefined", "reload.next M undefined", "bad"]);
  const failed = cfgFailed({ model: "M", error: "<x>", restored: true }, true, t);
  assert.match(failed, /&lt;x&gt;.*reload\.kept reload\.warn.*data-a="back"/);
  assert.match(cfgFailed({ model: "M", error: "x", restored: false }, false, t), /reload\.down reload\.warn<\/p><\/div>$/);
}

// The bar: an arrow while something waits, and the settings on the row of the model that runs with older ones, not on its adapter's.
{
  const fs = require("node:fs"), bar = { innerHTML: "", addEventListener(type, fn) { this[type] = fn; }, querySelector: () => null, contains: () => false };
  const ctx = { document: { addEventListener() {}, querySelectorAll: () => [], activeElement: null }, location: { host: "h" }, CSS: { escape: x => x }, sessionStorage: { getItem: () => null }, addEventListener() {}, setTimeout() {}, clearTimeout() {},
    BTI18N: { t: (k, p) => k + (p ? JSON.stringify(p) : " {names}"), onChange() {}, names: {}, lang: "en" }, BTLock: { key: () => "" }, BTBuddy: { hidden: () => false } };
  require("node:vm").runInNewContext(fs.readFileSync(require.resolve("../web/topbar.js"), "utf8") + "\nglobalThis.BTBar = BTBar;", ctx);
  const state = { live: { state: "idle", slots: {} }, engine: {}, models: [{ id: "A", status: { value: "loaded" } }, { id: "T", parent: "A", status: { value: "loaded" } }, { id: "B", status: { value: "unloaded" } }] };
  ctx.BTBar.init(bar, "console");
  ctx.BTBar.update(state);
  bar.click({ target: { closest: () => ({ dataset: { dd: "model" }, getAttribute: () => null }) } });
  assert.ok(!/data-k="restart"|reload\./.test(bar.innerHTML));
  ctx.BTBar.update({ ...state, config_changes: { reload: { B: ["<kv>", "spec"], T: ["x"] }, restart: [], invalid: false } });
  assert.match(bar.innerHTML, /data-k="restart"[^>]*title="topbar\.restart /);
  assert.equal(bar.innerHTML.match(/class="old"/g).length, 1, bar.innerHTML);
  assert.match(bar.innerHTML, /aria-label="B, [^"]*reload\.row[^"]*&lt;kv&gt;, spec[^"]*".*<span class="old">reload\.row <code>&lt;kv&gt;<\/code>, <code>spec<\/code></);
  ctx.BTBar.update({ ...state, config_changes: { reload: {}, restart: [], invalid: true } });
  assert.match(bar.innerHTML, /data-k="restart"[^>]*title="reload\.invalid /);
  ctx.BTBar.update(state);
  assert.ok(!/data-k="restart"|reload\./.test(bar.innerHTML), "the file was changed back");
  ctx.BTBar.update({ ...state, models: [{ id: "constructor", status: { value: "loaded" } }], config_changes: { reload: {}, restart: ["port"], invalid: false } });
  assert.ok(bar.innerHTML.includes('data-id="constructor"') && !bar.innerHTML.includes('class="old"'), "a name every object has");
}

// Drive the dialog with a local copy of the file. Its old lines belong to the display only.
(async () => {
  const vm = require("node:vm"), fs = require("node:fs");
  const el = () => ({
    style: { setProperty() {} }, classList: { toggle() {}, add() {}, remove() {} },
    addEventListener(k, fn) { this[k] = fn; }, setAttribute() {}, focus() { document.activeElement = this; },
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
  });
  const field = el(), nodes = { textarea: field, ".cem": el(), ".cec": el(), ".cel": el(), ".ceh": el(), ".csv": el(), ".cst": el(), ".cpd": el() };
  const pane = { ...el(), querySelector: s => nodes[s] }, host = { ...el(), firstElementChild: pane }, main = {};
  const document = { ...el(), body: { ...el(), append() {} }, createElement: () => host, querySelectorAll: () => [main], querySelector: () => null };
  const original = '{\n  "engine": {\n    "kv": "fp16"\n  }\n}', edit = original.replace("fp16", "int8");
  const file = { file: "/models/config.json", text: original, revision: "v1", why: "", keys: { engine: ["kv", "kv_cache"] } };
  const calls = [], applied = [];
  let poll = null, offline = false, problems = [], discard = false, card = null, saves = 0, waits = { reload: { A: ["kv"] }, restart: [], invalid: false };
  const ctx = { document, innerWidth: 1200, addEventListener() {}, setTimeout() {}, clearTimeout() {}, setInterval(fn) { poll = fn; }, clearInterval() {},
    matchMedia: () => ({ matches: false, addEventListener() {} }), BTI18N: { t: k => k, onChange() {} },
    BTViews: { console: { confirm: () => discard } },
    BTChat: { auth: () => ({}), card: () => card, change: p => ({ changes: p.changes }), apply: m => applied.push(m) },
    fetch: async (url, opts) => {
      const body = JSON.parse(opts.body);
      calls.push([url, body]);
      if (url === "api/config/save") { file.text = body.text; file.revision = `v${++saves + 1}`; file.changes = waits; }
      if (url === "api/config/reload") { file.reload = { model: body.model, phase: body.cancel ? "cancelled" : "waiting", requests: 1, revision: body.revision }; return { ok: true, json: async () => file.reload }; }
      if (offline && url === "api/config/read") throw new Error("offline");
      const result = url === "api/config/check" ? { revision: file.revision, problems, text: body.target ? original : body.text } : body.revision === file.revision ? { revision: file.revision, changes: file.changes, previous: file.previous, reload: file.reload } : body.previous ? { text: original } : { ...file };
      return { ok: true, json: async () => result };
    },
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../web/config.js"), "utf8") + "\nglobalThis.BTConfig = BTConfig;", ctx);
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const key = (key, extra) => field.keydown({ key, target: field, preventDefault() {}, ...extra });
  const type = (value, at = value.length) => {
    field.focus(); field.value = value; field.setSelectionRange(at, at); field.input({});
  };
  const click = (a, n) => pane.click({ target: { closest: () => ({ dataset: { a, n }, getAttribute: () => null }) } });
  ctx.BTConfig.open(); await settle();
  assert.deepEqual(calls, [["api/config/read", { revision: null }]]);
  assert.ok(main.inert && !field.hidden && !host.hidden);
  assert.equal(field.value, original);

  // Completing a key in place keeps its colon and value. Undo and redo step through just that change.
  const partial = original.replace('"kv"', '"k"');
  type(partial, partial.indexOf('"k"') + 2);
  assert.ok(!nodes[".cem"].hidden);
  key("ArrowDown"); key("Tab");
  assert.equal(cfgDraft(field.value), original.replace('"kv"', '"kv_cache"'));
  key("z", { ctrlKey: true }); assert.equal(cfgDraft(field.value), partial);
  key("y", { ctrlKey: true }); assert.equal(cfgDraft(field.value), original.replace('"kv"', '"kv_cache"'));

  type(edit);
  assert.ok(field.value.includes(CFG_OLD));
  field.setSelectionRange(0, field.value.length);
  const copied = [];
  field.copy({ target: field, type: "copy", preventDefault() {}, clipboardData: { setData: (...args) => copied.push(args) } });
  assert.deepEqual(copied, [["text/plain", edit]]);
  click("close"); await settle();
  assert.ok(!host.hidden && main.inert, "keep editing after cancelling discard");

  problems = [{ message: "Check the cache type", line: 3 }];
  await key("s", { ctrlKey: true });
  assert.deepEqual(calls.at(-1), ["api/config/check", { text: edit }]);
  assert.match(nodes[".csv"].innerHTML, /aria-disabled="true"/);
  click("go", 3);
  assert.equal(field.value.slice(field.selectionStart, field.selectionEnd), '    "kv": "int8"');
  problems = [];
  await key("s", { ctrlKey: true });
  assert.deepEqual(calls.slice(1), [
    ["api/config/check", { text: edit }], ["api/config/check", { text: edit }],
    ["api/config/save", { text: edit, revision: "v1" }], ["api/config/read", { revision: null }],
  ]);
  assert.equal(field.value, edit);
  assert.match(nodes[".cst"].innerHTML, /cfg.saved/);
  assert.ok(!nodes[".cpd"].hidden && nodes[".cpd"].innerHTML.includes("<code>kv</code>"), "what the save leaves for a restart");

  // The server returns a preview for a chat change. Save is delegated to the card.
  card = { card: { state: "open", p: { target: "engine", changes: { kv: "fp16" } } } };
  await ctx.BTConfig.cards();
  assert.deepEqual(calls.at(-1), ["api/config/check", { target: "engine", changes: { kv: "fp16" } }]);
  assert.ok(field.hidden && nodes[".cel"].innerHTML.includes("fp16"));
  click("save"); assert.deepEqual(applied, [card]);
  click("close"); assert.ok(host.hidden && !main.inert);
  card = null;
  ctx.BTConfig.open(); await settle();
  type(original); discard = true; click("close"); await settle();
  assert.ok(host.hidden && !main.inert);
  assert.equal(calls.filter(([url]) => url === "api/config/save").length, 1, "discard leaves the file alone");

  // A save the running server already agrees with, or one the command line wins over, asks for no restart.
  waits = null;
  ctx.BTConfig.open(); await settle();
  assert.match(nodes[".cst"].innerHTML, /chat.cfgRestart/);
  type(original);
  assert.ok(nodes[".cpd"].hidden, "an edit has the room");
  await key("s", { ctrlKey: true });
  assert.match(nodes[".cst"].innerHTML, /reload.same/);
  assert.ok(nodes[".cpd"].hidden);

  // The note is about the file as it was saved: it stays while that is so, and goes when the disk says otherwise.
  const says = word => assert.match(nodes[".cst"].innerHTML, word);
  await poll(); says(/reload.same/);
  file.changes = { reload: {}, restart: ["port"], invalid: false };
  await poll(); says(/reload.restart/);
  file.changes = null;
  type(edit); await key("s", { ctrlKey: true }); says(/reload.same/);
  Object.assign(file, { text: "{", revision: "disk", changes: { reload: {}, restart: [], invalid: true } });
  await poll(); says(/reload.invalid/);
  assert.equal(field.value, "{");

  // A save whose answer can't be read says nothing about the running server.
  waits = { reload: { A: ["kv"] }, restart: [], invalid: false };
  file.changes = null;
  await poll(); type(original); offline = true;
  await key("s", { ctrlKey: true }); says(/cfg.saved/);
  offline = false;
  await poll(); says(/chat.cfgRestart/);
  assert.ok(!nodes[".cpd"].hidden);

  // Reload: started for the file on screen, followed to its end, cancelled, and after a failure the way back is an unsaved edit.
  const press = (a, m) => pane.click({ target: { closest: () => ({ dataset: { a, m }, getAttribute: () => null }) } });
  type(edit); waits = { reload: { A: ["kv"] }, restart: [], invalid: false }; await key("s", { ctrlKey: true });
  press("reload", "A"); await settle(); await settle();
  assert.deepEqual(calls.find(([url]) => url === "api/config/reload")[1], { model: "A", revision: file.revision });
  says(/reload.waiting/); assert.match(nodes[".cpd"].innerHTML, /data-a="cancel" data-m="A"/);
  press("cancel", "A"); await settle(); await settle(); says(/reload.cancelled/);
  press("reload", "A"); await settle(); await settle();
  file.reload = { ...file.reload, phase: "done", loaded: true }; file.changes = null;
  await poll(); says(/reload.done/); assert.ok(nodes[".cpd"].hidden);
  file.changes = waits; await poll(); press("reload", "A"); await settle(); await settle();
  file.reload = { ...file.reload, phase: "failed", error: "no room", restored: true }; file.previous = true;
  await poll(); says(/reload.failed/); assert.match(nodes[".cpd"].innerHTML, /no room.*data-a="back"/);
  press("back"); await settle();
  assert.equal(cfgDraft(field.value), original); says(/cfg.unsaved/);
  await key("s", { ctrlKey: true }); says(/cfg.saved/);
  await poll(); assert.ok(!nodes[".cpd"].innerHTML.includes("no room"), "it was about the file before");
  file.reload = null;
  click("close");
  file.changes = { reload: {}, restart: [], invalid: true };
  ctx.BTConfig.open(); await settle();
  assert.match(nodes[".cst"].innerHTML, /reload.invalid/);
  assert.ok(nodes[".cpd"].hidden);
  console.log("ok");
})().catch(e => { console.error(e); process.exit(1); });
