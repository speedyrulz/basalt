// serve/tests/test_web_chat_extra.cjs - scroll-follow, reasoning replay, drawer focus and redraws, notes under a reply or the field,
// draft storage, and Salty mood tests for test_web_chat.cjs.
"use strict";
const assert = require("node:assert/strict");
const { chatMessages } = require("../web/chat.js");

module.exports = async function runExtra(bootChat) {
  // a reply grows: the log stays at its end until the reader scrolls up, by however little; back near the end it follows again
  {
    const enc = new TextEncoder();
    let step = null, top = 0;
    const h = bootChat({ btLock: { key: () => "" }, onFetch: async url => url.startsWith("api/docs/search") ? { ok: true, status: 200, json: async () => ({ results: [] }) }
      : { ok: true, status: 200, body: { getReader: () => ({ read: () => new Promise(res => { step = () => res({ value: enc.encode('data: {"choices":[{"delta":{"content":"more "}}]}\n\n'), done: false }); }) }) } } });
    const told = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); };
    Object.defineProperty(h.log, "scrollTop", { get: () => top, set(v) { const was = top; top = Math.max(0, Math.min(v, h.log.scrollHeight - h.log.clientHeight)); if (top !== was) this.dispatch("scroll"); } });
    h.ctx.BTChat.toggle(); h.ta.value = "q"; h.click(["data-send"]); await told(); h.flushRaf();
    const grow = async () => { step(); await told(); h.log.scrollHeight += 20; h.flushRaf(); return top; };      // the text of one frame, 20 px of it
    assert.equal(await grow(), 20, "follows");
    h.log.scrollTop = 15; assert.equal(await grow(), 15, "5 px up is enough to stay there");
    h.log.scrollTop = 10; assert.equal(await grow(), 10, "slowly further up");
    h.log.scrollTop = 30; assert.equal(await grow(), 80, "down near the end: it follows again");
  }

  // streamed reasoning_content from turn 1 is replayed on turn 2's request
  {
    const enc = new TextEncoder();
    const bodies = [];
    const h = bootChat({
      btLock: { key: () => "" },
      onFetch: async (url, opts) => {
        if (url.startsWith("api/docs/search")) return { ok: true, status: 200, json: async () => ({ results: [] }) };
        bodies.push(JSON.parse(opts.body));
        const chunks = bodies.length === 1
          ? ['data: {"choices":[{"delta":{"reasoning_content":"step 1"}}]}\n\n',
             'data: {"choices":[{"delta":{"content":"ans 1"},"finish_reason":"stop"}]}\n\n',
             'data: [DONE]\n\n']
          : ['data: {"choices":[{"delta":{"content":"ans 2"},"finish_reason":"stop"}]}\n\n',
             'data: [DONE]\n\n'];
        return { ok: true, status: 200, body: { getReader: () => ({ read: async () => chunks.length ? { value: enc.encode(chunks.shift()), done: false } : { value: undefined, done: true } }) } };
      },
    });
    const settle = async () => { for (let i = 0; i < 6; i++) await new Promise(r => setImmediate(r)); h.flushRaf(); };
    h.ctx.BTChat.toggle();
    h.ta.value = "first"; h.click(["data-send"]); await settle();
    h.ta.value = "second"; h.click(["data-send"]); await settle();
    assert.equal(bodies.length, 2);
    assert.deepEqual(bodies.map(b => b.priority), [-1, -1], "a chat message goes before background requests");
    assert.deepEqual(bodies[1].messages, [
      { role: "user", content: "first" },
      { role: "assistant", content: "ans 1", reasoning_content: "step 1" },
      { role: "user", content: "second" },
    ]);
  }

  // a redrawn turn hands the focus to the same row, and a closed drawer to the button that opens it
  {
    const h = bootChat({ initialMsgs: [{ role: "user", content: "q" }, { role: "assistant", content: "a", reasoning: "r", stats: { tokens: 1 } }] });
    const asked = [], chatButton = { focus() { this.focused = true; } };
    h.ctx.BTChat.toggle(); h.flushRaf();
    h.log.contains = () => true; h.log.querySelector = q => { asked.push(q); return null; };
    h.ctx.document.activeElement = { dataset: { th: "1" }, isConnected: false };
    h.click([], { th: "1" }); h.flushRaf();
    assert.deepEqual(asked, ['[data-th="1"]']);
    h.ctx.document.querySelector = q => q === '#top [data-k="chat"]' ? chatButton : null;
    h.aside.contains = () => false; h.ctx.BTChat.toggle();
    assert.ok(!chatButton.focused, "the focus was elsewhere: it stays there");
    h.ctx.BTChat.toggle();
    h.aside.contains = () => true; h.ctx.BTChat.toggle();
    assert.ok(chatButton.focused);
    assert.equal(h.aside.tabIndex, -1, "a click on a message keeps the focus in the drawer, where the page's shortcuts do not fire");
    assert.match(h.aside.innerHTML, /class="clog"[^>]*tabindex="-1"/, "and in the log, which the scroll keys then move");
  }

  // a growing reply is drawn again only after three times as long as its last draw took; its end and a toggled row are drawn at once
  {
    const chunks = [], waiting = [], enc = new TextEncoder();
    const push = s => { const v = { value: s === null ? undefined : enc.encode(s), done: s === null }; waiting.length ? waiting.shift()(v) : chunks.push(v); };
    const h = bootChat({ onFetch: async (url, o) => (o && o.method === "POST" ? { ok: true, body: { getReader: () => ({ read: () => new Promise(r => chunks.length ? r(chunks.shift()) : waiting.push(r)) }) } }
      : { ok: true, status: 200, json: async () => ({ results: [] }) }) });
    const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };
    const word = async w => { push(`data: ${JSON.stringify({ choices: [{ delta: { content: w } }] })}\n\n`); await settle(); };
    h.ctx.BTChat.toggle(); h.flushRaf(); h.timers.clear();
    const update = h.ctx.BTBuddy.update;
    h.ctx.BTBuddy.update = function (v) { h.clock.now += 20; update.call(this, v); };        // each draw takes 20 ms or more
    h.ta.value = "q"; h.click(["data-send"]); await settle(); h.flushRaf();
    await word("one ");
    assert.equal(h.pending(), 0, "the page rests after a slow draw");
    const { fn, ms } = [...h.timers.values()][0];
    assert.ok(ms >= 60, `three times the draw, got ${ms}`);
    h.click([], { th: "1" });
    assert.equal(h.pending(), 1, "a row the reader toggles");
    h.flushRaf();
    await word("two ");
    assert.equal(h.pending(), 0);
    h.timers.clear(); h.clock.now += 1000; fn(); h.flushRaf();
    assert.ok(h.html().join("").includes("one two"), "everything that came meanwhile");
    await word("three");
    assert.equal(h.pending(), 0);
    push("data: [DONE]\n\n"); push(null); await settle();
    assert.equal(h.pending(), 1, "the end of the reply");
    h.flushRaf();
    assert.ok(h.html().join("").includes("one two three"));
  }

  // a reply cut short says so under what came: at its token limit, or by a connection that ended without the stream's own end
  {
    const reply = async (...frames) => {
      const h = bootChat({ onFetch: async (url, o) => (o && o.method === "POST"
        ? { ok: true, body: { getReader: () => ({ read: async () => frames.length ? { value: new TextEncoder().encode(`data: ${frames.shift()}\n\n`), done: false } : { done: true } }) } }
        : { ok: true, status: 200, json: async () => ({ results: [] }) }) });
      h.ctx.BTChat.toggle();
      h.ta.value = "q"; h.click(["data-send"]);
      for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r));
      h.flushRaf();
      const m = h.ctx.BTChat.state().msgs[1];
      assert.deepEqual(chatMessages([m], false), [{ role: "assistant", content: "half" }], "the note is not the model's text");
      return (/<p class="mu">([^<]*)<\/p>/.exec(h.html().join("")) || [])[1];
    };
    const half = JSON.stringify({ choices: [{ delta: { content: "half" } }] }), end = r => JSON.stringify({ choices: [{ delta: {}, finish_reason: r }] });
    assert.equal(await reply(half, end("length"), "[DONE]"), "Cut off: the reply reached its token limit.");
    assert.equal(await reply(half), "The connection ended before the reply was complete.");
    assert.equal(await reply(half, end("stop"), "[DONE]"), undefined);
    assert.equal(await reply(half, "[DONE]"), undefined);
  }

  // Send with no model to send to says why, keeps the text, and the line goes once a model is there
  {
    const h = bootChat(), line = h.aside.querySelector(".cno"), bar = h.ctx.BTBar;
    let model = "", snap = null;
    bar.model = () => model; bar.snapshot = () => snap;
    h.ctx.BTChat.toggle();
    h.ta.value = "q"; h.click(["data-send"]);
    assert.equal(line.textContent, "Disconnected; retrying");
    snap = { models: [] };
    h.click(["data-send"]);
    assert.equal(line.textContent, "No model is loaded. Pick one from the model menu.");
    assert.deepEqual([h.ta.value, h.ctx.BTChat.state().msgs.length], ["q", 0]);
    h.ctx.BTChat.sync();
    assert.ok(line.textContent, "still none");
    model = "qwen";
    h.ctx.BTChat.sync();
    assert.equal(line.textContent, "");
  }

  // a key typed stores the draft alone, a message sent is stored before its reply is read, and a conversation over what the
  // browser keeps says so until it fits again
  {
    const kept = new Map([["basalt.draft", "typed before"]]), written = [];
    let full = false, reply;
    const sessionStorage = { getItem: k => kept.get(k) ?? null, setItem(k, v) {
      if (full && k === "basalt.chat" && v.includes("big")) throw Object.assign(new Error("full"), { name: "QuotaExceededError" });
      written.push(k); kept.set(k, v);
    } };
    const h = bootChat({ sessionStorage, onFetch: (url, o) => o && o.method === "POST" ? new Promise(r => { reply = r; }) : Promise.resolve({ ok: true, status: 200, json: async () => ({ results: [] }) }) });
    const line = h.aside.querySelector(".cno"), stored = () => JSON.parse(kept.get("basalt.chat")).msgs.map(m => m.content);
    const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };
    assert.equal(h.ta.value, "typed before");
    h.ctx.BTChat.toggle(); written.length = 0;
    h.ta.value = "big one"; h.ta.dispatch("input");
    assert.deepEqual([written, kept.get("basalt.draft")], [["basalt.draft"], "big one"]);
    h.click(["data-send"]); await settle();
    assert.deepEqual([stored(), kept.get("basalt.draft")], [["big one", ""], ""], "a reload under the reply keeps the question");
    full = true;
    reply({ ok: false, status: 500, json: async () => ({}) }); await settle();
    assert.equal(line.textContent, "This chat is too long for the browser to keep: a reload loses its newest messages.");
    h.click(["data-new"]);
    assert.equal(line.textContent, "");
    assert.deepEqual(stored(), []);
  }

  // Escape shuts one layer at a time: a dialog or a top bar menu over the chat leaves the chat open
  {
    const h = bootChat();
    let over = true;
    h.ctx.document.querySelector = q => q === "dialog[open], #top .pp" && over ? {} : null;
    h.ctx.BTChat.toggle();
    h.ctx.document.keydown({ key: "Escape" });
    assert.ok(h.ctx.BTChat.isOpen());
    over = false;
    h.ctx.document.keydown({ key: "Escape" });
    assert.ok(!h.ctx.BTChat.isOpen());
  }

  // what Salty is told to show: the reply from the first wait to its end, then what outweighs a finished one
  {
    const enc = new TextEncoder(), parts = ['{"reasoning_content":"hm"}', '{"content":"hi"}'];
    let step = null, live = {};
    const h = bootChat({ btLock: { key: () => "" }, onFetch: async url => url.startsWith("api/docs/search") ? { ok: true, status: 200, json: async () => ({ results: [] }) }
      : { ok: true, status: 200, body: { getReader: () => ({ read: () => new Promise(res => { step = () => { const d = parts.shift(); res(d ? { value: enc.encode(`data: {"choices":[{"delta":${d}}]}\n\n`), done: false } : { value: undefined, done: true }); }; }) }) } } });
    h.ctx.BTBar.snapshot = () => ({ engine: { max_context: 8192 }, live });
    const told = async () => { for (let i = 0; i < 5; i++) await new Promise(r => setImmediate(r)); h.flushRaf(); return h.ctx.BTBuddy.last.mood; };
    h.ctx.BTChat.toggle(); assert.equal(await told(), "idle");
    live = { state: "asleep" }; h.ctx.BTChat.sync(); assert.equal(await told(), "sleep");
    h.ta.value = "hello"; h.click(["data-send"]);
    assert.equal(await told(), "send");
    step(); assert.equal(await told(), "think");
    live = { state: "loading" }; h.ctx.BTChat.sync(); assert.equal(await told(), "load", "a load goes before the reply that waits for it");
    live = {}; step(); assert.equal(await told(), "write");
    step(); assert.equal(await told(), "done");
    h.click(["data-new"]); assert.equal(await told(), "idle");
    assert.equal(h.ctx.BTBuddy.last.empty, true);
  }
};
