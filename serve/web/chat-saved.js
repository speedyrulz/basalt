"use strict";
/* Saved chats: kept in this browser's IndexedDB and never sent to the server. Off until it is turned on in the panel, which takes the place
   of the conversation in the drawer: the switch, a search, and a row per chat to open, export as Markdown or delete. A chat is stored as
   clean() leaves it, and read back through clean() too, so a damaged record is told apart and brings nothing else into the page. */
const BTSaved = (function () {
  const PICS = typeof BTImages !== "undefined" ? BTImages : require("./chat-images.js");
  const NAME = "basalt-chats", VERSION = 1, FLAG = "basalt-save-chats", TITLE = 80;
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ESC[c]);

  /* ---- what is kept of a conversation ---- */
  const CUTS = ["chat.cutLength", "chat.cutEnded"], STATS = ["prompt", "tokens", "rate", "ttft"];
  // the words of both sides, the thinking and how a reply ended; null when it is no conversation. A picture leaves its name. Tool calls, their
  // results and the thinking between them go: they quote the config file and the command line
  function clean(msgs) {
    if (!Array.isArray(msgs)) return null;
    const out = [];
    for (const m of msgs) {
      if (!m || typeof m !== "object") return null;
      if (m.role === "tool") continue;
      if (m.role !== "user" && m.role !== "assistant" || typeof m.content !== "string") return null;
      const k = { role: m.role, content: m.content };
      if (m.role === "user") {
        if (m.images) {
          if (!Array.isArray(m.images) || m.images.some(p => !p || typeof p.name !== "string")) return null;
          k.images = m.images.map(p => p.removed ? { name: p.name, removed: true } : { name: p.name });
        }
      } else if (m.tool_calls) {
        if (!m.content) continue;
      } else {
        if (m.reasoning && typeof m.reasoning === "string") k.reasoning = m.reasoning;
        if (m.error && typeof m.error === "string") k.error = m.error;
        if (m.stopped === true) k.stopped = true;
        if (CUTS.includes(m.cut)) k.cut = m.cut;
        const s = STATS.filter(x => m.stats && Number.isFinite(m.stats[x])).map(x => [x, m.stats[x]]);
        if (s.length) k.stats = Object.fromEntries(s);
      }
      out.push(k);
    }
    return out;
  }
  // the first line with words in it of the first message, without control characters and the marks that turn the text after them
  function titleOf(msgs) {
    const m = msgs.find(x => x.role === "user") || msgs[0];
    const lines = (m.content.trim() || (m.images && m.images[0] ? m.images[0].name : "")).slice(0, 4000).split(/[\r\n]+/);
    const line = (lines.find(l => /[\p{L}\p{N}]/u.test(l) && !l.trim().startsWith("```")) || lines[0]).slice(0, 4 * TITLE).replace(/[\p{Cc}\u202a-\u202e\u2066-\u2069]/gu, " ").trim();
    const all = [...line];
    return all.length > TITLE ? `${all.slice(0, TITLE).join("")}...` : line;
  }

  /* ---- the database: `chats` has a small record per chat for the list, `bodies` its messages ---- */
  let opened = null;
  const db = () => opened ||= new Promise((ok, no) => {
    const r = indexedDB.open(NAME, VERSION);
    r.onupgradeneeded = () => { for (const s of ["chats", "bodies"]) r.result.createObjectStore(s, { keyPath: "id" }); };
    r.onsuccess = () => {
      const d = r.result;
      d.onversionchange = () => { opened = null; d.close(); };       // a newer page waits for this one to let go
      d.onclose = () => { opened = null; };
      ok(d);
    };
    r.onerror = () => no(r.error);
  }).catch(e => { opened = null; throw e; });                        // the next use tries again
  // one transaction over both: resolves to what `work` handed to done(), once it is on disk
  async function tx(mode, work) {
    const d = await db();
    return new Promise((ok, no) => {
      const x = d.transaction(["chats", "bodies"], mode);
      let out;
      x.oncomplete = () => ok(out);
      x.onabort = () => no(x.error || new Error("aborted"));
      work(x.objectStore("chats"), x.objectStore("bodies"), v => { out = v; });
    });
  }
  const on = () => { try { return localStorage.getItem(FLAG) === "on"; } catch (_) { return false; } };
  const newId = () => [...crypto.getRandomValues(new Uint32Array(4))].map(n => n.toString(36)).join("-");      // randomUUID needs https
  // writes the chat over its record at `at` ({ id, rev }, empty for a new one). A record another tab wrote since stays, and this one becomes a
  // chat of its own; a deleted one is not brought back. One that says the same already keeps its rev, so that no other tab takes it for news.
  // The switch is read inside the transaction, so nothing follows a "delete all" in another tab
  const put = (at, msgs, model) => tx("readwrite", (chats, bodies, done) => {
    const r = chats.get(at.id || ""), b = bodies.get(at.id || "");
    b.onsuccess = () => {
      const had = r.result, old = b.result && b.result.msgs;
      if (!on()) return done({ off: true });
      if (at.id && !had) return done({ gone: true });
      if (had && old && old.length === msgs.length && JSON.stringify(old) === JSON.stringify(msgs)) return done({ id: had.id, rev: had.rev });
      const same = !!had && had.rev === at.rev, id = same ? at.id : newId(), rev = same ? at.rev + 1 : 1, now = Date.now();
      chats.put({ id, rev, title: titleOf(msgs), model, created: same ? had.created : now, updated: now });
      bodies.put({ id, msgs });
      done({ id, rev, forked: !!had && !same });
    };
  });
  const list = async () => {
    const all = await tx("readonly", (chats, _, done) => { const r = chats.getAll(); r.onsuccess = () => done(r.result); });
    return all.map(c => typeof c.title === "string" && Number.isFinite(c.updated) ? { id: c.id, title: c.title, model: String(c.model ?? ""), updated: c.updated } : { id: c.id, bad: true, updated: 0 })
      .sort((a, b) => b.updated - a.updated);
  };
  // { msgs, rev }, msgs null when they can't be read; undefined when the chat is gone
  const read = id => tx("readonly", (chats, bodies, done) => {
    const h = chats.get(id), b = bodies.get(id);
    b.onsuccess = () => { if (h.result) done({ msgs: clean(b.result && b.result.msgs), rev: h.result.rev }); };
  });
  // letters alike whatever their case and marks; the Turkish dotless i is an i too, as its capital can't be told from the plain one
  const fold = s => s.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase().replace(/\u0131/g, "i");
  // the ids of the chats with `words` in a message or a picture's name, one body in memory at a time; `live` false ends it early
  const find = (words, live) => tx("readonly", (_, bodies, done) => {
    const q = fold(words), ids = [], has = s => fold(s).includes(q);
    const r = bodies.openCursor();
    r.onsuccess = () => {
      const c = r.result;
      if (!c || !live()) return done(ids);
      if ((clean(c.value.msgs) || []).some(m => has(m.content) || (m.images || []).some(p => has(p.name)))) ids.push(c.key);
      c.continue();
    };
  });
  const remove = id => tx("readwrite", (chats, bodies) => { chats.delete(id); bodies.delete(id); });
  const clear = () => tx("readwrite", (chats, bodies) => { chats.clear(); bodies.clear(); });
  // a failure as a key and its values
  const why = e => e && e.name === "VersionError" ? ["saved.newer"] : e && e.name === "QuotaExceededError" ? ["saved.full"] : ["saved.failed", { error: e && (e.message || e.name) || String(e) }];

  /* ---- Markdown: every message in a fence longer than any run of backticks in it, every other word with its punctuation escaped ---- */
  function fence(text) {
    const bar = "`".repeat((text.match(/`+/g) || []).reduce((n, r) => Math.max(n, r.length), 2) + 1);
    return `${bar}text\n${text.replace(/\r\n?/g, "\n")}\n${bar}`;
  }
  const plain = s => s.replace(/[!-/:-@[-`{-~]/g, "\\$&");
  function markdown(chat, msgs, t, date) {
    const out = [`# ${plain(chat.title)}`, [chat.model, date].filter(Boolean).map(plain).join(" · ")];
    for (const m of msgs) {
      out.push(`## ${plain(t(m.role === "user" ? "roles.user" : "roles.assistant"))}`);
      if (m.reasoning) out.push(`### ${plain(t("chat.thinking"))}`, fence(m.reasoning), `### ${plain(t("saved.answer"))}`);
      const text = PICS.content(m, false);
      if (text) out.push(fence(text));
      if (m.error) out.push(fence(m.error));
      if (m.stopped || m.cut) out.push(plain(t(m.stopped ? "chat.stopped" : m.cut)));
    }
    return `${out.join("\n\n")}\n`;
  }

  /* ---- the panel ---- */
  const icon = d => `<svg class="ic" viewBox="0 0 16 16" aria-hidden="true">${d}</svg>`;
  const BIN = icon('<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.5 8.5h6l.5-8.5"/>'), DOWN = icon('<path d="M8 2.5v7.5M5 7l3 3 3-3M3 13h10"/>');
  const BUTTON = `<button type="button" class="x sv" data-saved aria-expanded="false" data-i18n-aria-label="saved.title" data-i18n-title="saved.title">${icon('<path d="M2.5 8a5.5 5.5 0 1 0 1.8-4.1L2.5 5.5M2.5 2.5v3h3M8 5v3l2 1.5"/>')}</button>`;
  const PANEL = `<section class="svd" tabindex="-1" data-i18n-aria-label="saved.title" hidden><div class="svs">`
    + `<button type="button" class="svw" role="switch" aria-checked="false" aria-describedby="sv-note" data-sv="keep"><span data-i18n="saved.keep"></span><i aria-hidden="true"></i></button>`
    + `<p id="sv-note" data-i18n="saved.note"></p>`
    + `<div class="svq" role="group" tabindex="-1" aria-labelledby="sv-ask" hidden><p id="sv-ask" data-i18n="saved.ask"></p><button type="button" class="btn sm q del" data-sv="wipe" data-i18n="saved.deleteAll"></button><button type="button" class="btn sm q" data-sv="leave" data-i18n="saved.leave"></button></div></div>`
    + `<input type="search" autocomplete="off" data-i18n-aria-label="saved.search" data-i18n-placeholder="saved.search">`
    + `<p class="svm" role="status"></p><p class="svh" role="status"></p><ul class="svl"></ul><div class="svf"><span class="svc"></span><button type="button" class="btn sm q del" data-sv="all"></button></div></section>`;
  const ALL = {};                                     // stands for every chat where a row stands for one
  /* `chat`: the conversation on screen, { msgs, at, model, busy }, with `at` { id, rev, n } its record and how many of the
     messages that holds, and `busy` while a reply is under way; `open`: puts another in its place; `changed`: called when problem() may say something
     else or `at` was written */
  function panel(root, { t, chat, open, changed }) {
    const part = s => root.querySelector(s), box = part(".svd"), rowsEl = part(".svl"), field = part(".svd input"), ask = part(".svq");
    let shown = false, rows = [], hits = null, fault = null;      // hits: the ids the search found; fault: why the store can't be read
    let armed = null, step = "", timer = 0, said = null, trouble = null, work = Promise.resolve(), writes = 0, turn = 0, wait = 0;
    const when = c => BTI18N.date(c.updated, { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    const name = c => c.bad ? t("saved.bad") : c.title;
    const problem = () => trouble && trouble.at === chat().at ? t(...trouble.what) : "";
    // the store has the conversation, or gets the rest of it with the write or the reply under way
    const safe = ({ msgs, at, busy }) => !!at.id && (at.n === msgs.length || (busy || writes > 0) && on() && !(trouble && trouble.at === at && trouble.what[0] !== "saved.forked"));
    const seen = () => hits ? rows.filter(c => !c.bad && hits.includes(c.id)) : rows;
    function row(c, i) {
      const label = (key, k) => { const s = esc(t(key, { title: PICS.named([name(c)]) })); return `data-sv="${k}" data-i="${i}" data-k="sv-${k}-${i}" aria-label="${s}" title="${s}"`; };
      const del = armed === c && step === "del";
      const text = `<span class="svt" dir="auto">${esc(name(c))}</span>` + (armed === c ? `<span class="svi er">${esc(t(del ? "saved.sure" : "saved.replace"))}</span>` : c.bad ? "" : `<span class="svi">${esc([when(c), c.model].filter(Boolean).join(" · "))}</span>`);
      return `<li${c.id === chat().at.id ? ' class="on"' : ""}>` + (c.bad ? `<div class="svo">${text}</div>`
        : `<button type="button" class="svo" data-sv="open" data-i="${i}" data-k="sv-open-${i}"${c.id === chat().at.id ? ' aria-current="true"' : ""}>${text}</button><button type="button" class="svb" ${label("saved.export", "export")}>${DOWN}</button>`)
        + `<button type="button" class="svb del${del ? " armed" : ""}" ${label(del ? "saved.again" : "saved.delete", "del")}>${BIN}</button></li>`;
    }
    const say = (...what) => { said = what[0] ? what : null; draw(); };
    function draw() {
      if (!shown) return;
      const keep = part('[data-sv="keep"]'), all = part('[data-sv="all"]'), now = seen(), line = said || fault;
      keep.setAttribute("aria-checked", String(on())); keep.setAttribute("aria-disabled", String(!!fault && !on()));
      const text = line ? t(...line) : problem(), m = part(".svm");
      if (m.textContent !== text) m.textContent = text;
      // the row itself says it where it is seen: a line above the list would move the button from under the second press
      part(".svh").textContent = !armed ? "" : armed === ALL ? t("saved.againAll") : step === "open" ? t("saved.replace") : t("saved.again", { title: PICS.named([name(armed)]) });
      field.hidden = !rows.length; part(".svf").hidden = !rows.length || !!hits || !ask.hidden;      // beside results, "all" would be read as those
      keepFocus(rowsEl, () => { rowsEl.innerHTML = now.map(row).join("") || (fault ? "" : `<li class="nil">${esc(t(hits ? "saved.noMatch" : "saved.none"))}</li>`); });
      part(".svc").textContent = t("saved.count", { n: BTI18N.num(rows.length, 0) });
      all.textContent = t(armed === ALL ? "saved.againAll" : "saved.deleteAll"); all.classList.toggle("armed", armed === ALL);
    }
    async function refresh() {
      const mine = ++turn, words = field.value.trim();
      let next = [], ids = null, bad = null;
      try { next = await list(); if (words && next.length) ids = await find(words, () => mine === turn); } catch (e) { bad = why(e); }
      if (mine !== turn) return;
      if (armed && armed !== ALL) armed = next.find(c => c.id === armed.id) || null;
      rows = next; hits = ids; fault = bad; draw();
    }
    function disarm() { clearTimeout(timer); armed = null; }
    // a deletion, and opening a chat over one that is not saved, take a second press within four seconds
    function sure(what, k) {
      const yes = armed === what && step === k;
      disarm();
      if (yes) return true;
      armed = what; step = k; timer = setTimeout(() => { disarm(); draw(); }, 4000);
      say();
      return false;
    }
    // the chat on screen has lost its record: said at once, as a reload may bring nothing back
    function lost(at) { at.n = 0; if (on()) trouble = { at, what: ["saved.gone"] }; changed(); }
    async function wipe() {
      try { await clear(); ask.hidden = true; said = null; if (chat().at.id) lost(chat().at); } catch (e) { said = why(e); }
      await refresh(); box.focus();
    }
    async function drop(c) {
      const i = seen().indexOf(c);
      try { await remove(c.id); said = null; if (c.id === chat().at.id) lost(chat().at); } catch (e) { said = why(e); }
      await refresh();
      const left = rowsEl.querySelectorAll('[data-sv="del"]');      // the focus goes on to the chat beside it
      (left[Math.min(i, left.length - 1)] || box).focus();
    }
    async function get(c) {
      try {
        const got = await read(c.id);
        if (got && got.msgs) return got;
        if (got) { c.bad = true; say("saved.damaged"); } else { said = ["saved.missing"]; await refresh(); }
      } catch (e) { say(...why(e)); }
      return null;
    }
    // opening another chat would lose the one on screen
    async function loose() {
      await work;
      const all = await list().catch(() => []), now = chat();
      return now.msgs.length > 0 && !(safe(now) && all.some(c => c.id === now.at.id && !c.bad));
    }
    async function take(c) {
      const got = await get(c), at = chat().at;
      if (!got || !shown) return;
      const other = c.id !== at.id || got.rev !== at.rev;      // the one on screen stays, and a reply under way goes on
      if (other && await loose() && !sure(c, "open") || !shown) return;
      show(false);
      if (other) open(got.msgs, { id: c.id, rev: got.rev, n: got.msgs.length });
    }
    async function save(c) {
      const got = await get(c);
      if (!got) return;
      const d = new Date(c.updated), p = n => String(n).padStart(2, "0"), a = document.createElement("a");
      a.href = URL.createObjectURL(new Blob([markdown(c, got.msgs, t, when(c))], { type: "text/markdown" }));
      a.download = `basalt-chat-${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}.md`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 10000);
    }
    // the switch. Off stops the saving at once and then asks about what is there; on saves the chat on screen too
    async function flip() {
      disarm();
      const now = !on();
      if (now && fault) return say();
      try { if (now) localStorage.setItem(FLAG, "on"); else localStorage.removeItem(FLAG); } catch (e) { return say(...why(e)); }
      ask.hidden = true;
      const c = chat();
      if (now) keep(c.msgs, c.at, c.model, true); else trouble = null;
      say(); changed();
      if (now) return;
      await work;
      let some = false;
      try { some = (await list()).length > 0; } catch (_) { said = ["saved.remain"]; }
      if (on() || !shown) return;
      ask.hidden = !some; draw();
      if (some && box.contains(document.activeElement)) ask.focus();      // which reads the question out
    }
    // stores the conversation `msgs`, which goes on at `at`; `anew`: also when its record was deleted. One write after the other
    function keep(msgs, at, model, anew) {
      const copy = clean(msgs), n = chat().busy ? 0 : msgs.length;      // a reply under way is not held yet
      if (!on()) trouble = null;
      if (!on() || !copy || !copy.length) return work;
      writes++;
      return work = work.then(async () => {
        try {
          let r = await put(at, copy, model);
          if (r.gone && anew) r = await put({}, copy, model);
          if (r.off) return;
          if (!r.gone) Object.assign(at, { id: r.id, rev: r.rev, n });
          // that it became a second chat is said until the next message
          if (r.gone || r.forked) trouble = { at, what: [r.gone ? "saved.gone" : "saved.forked"] };
          else if (!trouble || trouble.what[0] !== "saved.forked" || copy.at(-1).role === "user") trouble = null;
        } catch (e) { trouble = on() ? { at, what: why(e) } : null; } finally { writes--; }
        changed();
        if (shown) await refresh();
      });
    }
    function show(v) {
      const held = box.contains(document.activeElement), b = part("[data-saved]");
      shown = v; box.hidden = !v; root.classList.toggle("svon", v); b.setAttribute("aria-expanded", String(v));
      disarm(); clearTimeout(wait); turn++; said = null; ask.hidden = true; field.value = ""; hits = null;
      if (v) { draw(); refresh(); box.focus(); } else { rowsEl.innerHTML = ""; if (held) b.focus(); }
    }
    box.addEventListener("click", e => {
      const b = e.target.closest("[data-sv]"), c = b && seen()[b.dataset.i];
      if (!b) return;
      const k = b.dataset.sv;
      if (k === "keep") flip();
      else if (k === "wipe") wipe();
      else if (k === "leave") { ask.hidden = true; draw(); part('[data-sv="keep"]').focus(); }
      else if (k === "all") { if (sure(ALL, k)) wipe(); }
      else if (k === "open") take(c);
      else if (k === "export") save(c);
      else if (k === "del" && sure(c, k)) drop(c);
    });
    field.addEventListener("input", () => { clearTimeout(wait); wait = setTimeout(refresh, 150); });
    window.addEventListener("storage", e => {      // flipped in another tab
      if (e.key !== FLAG) return;
      if (!on()) trouble = null;
      ask.hidden = true; changed(); draw();
    });
    return {
      keep, show, draw, shown: () => shown,
      // Escape: a search is emptied first, then the panel shuts; false when there is neither
      back() { if (!shown) return false; if (field.value) { field.value = ""; refresh(); } else show(false); return true; },
      // the messages stored at `at`, for a tab that kept only that; [] when they can't be read, which problem() tells, and `at` is then a new chat's
      async load(at) {
        let what;
        try {
          const got = await read(at.id);
          if (got && got.msgs) { at.rev = got.rev; at.n = got.msgs.length; return got.msgs; }
          what = [got ? "saved.damaged" : "saved.missing"];
        } catch (e) { what = why(e); }
        delete at.id; trouble = { at, what };
        return [];
      },
      holds: () => safe(chat()), problem,
    };
  }
  return { clean, titleOf, markdown, put, list, read, find, remove, clear, why, panel, BUTTON, PANEL, FLAG };
})();
if (typeof module !== "undefined") module.exports = BTSaved;
