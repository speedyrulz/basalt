"use strict";
/* The API keys dialog (keys.js) against a stand-in server and page: the list, a new key shown once, what may close it, Revoke, and the
   lock screen's word to a named key (lock.js and the stream of topbar.js). */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const web = f => fs.readFileSync(path.join(__dirname, "../web/" + f), "utf8");
const dict = (() => { const c = { window: {} }; vm.runInNewContext(web("i18n-en.js"), c); return c.window.BASALT_LOCALES.en.strings; })();
const t = (k, p) => { assert.ok(k in dict, k); return dict[k].replace(/\{(\w+)\}/g, (m, x) => p && p[x] != null ? p[x] : m); };
const settle = async () => { for (let i = 0; i < 40; i++) await Promise.resolve(); };
const KEY = n => `basalt-secret-${n}`;

function boot({ keys = [], unavailable = null } = {}) {
  const els = {}, page = { focus: "", storage: [], asked: [], copies: [], answer: true, copyOk: true, selected: "", hold: null, refuse: null, sent: [], keydown: null, locked: false, lock: [] };
  const el = id => els[id] || (els[id] = {
    id, hidden: true, disabled: false, value: "", className: "", textContent: "", innerHTML: "", dataset: {}, elements: [], listeners: {},
    setAttribute() {}, append() {}, focus() { page.focus = id; }, addEventListener(type, fn) { this.listeners[type] = fn; },
    replaceChildren() { this.innerHTML = ""; if (id === "k-made") delete els["k-key"]; },
  });
  const dialog = Object.assign(el("keys-dlg"), { open: false, showModal() { this.open = true; }, close() { this.open = false; this.onclose(); } });
  const question = Object.assign(el("ask-dlg"), { open: false, close() { this.open = false; } });
  const server = { keys, unavailable, n: 0 };
  const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
  async function fetch(url, opts = {}) {
    page.sent.push([url, opts.body ? JSON.parse(opts.body) : null, opts.headers.Authorization]);
    const held = page.hold;
    if (held && url !== "api/keys") await held;
    if (page.refuse) { const r = page.refuse; page.refuse = null; if (r instanceof Error) throw r; return reply(...r); }
    if (url === "api/keys") {
      const now = reply(200, { keys: JSON.parse(JSON.stringify(server.keys)), unavailable: server.unavailable });
      if (held) await held;
      return now;
    }
    const body = JSON.parse(opts.body);
    if (url === "api/keys/create") {
      const k = { id: `key_${++server.n}`, name: body.name, created: 1700000000, revoked: null };
      server.keys.push({ ...k, usage: [] });
      return reply(200, { ...k, key: KEY(server.n) });
    }
    const k = server.keys.find(x => x.id === body.id);
    k.revoked = 1700086400;
    return reply(200, k);
  }
  const store = { getItem: () => null, setItem: (k, v) => page.storage.push([k, v]) };
  const ctx = {
    console, fetch, sessionStorage: store, localStorage: store, getSelection: () => ({ toString: () => page.selected, selectAllChildren(e) { page.selected = e.textContent; } }),
    document: { createElement: () => dialog, body: { append() {}, classList: { contains: c => c === "locked" && page.locked } }, querySelector: s => ({ focus() { page.focus = s === "#key" ? "lock" : "menu"; } }),
      addEventListener(type, fn, capture) { assert.ok(type === "keydown" && capture); page.keydown = fn; } },
    BTI18N: { t, apply() {}, onChange(fn) { page.onLang = fn; }, date: (ms, o) => new Date(ms).toISOString().slice(0, o.hour ? 16 : 10) },
    BTLock: { key: () => "admin", refusal: async r => r.status === 401 ? "lock.refused" : null, show(note) { page.lock.push(note); page.locked = true; } }, BTBar: { copy: async x => { page.copies.push(x); return page.copyOk; } },
    BTViews: { console: { confirm: async q => { page.asked.push(q); return page.answer; } } },
  };
  ctx.BTConsoleKit = { $: s => s === "#k-list details" ? null : s.startsWith("#r-") ? (els["k-list"].innerHTML.includes(`id="${s.slice(1)}"`) ? el(s.slice(1)) : null) : el(s.slice(1)),
    esc: s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"), html: (e, h) => { e.innerHTML = h; }, big: String, usd: v => `$${v}`, num: v => typeof v === "number" };
  vm.runInNewContext(web("keys.js") + "\nglobalThis.BTKeys = BTKeys;", ctx);
  const create = async name => { el("k-name").value = name; await el("k-form").onsubmit({ preventDefault() {} }); await settle(); };
  const revoke = async id => { el("k-list").onclick({ target: { closest: () => ({ dataset: { id } }) } }); await settle(); };
  // everything the page holds: the secret must be nowhere in it once it is gone
  const held = () => JSON.stringify(Object.values(els).map(e => [e.innerHTML, e.textContent, e.value])) + JSON.stringify(page.storage);
  // one press of Escape: whether the page kept it from the browser
  const escape = async (more = {}) => { let kept = 0; page.keydown({ key: "Escape", preventDefault() { kept++; }, stopPropagation() { kept++; }, ...more }); await settle(); return kept === 2; };
  return { ctx, el, els, page, server, dialog, question, escape, create, revoke, held, open: async () => { ctx.BTKeys.open(); await settle(); }, list: () => el("k-list").innerHTML };
}

process.exitCode = 1;                                          // a wait that never ends would leave without a word: only the end is a pass
(async () => {
  // the page loads the dialog and its looks
  for (const tag of ['<script defer src="web/keys.js"></script>', '<link rel="stylesheet" href="web/keys.css">']) assert.ok(web("index.html").includes(tag), tag);
  // the list: two keys with their own dates and use, newest first, a revoked one apart; names and models are text, never markup
  // the priority: what the form sends and goes back to, and what a key that has one says
  {
    const h = boot({ keys: [["a", 0], ["b", -1], ["c", 1], ["d", -5], ["e", undefined]].map(([x, priority]) => ({ id: `key_${x}`, name: x, created: 1, revoked: null, usage: [], priority })) });
    await h.open();
    const said = [...h.list().matchAll(/<li class="row">.*?<\/p>/g)].map(r => r[0].match(/Priority: \w+|priority -?\d+/)?.[0] ?? null);
    assert.deepEqual(said, [null, "priority -5", "Priority: Background", "Priority: Urgent", null]);
    h.el("k-prio").value = "-1";
    await h.create("phone");
    assert.deepEqual(h.page.sent[1][1], { name: "phone", priority: -1 });
    assert.equal(h.el("k-prio").value, "0", "the next key is a normal one again");
    h.el("k-prio").value = "1"; h.page.refuse = [409, { error: { message: "no" } }];
    await h.create("tablet");
    assert.equal(h.el("k-prio").value, "1", "a refused one stays to be tried again");
  }
  {
    const use = { model: "M<1>", requests: 3, prompt: 20, written: 5, cost_usd: 0.5, last: 1700090000 };
    const h = boot({ keys: [{ id: "key_a", name: "old", created: 1700000000, revoked: 1700086400, usage: [] },
      { id: "key_b", name: "<img src=x>", created: 1700000000, revoked: null, usage: [use, { ...use, model: "two", last: 1700200000, cost_usd: null }] },
      { id: "key_c", name: "phone", created: 1700000000, revoked: null, usage: [] }] });
    await h.open();
    const out = h.list();
    assert.ok(out.includes("&lt;img src=x&gt;") && out.includes("M&lt;1&gt;") && !out.includes("<img") && !out.includes("<1>"));
    assert.ok(out.indexOf("phone") < out.indexOf("&lt;img") && out.indexOf("&lt;img") < out.indexOf("<details>") && out.indexOf("<details>") < out.indexOf(">old<"));
    assert.ok(out.includes("3 requests") && out.includes("20 in · 5 out") && out.includes("$0.5") && out.includes("Last used 2023-11-17T05:46"), "the latest use of any model");
    assert.equal(out.split(dict["keys.noUse"]).length - 1, 2);
    assert.ok(out.includes("Revoked 2023-11-15") && !out.includes('data-id="key_a"'), "a revoked key has no Revoke");
    assert.deepEqual(h.page.sent, [["api/keys", null, "Bearer admin"]]);
    assert.equal(h.el("k-form").hidden, false);
  }
  // no server key, or no file: the reason in the page's language with its flag, no form, and the keys there are
  for (const [code, flag] of [["no_server_key", "--api-key"], ["no_keys_file", "--keys-file"]]) {
    const h = boot({ unavailable: { code, message: "x" }, keys: [{ id: "key_a", name: "old", created: 1, revoked: 2, usage: [] }] });
    await h.open();
    assert.ok(h.el("k-why").innerHTML.includes(`<code>${flag}</code>`) && !h.el("k-why").hidden && h.el("k-form").hidden, code);
    assert.ok(h.list().includes("old"));
  }
  // a new key is shown until Done, one after the other, and then it is nowhere
  {
    const h = boot();
    await h.open();
    assert.ok(h.list().includes(dict["keys.none"]));
    await h.create("  ");
    assert.deepEqual([h.el("k-msg").textContent, h.page.focus, h.page.sent.length], [dict["keys.needName"], "k-name", 1]);
    await h.create(" laptop ");
    assert.deepEqual(h.page.sent[1].slice(0, 2), ["api/keys/create", { name: "laptop", priority: 0 }]);
    assert.deepEqual([h.els["k-key"].textContent, h.page.focus, h.el("k-form").hidden, h.el("k-list").hidden], [KEY(1), "k-copy", true, true]);
    assert.ok(h.el("k-made").innerHTML.includes(dict["keys.once"]) && !h.el("k-made").innerHTML.includes(KEY(1)));
    // not copied yet: Done, Escape and a click beside the dialog ask first
    h.page.answer = false;
    await h.el("k-done").onclick();
    let kept = 0;
    h.dialog.oncancel({ preventDefault() { kept++; } }); await settle();
    h.dialog.onclick({ target: h.dialog }); await settle();
    assert.deepEqual([h.page.asked.length, h.page.asked[0].title, kept, h.dialog.open, h.els["k-key"].textContent], [3, "keys.leave", 1, true, KEY(1)]);
    // a copy the browser refuses selects the key; one made by hand counts
    h.page.copyOk = false;
    await h.el("k-copy").onclick();
    assert.deepEqual([h.page.selected, h.el("k-msg").textContent], [KEY(1), dict["keys.copyFailed"]]);
    h.el("k-made").listeners.copy();
    await h.el("k-done").onclick();
    assert.deepEqual([h.page.asked.length, h.page.focus, h.el("k-made").hidden, h.el("k-form").hidden], [3, "k-name", true, false]);
    assert.ok(!h.held().includes(KEY(1)) && h.list().includes("laptop"));
    // the same name again is refused here; another one is the second key
    await h.create("laptop");
    assert.equal(h.el("k-msg").textContent, dict["keys.taken"]);
    await h.create("phone");
    h.page.copyOk = true;
    await h.el("k-copy").onclick();
    assert.deepEqual([h.page.copies.at(-1), h.el("k-msg").textContent], [KEY(2), "Copied"]);
    await h.el("k-close").onclick();
    assert.deepEqual([h.dialog.open, h.page.asked.length, h.page.focus], [false, 3, "menu"]);
    assert.ok(!h.held().includes("basalt-secret") && !h.page.sent.some(x => x[0].includes("secret")));
    await h.open();
    assert.ok(!h.held().includes("basalt-secret") && h.list().includes("phone") && h.list().includes("laptop"));
  }
  // Escape never reaches the browser, however often it is pressed: a change on its way is waited for, and a key not copied asks each time
  {
    const h = boot();
    await h.open();
    h.page.answer = false;
    let go; h.page.hold = new Promise(r => { go = r; });
    h.el("k-name").value = "one"; h.el("k-form").onsubmit({ preventDefault() {} });
    for (let i = 0; i < 3; i++) assert.deepEqual([await h.escape(), h.dialog.open, h.page.asked.length], [true, true, 0]);
    go(); h.page.hold = null; await settle();
    assert.equal(h.els["k-key"].textContent, KEY(1), "and its key is shown");
    for (let i = 1; i < 4; i++) assert.deepEqual([await h.escape(), h.dialog.open, h.page.asked.length], [true, true, i]);
    h.question.open = true;
    assert.deepEqual([await h.escape(), h.page.asked.length], [false, 3], "the question's own Escape is the browser's: no");
    h.question.open = false;
    assert.equal(await h.escape({ key: "Enter" }) || await h.escape({ isComposing: true }), false);
    h.page.answer = true;
    await h.escape();
    assert.deepEqual([h.dialog.open, h.page.focus, h.held().includes("basalt-secret")], [false, "menu", false]);
    assert.equal(await h.escape(), false, "closed: the page's own Escape");
  }
  // a close the page can't refuse takes the key and its question along, and an answer that comes after is dropped
  {
    const h = boot();
    await h.open();
    await h.create("one");
    h.question.open = true;
    h.dialog.close();
    assert.deepEqual([h.question.open, h.held().includes("basalt-secret")], [false, false]);
    await h.open();
    let go; h.page.hold = new Promise(r => { go = r; });
    h.el("k-name").value = "two"; h.el("k-form").onsubmit({ preventDefault() {} });
    h.dialog.close();
    go(); h.page.hold = null; await settle();
    assert.ok(!h.held().includes("basalt-secret"));
  }
  // two reads of the list answered in reverse order: the later one stands, and the earlier one's error is not said
  for (const fails of [false, true]) {
    const h = boot({ keys: [{ id: "key_a", name: "old", created: 1, revoked: null, usage: [] }] });
    await h.open();
    let answer; const late = new Promise((done, no) => { answer = fails ? () => no(new Error("late")) : done; });
    const fetch = h.ctx.fetch;
    h.ctx.fetch = (url, opts) => { if (url === "api/keys") { h.page.hold = late; h.ctx.fetch = fetch; } const r = fetch(url, opts); h.page.hold = null; return r; };
    h.el("k-name").value = "new"; h.el("k-form").onsubmit({ preventDefault() {} }); await settle();
    await h.el("k-done").onclick();
    await h.revoke("key_a");
    assert.ok(!h.list().includes('data-id="key_a"') && h.list().includes("new"));
    answer(); await settle();
    assert.ok(!h.list().includes('data-id="key_a"') && h.list().includes("new"));
    assert.ok(h.el("k-msg").textContent.includes("is revoked"));
  }
  // the server asks for another key: the lock screen opens under the dialog, which says so in the page's language and hands it the focus
  {
    const h = boot(), no = [401, { error: { message: "missing or wrong API key" } }], fetch = h.ctx.fetch;
    await h.open();
    await h.create("one");
    h.ctx.fetch = (...a) => { h.page.refuse = no; return fetch(...a); };
    await h.el("k-copy").onclick();
    assert.equal(h.els["k-key"].textContent, KEY(1), "a new key stays on screen");
    await h.el("k-done").onclick();
    await h.create("two");
    assert.deepEqual([h.el("k-msg").textContent, h.el("k-msg").className, h.page.lock, h.dialog.open], [dict["monitor.serverNeedsApiKey"], "price-msg err", ["lock.refused", "lock.refused"], true]);
    await h.escape();
    assert.deepEqual([h.dialog.open, h.page.focus], [false, "lock"]);
  }
  // failures: the server's words, or the status; the list is read again, and nothing stays busy
  {
    const h = boot();
    await h.open();
    h.page.refuse = [409, { error: { message: "at most 256 keys can be active: revoke one first" } }];
    await h.create("x");
    assert.deepEqual([h.el("k-msg").textContent, h.el("k-msg").className, h.page.focus, h.el("k-made").hidden], ["at most 256 keys can be active: revoke one first", "price-msg err", "k-name", true]);
    assert.equal(h.el("k-name").value, "x", "the name stays to be changed");
    assert.equal(h.page.sent.at(-1)[0], "api/keys");
    h.page.refuse = [502, null];
    await h.create("x");
    assert.equal(h.el("k-msg").textContent, "Error 502");
    h.page.refuse = new TypeError("Failed to fetch");
    await h.create("x");
    assert.equal(h.el("k-msg").textContent, "Failed to fetch");
    const off = boot();
    off.page.refuse = [500, { error: { message: "broken" } }];
    await off.open();
    assert.deepEqual([off.el("k-msg").textContent, off.el("k-form").hidden, off.list()], ["broken", true, ""]);
  }
  // Revoke names the key and asks; only that one goes
  {
    const h = boot({ keys: ["a", "b"].map(x => ({ id: `key_${x}`, name: `name-${x}`, created: 1, revoked: null, usage: [] })) });
    await h.open();
    h.page.answer = false;
    await h.revoke("key_a");
    assert.deepEqual([h.page.sent.length, h.page.asked[0].title, h.page.asked[0].params.name], [1, "keys.revokeName", "\u2068name-a\u2069"]);
    h.page.answer = true; h.page.refuse = [500, { error: { message: "can't be written" } }];
    await h.revoke("key_a");
    assert.deepEqual([h.el("k-msg").textContent, h.page.focus, h.list().includes('data-id="key_a"')], ["can't be written", "r-key_a", true]);
    await h.revoke("key_a");
    assert.deepEqual(h.page.sent.at(-2).slice(0, 2), ["api/keys/revoke", { id: "key_a" }]);
    assert.ok(!h.list().includes('data-id="key_a"') && h.list().includes('data-id="key_b"'));
    assert.deepEqual([h.el("k-msg").className, h.page.focus], ["price-msg ok", "k-list"]);
  }
  // the lock screen: a named key reads that it can't open the console; another 403 is no key's fault
  {
    const shown = [], parts = {}, el = () => ({ classList: { add() {}, remove() {}, toggle() {} }, focus() {}, addEventListener() {}, contains: () => false, replaceChildren() {} });
    const host = Object.assign(el(), { querySelector: s => parts[s] || (parts[s] = el()) });
    let status = 403, body = { error: { code: "admin_key_required" } }, key = "named";
    const timers = [];
    const ctx = { console, AbortController, location: { host: "h" }, lockTerrain() {}, window: { addEventListener() {} }, BTI18N: { t, onChange() {} },
      document: { getElementById: () => host, body: el(), querySelector: () => null, addEventListener() {} }, setTimeout: f => timers.push(f), clearTimeout() {},
      sessionStorage: { getItem: () => key, setItem() {} },
      fetch: async () => { const r = { status, ok: false, body: null, json: async () => body }; return { ...r, clone: () => r }; } };
    vm.runInNewContext(web("lock.js") + web("topbar.js").replace('"use strict";', "") + "\nglobalThis.BTBar = BTBar; globalThis.BTLock = BTLock;", ctx);
    const show = ctx.BTLock.show; ctx.BTLock.show = note => { shown.push(note); show(note); };
    const connect = ctx.BTBar.follow(s => shown.push(s));
    await settle();
    assert.deepEqual(shown, ["keys.locked", null]);
    assert.ok(host.innerHTML.includes(dict["keys.locked"].replace("'", "&#39;")) && timers.length === 0, "said on the panel, and not tried again");
    for (const [code, said, k, note] of [[401, null, "named", "lock.refused"], [401, null, "", ""], [403, { error: {} }, "k", undefined], [403, null, "k", undefined], [503, null, "k", undefined]]) {
      status = code; body = said; key = k; shown.length = 0;
      await connect(); await settle();
      assert.deepEqual(shown, note === undefined ? [null] : [note, null], `${code} ${k}`);
    }
  }
  process.exitCode = 0;
  console.log("API keys dialog: passed");
})().catch(e => { console.error(e); process.exit(1); });
