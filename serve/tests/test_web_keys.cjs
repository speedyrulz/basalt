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
  const els = {}, page = { focus: "", storage: [], asked: [], copies: [], answer: true, copyOk: true, selected: "", hold: null, refuse: null, sent: [] };
  const el = id => els[id] || (els[id] = {
    id, hidden: true, disabled: false, value: "", className: "", textContent: "", innerHTML: "", dataset: {}, elements: [], listeners: {},
    setAttribute() {}, append() {}, focus() { page.focus = id; }, addEventListener(type, fn) { this.listeners[type] = fn; },
    replaceChildren() { this.innerHTML = ""; if (id === "k-made") delete els["k-key"]; },
  });
  const dialog = Object.assign(el("keys-dlg"), { open: false, showModal() { this.open = true; }, close() { this.open = false; this.onclose(); } });
  const server = { keys, unavailable, n: 0 };
  const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
  async function fetch(url, opts = {}) {
    page.sent.push([url, opts.body ? JSON.parse(opts.body) : null, opts.headers.Authorization]);
    if (page.hold) await page.hold;
    if (page.refuse) { const r = page.refuse; page.refuse = null; if (r instanceof Error) throw r; return reply(...r); }
    if (url === "api/keys") return reply(200, { keys: JSON.parse(JSON.stringify(server.keys)), unavailable: server.unavailable });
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
    document: { createElement: () => dialog, body: { append() {} }, querySelector: () => ({ focus() { page.focus = "menu"; } }) },
    BTI18N: { t, apply() {}, onChange(fn) { page.onLang = fn; }, date: (ms, o) => new Date(ms).toISOString().slice(0, o.hour ? 16 : 10) },
    BTLock: { key: () => "admin" }, BTBar: { copy: async x => { page.copies.push(x); return page.copyOk; } },
    BTViews: { console: { confirm: async q => { page.asked.push(q); return page.answer; } } },
  };
  ctx.BTConsoleKit = { $: s => s === "#k-list details" ? null : s.startsWith("#r-") ? (els["k-list"].innerHTML.includes(`id="${s.slice(1)}"`) ? el(s.slice(1)) : null) : el(s.slice(1)),
    esc: s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"), html: (e, h) => { e.innerHTML = h; }, big: String, usd: v => `$${v}`, num: v => typeof v === "number" };
  vm.runInNewContext(web("keys.js") + "\nglobalThis.BTKeys = BTKeys;", ctx);
  const create = async name => { el("k-name").value = name; await el("k-form").onsubmit({ preventDefault() {} }); await settle(); };
  const revoke = async id => { el("k-list").onclick({ target: { closest: () => ({ dataset: { id } }) } }); await settle(); };
  // everything the page holds: the secret must be nowhere in it once it is gone
  const held = () => JSON.stringify(Object.values(els).map(e => [e.innerHTML, e.textContent, e.value])) + JSON.stringify(page.storage);
  return { ctx, el, els, page, server, dialog, create, revoke, held, open: async () => { ctx.BTKeys.open(); await settle(); }, list: () => el("k-list").innerHTML };
}

(async () => {
  // the list: two keys with their own dates and use, newest first, a revoked one apart; names and models are text, never markup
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
    assert.deepEqual(h.page.sent[1].slice(0, 2), ["api/keys/create", { name: "laptop" }]);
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
  // Escape pressed twice closes whatever the page says: the key goes with it, and an answer that comes after is dropped
  {
    const h = boot();
    await h.open();
    await h.create("one");
    h.dialog.close();
    assert.ok(!h.held().includes("basalt-secret"));
    await h.open();
    let go; h.page.hold = new Promise(r => { go = r; });
    h.el("k-name").value = "two"; h.el("k-form").onsubmit({ preventDefault() {} });
    await h.el("k-close").onclick();
    assert.equal(h.dialog.open, true, "a change on its way is waited for");
    h.dialog.close();
    go(); h.page.hold = null; await settle();
    assert.ok(!h.held().includes("basalt-secret"));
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
  console.log("API keys dialog: passed");
})().catch(e => { console.error(e); process.exit(1); });
