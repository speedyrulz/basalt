// serve/tests/test_web_chat_images.cjs - pictures in the chat (chat-images.js) for test_web_chat.cjs: what is sent, drawn and stored, the
// limits and failures of adding one, a model without image input, and the context meter.
"use strict";
const assert = require("node:assert/strict");
const { chatMessages } = require("../web/chat.js");
const { html } = require("../web/chat-images.js");

const PNG = "data:image/png;base64,AAAA", JPEG = "data:image/jpeg;base64,BBBB";
const user = (content, ...urls) => ({ role: "user", content, images: urls.map((url, i) => ({ name: `p${i}.png`, url })) });
const settle = async () => { for (let i = 0; i < 40; i++) await new Promise(r => setImmediate(r)); };

module.exports = async function runImages(bootChat) {
  // what is sent
  {
    const text = [{ role: "user", content: "hi" }];
    for (const reads of [true, false]) assert.deepEqual(chatMessages(text, false, reads), text, "a text message is plain text for every model");
    const part = url => ({ type: "image_url", image_url: { url } });
    for (const on of [false, true]) {
      assert.deepEqual(chatMessages([user("which?", PNG, JPEG)], on, true).at(-1).content, [part(PNG), part(JPEG), { type: "text", text: "which?" }]);
      assert.equal(chatMessages([user("which?", PNG, JPEG)], on, false).at(-1).content,
        "[image omitted: this model reads no images]\n[image omitted: this model reads no images]\nwhich?");
    }
    assert.deepEqual(chatMessages([user("", PNG)], false, true)[0].content, [part(PNG)], "no empty text part");
    assert.equal(chatMessages([user("q", undefined)], false, true)[0].content, "[image omitted: not kept after a reload of the page]\nq");
    assert.ok(!JSON.stringify(chatMessages([user("q", "http://x/a.png", "file:///etc/passwd")], false, true)).includes("image_url"), "only the page's own data: URLs");
  }

  // what is drawn: png and jpeg data URLs, names escaped
  {
    const t = (k, p) => `${k} ${p.names}`;
    assert.match(html(user("", PNG, JPEG), t), /^<div class="cps"><img src="data:image\/png;base64,AAAA" alt="p0\.png"[^>]*><img src="data:image\/jpeg;base64,BBBB"[^>]*><\/div>$/);
    for (const url of ["javascript:alert(1)", "http://x/a.png", "data:image/svg+xml;base64,AAAA", "data:text/html;base64,AAAA", "x data:image/png;base64,AAAA", 7, null]) assert.ok(!/<img/.test(html(user("", url), t)), String(url));
    const bad = html({ images: [{ name: '"><script>', url: `${PNG}" onerror="x` }, { name: "<b>", url: "" }] }, t);
    assert.ok(!/<script|<b>|" onerror/.test(bad), bad);
    assert.equal(html({ content: "x" }, t), "");
  }

  // a chat whose model reads images, with a decoder that knows PNG and JPEG files
  const boot = ({ reads = true, ...opts } = {}) => {
    const sent = [], made = [], enc = new TextEncoder();
    const reply = () => [`data: ${JSON.stringify({ choices: [{ delta: { content: "seen" }, finish_reason: "stop" }] })}\n\n`, `data: ${JSON.stringify({ choices: [], usage: { prompt_tokens: 3000, completion_tokens: 60 } })}\n\n`, "data: [DONE]\n\n"];
    const h = bootChat({ onFetch: async (url, o) => {
      if (!o || o.method !== "POST") return { ok: true, status: 200, json: async () => ({ results: [] }) };
      sent.push(JSON.parse(o.body));
      const chunks = reply();
      return { ok: true, status: 200, body: { getReader: () => ({ read: async () => chunks.length ? { value: enc.encode(chunks.shift()), done: false } : { done: true } }) } };
    }, ...opts });
    const model = { id: "qwen", status: { value: "loaded" }, architecture: { input_modalities: reads ? ["text", "image"] : ["text"] } };
    h.ctx.BTBar.snapshot = () => ({ engine: { max_context: 8192 }, models: [model] });
    const create = h.ctx.document.createElement.bind(h.ctx.document);
    h.ctx.document.createElement = tag => tag !== "canvas" ? create(tag)
      : { getContext: () => ({ fillRect() { made.at(-1).white = true; }, drawImage(...a) { made.at(-1).drawn = a.slice(3); } }), toDataURL(type) { made.at(-1).size = [this.width, this.height]; return type === "image/png" ? PNG : JPEG; } };
    h.ctx.createImageBitmap = async f => {
      if (!/png|jpeg|webp/.test(f.type)) throw new Error("InvalidStateError");
      const b = { width: f.w || 100, height: f.h || 50, close() { this.closed = true; } };
      made.push(b); return b;
    };
    const strip = h.aside.querySelector(".cpp"), add = h.aside.querySelector("[data-attach]"), input = h.aside.querySelector('.cbox input[type="file"]');
    strip.querySelectorAll = () => [];
    input.click = () => { input.opened = (input.opened || 0) + 1; };
    const drop = (...files) => h.aside.dispatch("drop", { preventDefault() {}, dataTransfer: { types: ["Files"], files } });
    const paste = (types, ...files) => { let held = false; h.aside.dispatch("paste", { preventDefault() { held = true; }, clipboardData: { types, files } }); return held; };
    h.ctx.BTChat.toggle(); h.flushRaf();
    return { ...h, sent, made, model, strip, add, input, drop, paste, line: h.aside.querySelector(".cno"), meter: h.aside.querySelector(".cu"),
      pending: () => (strip.innerHTML.match(/<img /g) || []).length,
      remove: i => strip.dispatch("click", { target: { closest: () => ({ dataset: { unpic: String(i) } }) } }) };
  };
  const file = (name, type = "image/png", more = {}) => ({ name, type, size: 1000, ...more });

  // the button, a paste and a drop take one way: scaled to 2048 on the long side, PNG stays PNG, the rest is JPEG on white
  {
    const h = boot();
    assert.deepEqual([h.add.getAttribute("aria-disabled"), h.add.title, h.add.getAttribute("aria-label")], ["false", "Add pictures", "Add pictures"]);
    h.add.dispatch("click"); assert.equal(h.input.opened, 1);
    h.input.files = [file("wide.png", "image/png", { w: 8192, h: 1024 })]; h.input.dispatch("change");
    assert.equal(h.input.value, "", "the same file can be picked again");
    assert.ok(h.paste(["Files"], file("image.png")), "the picture is taken, not its name");
    h.drop(file("tall.jpg", "image/jpeg", { w: 30, h: 90000 }));
    h.ta.value = "q"; h.click(["data-send"]);
    assert.equal(h.line.textContent, "Still preparing the pictures. Send again in a moment.");
    assert.deepEqual([h.sent.length, h.ta.value], [0, "q"]);
    await settle();
    assert.equal(h.pending(), 3);
    assert.deepEqual(h.made.map(b => [b.size, b.white, b.closed]), [[[2048, 256], undefined, true], [[100, 50], undefined, true], [[1, 2048], true, true]]);
    assert.match(h.meter.textContent, /^~\d+\+ \/ 8\.2K$/, "nobody has counted them yet");
    h.remove(1); assert.equal(h.pending(), 2);
    h.click(["data-send"]); await settle(); h.flushRaf();
    assert.deepEqual(h.sent[0].messages[0].content.map(p => p.type), ["image_url", "image_url", "text"]);
    assert.ok(h.strip.hidden && h.pending() === 0);
    assert.match(h.html().join(""), /class="cps"><img [^>]*alt="wide\.png"[^>]*><img [^>]*alt="tall\.jpg"/);
    assert.equal(h.meter.textContent, "~3.1K / 8.2K", "the server's count of the last reply");
    h.drop(file("only.png")); await settle();
    h.click(["data-send"]); await settle();
    assert.equal(h.sent[1].messages.at(-1).content.length, 1, "a picture needs no text");
    h.drop(file("late.png")); h.click(["data-new"]); await settle();
    assert.deepEqual([h.pending(), h.line.textContent, h.meter.textContent], [0, "", "~0 / 8.2K"], "a new chat drops the pictures still waiting");
  }

  // the limits and a file that is no picture, each named
  {
    const h = boot();
    h.drop(file("edge.png", "image/png", { size: 32 << 20 }), file("big.png", "image/png", { size: (32 << 20) + 1 })); await settle();
    assert.equal(h.pending(), 1, "32 MiB is still taken");
    assert.equal(h.line.textContent, "Over 32 MiB: big.png");
    assert.equal(h.made.length, 1, "refused before it is decoded");
    h.drop(file("photo.heic", "image/heic"), file("ok.png"), file("notes.txt", "text/plain")); await settle();
    assert.equal(h.line.textContent, "Can't be read as a picture: photo.heic, notes.txt");
    assert.equal(h.pending(), 2);
    h.drop(...Array.from({ length: 8 }, (_, i) => file(`n${i}.png`))); await settle();
    assert.equal(h.pending(), 8);
    assert.equal(h.line.textContent, "At most 8 pictures in a message. Not added: n6.png, n7.png");
    h.remove(0); assert.equal(h.line.textContent, "", "room again");
    h.drop(file("x".repeat(60), "text/plain")); await settle();
    assert.equal(h.line.textContent, `Can't be read as a picture: ${"x".repeat(40)}...`);
    h.ta.value = "q"; h.click(["data-send"]); await settle();
    assert.equal(h.line.textContent, "");
    assert.equal(h.sent[0].messages[0].content.length, 8);
  }

  // text stays text: an office copy brings a picture of itself along, and a drag of words is not a file
  {
    const h = boot();
    assert.ok(!h.paste(["text/plain", "text/html", "Files"], file("image.png")));
    assert.ok(!h.paste(["text/plain"]));
    let held = false;
    h.aside.dispatch("drop", { preventDefault() { held = true; }, dataTransfer: { types: ["text/plain"], files: [] } });
    await settle();
    assert.ok(!held && h.pending() === 0);
  }

  // a model without image input: the button says why and adds nothing; pictures already there stay and are sent as a note
  {
    const why = "This model reads no images. For a model that can, the vision setting turns image input on.";
    const h = boot({ reads: false });
    assert.deepEqual([h.add.getAttribute("aria-disabled"), h.add.title], ["true", why]);
    h.add.dispatch("click"); assert.equal(h.line.textContent, why); assert.ok(!h.input.opened);
    h.drop(file("a.png")); h.paste(["Files"], file("b.png")); await settle();
    assert.equal(h.pending(), 0);
    h.model.architecture.input_modalities.push("image"); h.ctx.BTChat.sync();
    assert.deepEqual([h.add.getAttribute("aria-disabled"), h.line.textContent], ["false", ""]);
    h.drop(file("a.png")); await settle(); h.ta.value = "one"; h.click(["data-send"]); await settle();
    h.model.architecture.input_modalities.pop(); h.ctx.BTChat.sync();
    assert.equal(h.line.textContent, "This model reads no images: it gets a short note in place of each picture.");
    h.ta.value = "two"; h.click(["data-send"]); await settle(); h.flushRaf();
    assert.equal(h.sent[1].messages[0].content, "[image omitted: this model reads no images]\none");
    assert.match(h.html()[0], /<img /);
    h.ctx.BTBar.model = () => ""; h.ctx.BTChat.sync();
    assert.equal(h.add.title, "No model loaded");
  }

  // a reload: the text is stored whatever the pictures weigh, they come back as their names, and the model is told
  {
    const kept = new Map();
    const sessionStorage = { getItem: k => kept.get(k) ?? null, setItem(k, v) { if (v.length > 5e6) throw Object.assign(new Error("full"), { name: "QuotaExceededError" }); kept.set(k, v); } };
    const h = boot({ sessionStorage });
    h.ctx.BTChat.state().msgs.push({ role: "user", content: "what is it?", images: [{ name: "big <1>.png", url: PNG + "A".repeat(8e6) }] }, { role: "assistant", content: "a cat", stats: { tokens: 2 } });
    h.ta.value = "sure?"; h.click(["data-send"]); await settle();
    assert.equal(h.line.textContent, "");
    assert.ok(!kept.get("basalt.chat").includes("base64"));
    const again = boot({ sessionStorage }); again.flushRaf();
    assert.deepEqual(JSON.parse(JSON.stringify(again.ctx.BTChat.state().msgs.map(m => m.content))), ["what is it?", "a cat", "sure?", "seen"]);
    assert.match(again.html()[0], /^<div class="cm u"><p class="cpg">Not kept after a reload: big &lt;1&gt;\.png<\/p><div class="bb"><p>what is it\?/);
    again.ta.value = "and now?"; again.click(["data-send"]); await settle();
    assert.equal(again.sent[0].messages[0].content, "[image omitted: not kept after a reload of the page]\nwhat is it?");
  }

  // the turn kept from an earlier draw is drawn again when its pictures change
  {
    const h = boot({ initialMsgs: [{ role: "user", content: "q" }] });
    assert.ok(!/<img /.test(h.html()[0]));
    h.ctx.BTChat.state().msgs[0].images = [{ name: "a", url: PNG }];
    h.ctx.BTChat.toggle(); h.ctx.BTChat.toggle(); h.flushRaf();
    assert.match(h.html()[0], /<img /);
  }
};
