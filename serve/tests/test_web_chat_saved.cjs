// serve/tests/test_web_chat_saved.cjs - saved chats (chat-saved.js) for test_web_chat.cjs: what is stored, the Markdown, two tabs on one
// chat, deletion, and a store that is blocked, full, damaged or newer, on a small IndexedDB kept in memory.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const { clean, titleOf, markdown, FLAG, PANEL } = require("../web/chat-saved.js");
const marked = require("../web/marked.js");

const settle = async () => { for (let i = 0; i < 80; i++) await new Promise(r => setImmediate(r)); };
const user = (content, more) => ({ role: "user", content, ...more }), bot = (content, more) => ({ role: "assistant", content, ...more });
const plain = x => JSON.parse(JSON.stringify(x));

// one browser profile: what every tab of it shares. `fail`: { open, put } make that step end with the error of the name given
function profile() {
  const data = { chats: new Map(), bodies: new Map() }, flags = new Map(), fail = {}, conns = [];
  const error = name => Object.assign(new Error(`${name} here`), { name });
  let made = false, queue = Promise.resolve();
  const indexedDB = { open(name, version) {
  assert.deepEqual([name, version], ["basalt-chats", 1]);
    const r = {};
    setImmediate(() => {
      if (fail.open) { r.error = error(fail.open); return r.onerror(); }
      const stores = [];
      r.result = { createObjectStore: (s, o) => { assert.equal(o.keyPath, "id"); stores.push(s); }, close() { this.closed = true; }, transaction };
      conns.push(r.result);
      if (!made) { r.onupgradeneeded(); made = true; assert.deepEqual(stores, ["chats", "bodies"]); }
      r.onsuccess();
    });
    return r;
  } };
  // one transaction at a time, its requests in order; a failed one leaves nothing behind
  function transaction(_, mode) {
    const x = { error: null }, todo = [], was = Object.fromEntries(Object.entries(data).map(([k, m]) => [k, new Map(m)]));
    const ask = run => { const r = {}; todo.push(() => { r.result = run(); if (r.onsuccess) r.onsuccess(); }); return r; };
    x.objectStore = s => ({
      get: id => ask(() => structuredClone(data[s].get(id))), getAll: () => ask(() => structuredClone([...data[s].values()])),
      put: v => { assert.equal(mode, "readwrite"); const c = structuredClone(v); return ask(() => { if (fail.put) throw error(fail.put); data[s].set(c.id, c); }); },
      delete: id => ask(() => { data[s].delete(id); }), clear: () => ask(() => data[s].clear()),
      openCursor() {
        const keys = [...data[s].keys()], r = {};
        const step = () => { const k = keys.shift(); r.result = k === undefined ? null : { key: k, value: structuredClone(data[s].get(k)), continue: () => todo.push(step) }; r.onsuccess(); };
        todo.push(step); return r;
      },
    });
    queue = queue.then(async () => {
      await new Promise(r => setImmediate(r));
      try { while (todo.length) todo.shift()(); } catch (e) { for (const k in data) { data[k].clear(); was[k].forEach((v, i) => data[k].set(i, v)); } x.error = e; return x.onabort(); }
      x.oncomplete();
    });
    return x;
  }
  const localStorage = { getItem: k => flags.get(k) ?? null, setItem(k, v) { flags.set(k, v); }, removeItem(k) { flags.delete(k); } };
  return { data, flags, fail, conns, browser: { indexedDB, localStorage, crypto: globalThis.crypto }, titles: () => [...data.chats.values()].map(c => c.title) };
}

module.exports = async function runSaved(bootChat) {
  // what is kept: words, names of pictures, thinking, how a reply ended. No tool call, result, card, or anything a record brings along
  {
    const secret = "--api-key hunter2", tool = [{ id: "c", type: "function", function: { name: "live_state", arguments: secret } }];
    const msgs = [user("hi", { wopen: true, images: [{ name: "a.png", url: "data:image/png;base64,AAAA" }, { name: "b.png", removed: true }] }),
      bot("", { reasoning: secret, tool_calls: tool }), { role: "tool", tool_call_id: "c", content: secret, card: { p: secret } }, bot("Looking.", { reasoning: secret, tool_calls: tool }),
      bot("done", { reasoning: "why", stats: { tokens: 3, rate: "<b>", x: 1 }, reads: true, open: true, card: secret, extra: secret }), bot("", { stopped: true }), bot("x", { cut: "chat.cutLength", error: "e" }), bot("y", { cut: secret })];
    const kept = clean(msgs);
  assert.deepEqual(kept, [user("hi", { images: [{ name: "a.png" }, { name: "b.png", removed: true }] }), bot("Looking."), bot("done", { reasoning: "why", stats: { tokens: 3 } }),
      bot("", { stopped: true }), bot("x", { error: "e", cut: "chat.cutLength" }), bot("y")]);
  assert.deepEqual(clean(kept), kept, "read back as written");
    for (const bad of [null, {}, "x", [null], [7], [{ role: "system", content: "x" }], [{ role: "user" }], [user({})], [user("x", { images: "no" })], [user("x", { images: [{}] })]]) assert.equal(clean(bad), null, JSON.stringify(bad));
  }

  // the title: one line, no marks that turn the text, cut between characters
  assert.equal(titleOf([user("\n  first line \r\nsecond")]), "first line");
  assert.equal(titleOf([user("---\n```js\nlet a\n```")]), "let a"); assert.equal(titleOf([user("?!\n...")]), "?!");
  assert.equal(titleOf([user("a\u202eb\u0000c")]), "a b c");
  assert.equal(titleOf([user("", { images: [{ name: "cat.png" }] })]), "cat.png");
  assert.equal(titleOf([user("\u{1F600}".repeat(200))]), "\u{1F600}".repeat(80) + "...");

  // Markdown: whatever a message, a title or a model's name holds, a reader gets code blocks with exactly that text and no HTML
  {
    const t = k => ({ "roles.user": "User", "roles.assistant": "Assistant", "chat.thinking": "Thinking", "saved.answer": "Answer", "chat.stopped": "Stopped" }[k] || k);
    const nasty = ["```\n<script>alert(1)</script>\n```", "`````` html\n<img src=x onerror=alert(1)>", "~~~\n</code></pre><b>", "a\r```\r\n# not a heading\n</div>", "    ```", "`".repeat(50), "ends with `", "\n\n[x](javascript:alert(1))\n\n", "<!--", "&lt;"];
    for (const n of nasty) {
      const text = markdown({ title: `${n.split(/[\r\n]/)[0]} <img src=x> [a](http://x) *b* ![c](http://y) &copy;`, model: "<b>m</b>" }, [user(n, { images: [{ name: "<i>.png" }] }), bot(n, { reasoning: n, error: n, stopped: true })], t, "1 < 2");
      const tokens = marked.lexer(text), code = tokens.filter(x => x.type === "code"), lf = n.replace(/\r\n?/g, "\n");
    assert.deepEqual(code.map(c => c.text.trimEnd()), [`[image omitted: not kept after a reload of the page]\n${lf}`, lf, lf, lf].map(x => x.trimEnd()), JSON.stringify(n));
    assert.deepEqual(tokens.filter(x => x.type === "heading").slice(1).map(x => x.text), ["User", "Assistant", "Thinking", "Answer"], "no heading of its own");
      const html = marked.parse(text).replace(/<\/?(h[1-3]|p|pre|code)( class="language-text")?>/g, "");
    assert.ok(!/</.test(html), html);
    }
  }

  // a tab of the profile `p`; `limit`: the characters its own store takes in one value
  const boot = (p, { reply = "fine", session, limit = Infinity } = {}) => {
    const sent = [], enc = new TextEncoder(), own = new Map(session || []);
    let hold = null;
    const h = bootChat({ browser: p.browser, sessionStorage: { getItem: k => own.get(k) ?? null, setItem(k, v) { if (v.length > limit) throw Object.assign(new Error("full"), { name: "QuotaExceededError" }); own.set(k, v); } }, onFetch: async (url, o) => {
      if (!o || o.method !== "POST") return { ok: true, status: 200, json: async () => ({ results: [] }) };
      sent.push(JSON.parse(o.body).messages);
      const chunks = [`data: ${JSON.stringify({ choices: [{ delta: { content: reply } }] })}\n\n`, `data: ${JSON.stringify({ choices: [{ delta: {}, finish_reason: "stop" }] })}\n\n`];
      return { ok: true, status: 200, body: { getReader: () => ({ read: () => new Promise((ok, no) => {
        const next = () => ok(chunks.length ? { value: enc.encode(chunks.shift()), done: false } : { done: true });
        o.signal.addEventListener("abort", () => no(Object.assign(new Error("stop"), { name: "AbortError" })));
        if (h.slow && chunks.length < 2) hold = next; else next();
      }) }) } };
    } });
    const q = s => h.aside.querySelector(s), box = q(".svd"), rows = q(".svl"), doc = h.ctx.document;
    rows.querySelectorAll = () => [];
    const press = async (k, i) => { const b = { dataset: { sv: k, i }, closest: () => b }; box.dispatch("click", { target: b }); await settle(); };
    h.ctx.BTChat.toggle(); h.flushRaf();
    return Object.assign(h, { sent, own, rows, box, press, doc, line: q(".svm"), hint: q(".svh"), note: q(".cno"), ask: q(".svq"), keep: q('[data-sv="keep"]'), all: q('[data-sv="all"]'), field: q(".svd input"), foot: q(".svf"),
      row: title => rows.innerHTML.split("</li>").findIndex(x => x.includes(title)), go: () => hold(), list: async () => { h.click(["data-saved"]); await settle(); return rows.innerHTML; }, state: () => h.ctx.BTChat.state(), at: () => plain(h.ctx.BTChat.state().saved),
      say: async text => { h.ta.value = text; h.click(["data-send"]); await settle(); h.flushRaf(); },
      escape: () => { let held = false; h.doc.querySelector = () => null; h.doc.keydown({ key: "Escape", preventDefault() { held = true; } }); return held; },
      search: async words => { h.field.value = words; h.field.dispatch("input"); for (const [id, x] of [...h.timers]) if (x.ms === 150) { h.timers.delete(id); x.fn(); } await settle(); return rows.innerHTML; } });
  };

  // off until it is turned on, which saves the chat on screen; then each message and reply; a reload goes on at the same record
  {
    const p = profile(), h = boot(p);
    await h.say("before");
  assert.deepEqual([p.data.chats.size, p.flags.size], [0, 0]);
  assert.match(await h.list(), /No saved chats yet\./);
  assert.ok(h.box.focused && h.field.hidden && h.foot.hidden && h.aside.classList.contains("svon"));
  assert.equal(h.keep.getAttribute("aria-checked"), "false");
    await h.press("keep");
  assert.equal(h.keep.getAttribute("aria-checked"), "true");
  assert.match(h.rows.innerHTML, /<li class="on"><button [^>]*data-sv="open"[^>]*aria-current="true".*<span class="svt" dir="auto">before<\/span>/);
    await h.say("after <b>");
    const [c] = p.data.chats.values();
  assert.deepEqual([c.title, c.model, c.rev, p.data.bodies.get(c.id).msgs.map(m => m.content)], ["before", "qwen", 3, ["before", "fine", "after <b>", "fine"]]);
  assert.ok(c.created <= c.updated);
    const again = boot(p, { session: h.own });
    await again.say("third");
  assert.deepEqual([p.data.chats.size, p.data.chats.get(c.id).rev], [1, 5]);
    await again.click(["data-new"]); await again.say("other");
  assert.deepEqual(p.titles(), ["before", "other"]);
  }

  // open, search, Escape; the opened chat goes on at its record, also for the model
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p);
    await h.say("apples and <Pears>"); h.click(["data-new"]); await h.say("bananas");
    p.data.chats.values().next().value.updated -= 1000;
    let html = await h.list();
  assert.ok(html.indexOf("bananas") < html.indexOf("apples") && html.includes("&lt;Pears&gt;") && !html.includes("<Pears>"), "the newest first, as text");
    html = await h.search("PEARS");
  assert.ok(html.includes("apples") && !html.includes("bananas"));
  assert.ok(h.foot.hidden, "no Delete all beside results");
  assert.match(await h.search("plums"), /No saved chat contains this\./);
  assert.ok(h.escape() && h.field.value === "" && h.ctx.BTChat.isOpen()); await settle();
  assert.ok(h.rows.innerHTML.includes("bananas") && !h.foot.hidden, "Escape empties the search");
    await h.press("open", 1);
  assert.ok(!h.aside.classList.contains("svon") && h.ta.focused);
    await h.say("more");
  assert.deepEqual(h.sent.at(-1).map(m => m.content), ["apples and <Pears>", "fine", "more"]);
  assert.equal(p.data.chats.size, 2);
    await h.list(); assert.ok(h.escape() && h.ctx.BTChat.isOpen() && !h.aside.classList.contains("svon"), "Escape shuts the list, then the drawer");
  assert.ok(!h.escape() && !h.ctx.BTChat.isOpen());
  }

  // one chat in two tabs: the later one becomes a chat of its own, says so, and both go on apart
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const a = boot(p); await a.say("start");
    const b = boot(p, { session: a.own });
    await a.say("from a"); await b.say("from b");
  assert.deepEqual([...p.data.bodies.values()].map(x => x.msgs.at(-2).content), ["from a", "from b"]);
  assert.match(b.note.textContent, /also went on in another tab/); assert.equal(a.note.textContent, "");
    await b.say("b2"); await a.say("a2");
  assert.deepEqual([p.data.chats.size, b.note.textContent], [2, ""]);
  }

  // deleting: two presses; what is deleted does not come back, from this tab or another; turning it on again starts anew
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const a = boot(p); await a.say("one"); const b = boot(p, { session: a.own });
    a.click(["data-new"]); await a.say("two"); await a.list();
    const i = /one/.exec(a.rows.innerHTML.split("</li>")[0]) ? 0 : 1;
    await a.press("del", i);
  assert.equal(p.data.chats.size, 2); assert.equal(a.hint.textContent, "Press again to delete: \u2068one\u2069");
  assert.ok(a.rows.innerHTML.includes("armed") && a.rows.innerHTML.includes(">Press again to delete<") && a.line.textContent === "", "said in the row, so that nothing moves");
    for (const [id, x] of [...a.timers]) if (x.ms === 4000) { a.timers.delete(id); x.fn(); }
  assert.deepEqual([a.hint.textContent, a.rows.innerHTML.includes("armed")], ["", false], "forgotten after a while");
    await a.press("del", i); await a.press("del", 1 - i); assert.equal(p.data.chats.size, 2, "a press on another row starts over");
    await a.press("del", i); await a.press("del", i);
  assert.deepEqual([p.titles(), p.data.bodies.size], [["two"], 1]);
    await b.say("still here");
  assert.deepEqual(p.titles(), ["two"]); assert.match(b.note.textContent, /was deleted from the saved chats/);
    await a.press("all"); assert.deepEqual([p.data.chats.size, a.all.textContent], [1, "Press again to delete all"]);
    await a.press("all"); assert.deepEqual([p.data.chats.size, p.data.bodies.size], [0, 0]);
    await b.list(); await b.press("keep"); await b.press("keep"); await settle();
  assert.deepEqual([p.titles(), b.note.textContent], [["one"], ""]);
  }

  // turning it off: saving stops at once, and what is stored goes or stays as answered. Another tab obeys too
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p), other = boot(p); await h.say("kept"); await h.list();
  assert.ok(h.foot.hidden === false);
    await h.press("keep");
  assert.deepEqual([h.ask.hidden, p.data.chats.size, p.flags.size], [false, 1, 0]);
    await h.press("leave"); assert.deepEqual([h.ask.hidden, p.data.chats.size], [true, 1]);
    await h.say("unsaved"); await other.say("unsaved too");
  assert.equal([...p.data.bodies.values()][0].msgs.length, 2);
    await h.press("keep"); await h.press("keep"); await h.press("wipe");
  assert.deepEqual([p.data.chats.size, p.data.bodies.size, h.ask.hidden], [0, 0, true]);
  assert.match(h.rows.innerHTML, /No saved chats yet\./);
  }

  // a reply under way: New chat ends it in its own record; opening the chat on screen leaves it alone
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); h.slow = true;
    await h.say("long");
    await h.list(); await h.press("open", 0);
  assert.ok(!h.aside.classList.contains("svon")); h.slow = false; h.go(); await settle();
  assert.deepEqual([...p.data.bodies.values()][0].msgs.map(m => [m.content, !!m.stopped]), [["long", false], ["fine", false]]);
    h.slow = true; await h.say("longer"); h.click(["data-new"]); await settle();
  assert.deepEqual([p.data.chats.size, [...p.data.bodies.values()][0].msgs.at(-1).stopped, h.state().msgs.length, h.at().id], [1, true, 0, undefined]);
  }

  // a full store: what was saved stays, the chat goes on and says so, and is saved whole once there is room
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); await h.say("one"); p.fail.put = "QuotaExceededError"; await h.say("two");
  assert.match(h.note.textContent, /^The browser's storage is full/);
  assert.equal([...p.data.bodies.values()][0].msgs.length, 2);
    delete p.fail.put; await h.say("three");
  assert.deepEqual([h.note.textContent, p.data.chats.size, [...p.data.bodies.values()][0].msgs.length], ["", 1, 6]);
  }

  // over what the tab keeps: its copy stays at what fitted, and says so, unless the chat is among the saved ones. Then the tab keeps its place
  // there, a reload brings all of it back, and it goes on at its record. Nothing is sent before it is back
  const long = "long ".repeat(200), notKept = /too long for the browser to keep/, limit = 900;
  {
    const p = profile(), h = boot(p, { limit }); await h.say("short"); await h.say(long);
  assert.match(h.note.textContent, notKept); assert.equal(boot(p, { session: h.own }).state().msgs.length, 2);
  }
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p, { limit }); await h.say("short"); await h.say(long); await h.say("important");
  assert.deepEqual([h.note.textContent, JSON.parse(h.own.get("basalt.chat")).msgs], ["", []]);
    const b = boot(p, { session: h.own, limit });
    b.ta.value = "too early"; b.click(["data-send"]);
  assert.match(b.note.textContent, /still loading/); assert.equal(b.ta.value, "too early");
    await settle(); b.flushRaf();
  assert.deepEqual([plain(b.state().msgs).map(m => m.content), b.note.textContent], [["short", "fine", long.trim(), "fine", "important", "fine"], ""]);
    await b.say("next");
  assert.deepEqual([p.data.chats.size, [...p.data.bodies.values()][0].msgs.length, b.note.textContent], [1, 8, ""]);
    // opened from the list, also with saving off; then it goes on unsaved, which a reload loses
    b.click(["data-new"]); await b.say("other"); await b.list(); await b.press("keep"); await b.press("leave");
    await b.press("open", b.row("short"));
  assert.deepEqual([b.state().msgs.length, b.note.textContent, JSON.parse(b.own.get("basalt.chat")).away], [8, "", true]);
    await b.say("lost"); assert.match(b.note.textContent, notKept);
    const c = boot(p, { session: b.own, limit }); await settle(); assert.equal(c.state().msgs.length, 8);
    // New chat at once: what was being read does not come after it
    const d = boot(p, { session: b.own, limit }); d.click(["data-new"]); await settle(); assert.deepEqual([d.state().msgs.length, plain(d.at())], [0, {}]);
    // deleted or unreadable meanwhile: said, and the next message starts a chat of its own
    p.flags.set(FLAG, "on");
    for (const [spoil, says] of [[() => p.data.bodies.forEach(x => { x.msgs = 7; }), /^This chat is damaged/], [() => p.data.chats.clear(), /^This chat is no longer saved/]]) {
      spoil(); const size = p.data.chats.size, e = boot(p, { session: b.own, limit }); await settle();
    assert.match(e.note.textContent, says); await e.say("anew"); assert.deepEqual([e.note.textContent, p.data.chats.size, e.state().msgs.length], ["", size + 1, 2]);
    }
  }

  // opening a chat over one that is not saved takes a second press: saving off, a full store, or its record deleted
  for (const how of ["off", "full", "full, then a reload", "deleted"]) {
    const p = profile(); p.flags.set(FLAG, "on");
    let h = boot(p); await h.say("saved one"); h.click(["data-new"]);
    if (how === "off") { await h.list(); await h.press("keep"); await h.press("leave"); h.escape(); }
    if (how.startsWith("full")) { await h.say("fits"); p.fail.put = "QuotaExceededError"; }
    await h.say("precious");
    if (how === "full, then a reload") h = boot(p, { session: h.own });
    await h.list();
    if (how === "deleted") { const at = h.row("precious"); await h.press("del", at); await h.press("del", at); assert.match(h.line.textContent, /was deleted from the saved chats/); }
    const i = h.row("saved one");
    await h.press("open", i);
  assert.equal(h.state().msgs.at(-2).content, "precious", how); assert.match(h.rows.innerHTML, /The chat on screen is not saved\. Press again to replace it\./);
  assert.match(h.hint.textContent, /not saved/);
    await h.press("del", i); assert.ok(h.rows.innerHTML.includes("saved one") && h.state().msgs.at(-2).content === "precious", "a press on Delete is no second press");
    await h.press("open", i); await h.press("open", i);
  assert.deepEqual([plain(h.state().msgs).map(m => m.content), h.aside.classList.contains("svon")], [["saved one", "fine"], false], how);
  }

  // turned on and off within one reply: what is stored is half of it, so the chat counts as not saved
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); await h.say("old"); h.click(["data-new"]); await h.list(); await h.press("keep"); await h.press("leave"); h.escape();
    h.slow = true; await h.say("half"); await h.list(); await h.press("keep"); await h.press("keep"); await h.press("leave"); h.slow = false; h.go(); await settle();
    await h.press("open", h.row("old")); assert.equal(h.state().msgs[0].content, "half"); assert.match(h.rows.innerHTML, /not saved/);
  }

  // turning it on with a store that takes nothing: the reason is in the panel, which hides the line under the field
  {
    const p = profile(); p.fail.put = "QuotaExceededError";
    const h = boot(p); await h.say("big"); await h.list(); await h.press("keep");
  assert.match(h.line.textContent, /^The browser's storage is full/); assert.equal(h.keep.getAttribute("aria-checked"), "true");
  }

  // turning it off before the list is there still asks, and the question gets the focus; a store that can't be read is not taken for an empty one
  {
    const p = profile(); p.flags.set(FLAG, "on"); await boot(p).say("kept");
    const h = boot(p); h.box.contains = () => true; h.click(["data-saved"]); await h.press("keep");
  assert.deepEqual([h.ask.hidden, h.ask.focused, p.flags.size], [false, 1, 0]);
  assert.match(PANEL, /class="svq" role="group" tabindex="-1" aria-labelledby="sv-ask"/); assert.match(PANEL, /id="sv-ask" data-i18n="saved\.ask"/);
    p.flags.set(FLAG, "on"); p.fail.open = "UnknownError";
    const b = boot(p); await b.list(); await b.press("keep");
  assert.deepEqual([b.ask.hidden, p.flags.size], [true, 0]); assert.match(b.line.textContent, /chats saved earlier may still be in it/);
    const none = boot(profile()); await none.list(); await none.press("keep"); await none.press("keep"); assert.ok(none.ask.hidden, "nothing stored, nothing to ask");
  }

  // off and on again with nothing new leaves the record alone, so another tab with the chat goes on at it
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const a = boot(p); await a.say("shared"); const b = boot(p); await b.list(); await b.press("open", 0);
    const { rev } = a.at(); await a.list(); await a.press("keep"); await a.press("keep"); assert.equal(a.at().rev, rev);
    await b.say("x"); assert.deepEqual([p.data.chats.size, b.note.textContent], [1, ""]);
  }

  // the search goes by letters: capitals, marks and the two Turkish i
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); await h.say("\u0130stanbul hava durumu"); await h.say("I\u015eIK \u00c9t\u00e9"); await h.list();
    for (const q of ["istanbul", "\u0130STANBUL", "\u0131\u015f\u0131k", "I\u015eIK", "ete", "e\u0301te\u0301"]) assert.ok((await h.search(q)).includes('data-sv="open"'), q);
  assert.ok(!(await h.search("ankara")).includes('data-sv="open"'));
  }

  // "off and delete" in another tab between a message and its write: nothing is stored after it
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); h.ta.value = "late"; h.click(["data-send"]); p.flags.delete(FLAG); await settle();
  assert.deepEqual([p.data.chats.size, p.data.bodies.size, h.state().msgs.length], [0, 0, 2]);
  }

  // a newer page can upgrade the store: this one lets go of it, and opens it again when it needs it
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); await h.say("one"); p.conns[0].onversionchange(); assert.ok(p.conns[0].closed);
    await h.say("two"); assert.deepEqual([p.conns.length, [...p.data.bodies.values()][0].msgs.length], [2, 4]);
  }

  // the note on privacy describes the switch; the download is the Markdown; the panel shuts with the drawer; a locked page shows no chat
  {
  assert.match(PANEL, /role="switch"[^>]*aria-describedby="sv-note"/); assert.match(PANEL, /<p id="sv-note" data-i18n="saved\.note">/);
    const p = profile(), files = [], saves = []; p.flags.set(FLAG, "on");
    Object.assign(p.browser, { Blob: class { constructor(parts, o) { files.push([parts.join(""), o.type]); } }, URL: { createObjectURL: () => "blob:1", revokeObjectURL() {} } });
    const h = boot(p), make = h.doc.createElement; await h.say("take <b>me</b>"); await h.list();
    h.doc.createElement = tag => Object.assign(make(tag), { click() { saves.push([tag, this.href, this.download]); } });
    await h.press("export", 0);
  assert.equal(saves.length, 1); assert.match(saves[0].join(" "), /^a blob:1 basalt-chat-\d{4}-\d\d-\d\d-\d{4}\.md$/);
  assert.equal(files[0][1], "text/markdown"); assert.match(files[0][0], /^# take \\<b\\>me/); assert.ok(files[0][0].includes("```text\ntake <b>me</b>\n```"));
    h.click(["data-close"]); assert.ok(h.box.hidden && !h.aside.classList.contains("svon") && !h.ctx.BTChat.isOpen());
  assert.match(fs.readFileSync(path.join(__dirname, "../web/app.css"), "utf8"), /body\.locked > #chat[^{]*\{ display: none; \}/);
  }

  // no store: blocked, or made by a newer page. The switch is off limits with the reason, and the chat works
  for (const [name, says] of [["SecurityError", /^Saved chats don't work in this browser: SecurityError here$/], ["VersionError", /^The saved chats belong to a newer version/]]) {
    const p = profile(); p.fail.open = name;
    const h = boot(p); await h.list();
  assert.match(h.line.textContent, says); assert.equal(h.keep.getAttribute("aria-disabled"), "true");
    await h.press("keep"); assert.equal(p.flags.size, 0);
    p.flags.set(FLAG, "on"); await h.say("hi");
  assert.match(h.note.textContent, says); assert.equal(h.state().msgs.at(-1).content, "fine");
    await h.press("keep"); assert.equal(p.flags.size, 0, "it can still be turned off");
    delete p.fail.open; h.click(["data-saved"]); await h.list(); assert.deepEqual([h.line.textContent, h.keep.getAttribute("aria-disabled")], ["", "false"], "tried again");
  }
  {
    const p = profile(); delete p.browser.indexedDB; p.browser.localStorage = { getItem() { throw new Error("denied"); }, setItem() { throw new Error("denied"); } };
    const h = boot(p); await h.say("hi"); await h.list();
  assert.match(h.line.textContent, /^Saved chats don't work in this browser: indexedDB/); assert.equal(h.note.textContent, "");
  }

  // damaged records: told apart in the list or when opened, never drawn, and they can be deleted
  {
    const p = profile(); p.flags.set(FLAG, "on");
    const h = boot(p); await h.say("good");
    p.data.chats.set("h", { id: "h", title: 7 }); p.data.bodies.set("h", { id: "h", msgs: [user("lost words")] });
    p.data.chats.set("b", { id: "b", title: "body", model: "m", updated: 1, rev: 1 }); p.data.bodies.set("b", { id: "b", msgs: [{ role: "user", content: { x: 1 } }] });
    p.data.chats.set("n", { id: "n", title: "none", model: "m", updated: 0.5, rev: 1 });
    let html = await h.list(), li = html.split("</li>");
  assert.ok(li[3].includes("Unreadable chat") && !li[3].includes('data-sv="open"') && !li[3].includes('data-sv="export"') && li[3].includes('data-sv="del"'), li[3]);
    await h.press("open", 1);
  assert.match(h.line.textContent, /^This chat is damaged/); assert.ok(h.aside.classList.contains("svon") && h.state().msgs[0].content === "good");
    await h.press("export", 2); assert.match(h.line.textContent, /^This chat is damaged/);
  assert.ok((await h.search("good")).includes("good"), "a damaged one does not stop the search"); await h.search("");
    for (const left of [3, 2, 1]) { await h.press("del", left); await h.press("del", left); assert.equal(p.data.chats.size, left); }
  assert.deepEqual(p.titles(), ["good"]);
    p.data.chats.clear(); await h.press("open", 0); assert.match(h.line.textContent, /^This chat is no longer saved\.$/);
  }
};
