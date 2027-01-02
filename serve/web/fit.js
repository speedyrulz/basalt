"use strict";
/* "Will it fit?": the engine's estimate of a start before it is made (POST api/fit, serve/fit.py), opened from the foot of the model
   menu. The person picks an entry of the config or an unused pack, a context and a KV type; the answer is the verdict, what goes on each card
   and in RAM, and the largest context of every KV type. "Use these settings" opens the change in the config editor, where Save writes it.
   The engine's own words are shown as they come, in English. */
const fitEsc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fitGib = bytes => `${(bytes / 2 ** 30).toFixed(1)} GiB`;
const fitNum = n => n.toLocaleString("en-US");
const fitIso = s => `\u2068${s}\u2069`;      // a figure keeps its own order inside a right-to-left sentence

// what goes on one card, as [key, bytes]: the parts of `used`, each of them more than nothing
function fitParts(c) {
  return [["fit.weights", c.weights], ["fit.kvNow", c.kv.bytes], ["fit.buffers", c.workspace + c.runtime], ["fit.vision", c.vision],
    ["fit.experts", c.experts.bytes]].filter(p => p[1] > 0);
}
// and in RAM: of the experts an upper bound, as one that is on a card may need no copy
function fitHostParts(h) {
  return [["fit.expertsMost", h.expert_bytes], ["fit.ple", h.ple], ["fit.pinned", h.pinned]].filter(p => p[1] > 0);
}
// the change that makes a start the planned one, and the command-line flags that would overrule it: `fixed` is their values by key
function fitChange(memory, hasKv, fixed) {
  const want = { "max-context": memory.context, ...(hasKv ? { kv: memory.kv } : {}) };
  return { changes: Object.fromEntries(Object.entries(want).filter(([k]) => !(k in fixed))),
    blocked: Object.keys(want).filter(k => k in fixed && String(want[k]) !== String(fixed[k])) };
}
// the fields of a start as its choice comes: its context, and no KV type. The one that is set is named in the field and never sent, for
// a shared one is left out of a model that has none, and a sent one is not
const fitFields = row => ({ context: String(row.context ?? ""), kv: "" });
const fitBody = (start, context, kv) => ({ ...start, ...(context ? { context: +context } : {}), ...(kv ? { kv } : {}) });
// the key of a verdict's words. `ram` is also the engine's word for a start with every expert on the cards, where the context takes the room of some later
function fitVerdict(m) {
  const sum = k => (m.cards || []).reduce((n, c) => n + c.experts[k], 0), all = m.experts.total;
  if (m.verdict === "ram" && all > 0 && sum("count") >= all && sum("full") < all) return "fit.ramLater";
  return { fits: "fit.fits", ram: "fit.ram" }[m.verdict] || "fit.no";
}
const fitRow = (label, value, cls = "") => `<tr${cls}><th scope="row">${fitEsc(label)}</th><td class="r"><bdi dir="ltr">${fitEsc(value)}</bdi></td></tr>`;
// one card's block, or the RAM's: `parts` are bytes by key, `more` the rows under their total, as [key, text]
function fitMemory(title, takes, used, free, parts, more, t, note = "") {
  const share = Math.min(100, Math.max(0, free > 0 ? used / free * 100 : 100));
  return `<section class="fm"><h3><bdi>${fitEsc(title)}</bdi></h3><p class="fq">${fitEsc(t(takes, { used: fitIso(fitGib(used)), free: fitIso(fitGib(free)) }))}</p>`
    + `<div class="sbar" aria-hidden="true"><i style="width:${share.toFixed(1)}%"></i></div>`
    + `<table class="mini"><caption class="sr">${fitEsc(title)}</caption><tbody>${parts.map(([k, v]) => fitRow(t(k), fitGib(v))).join("")}`
    + `${fitRow(t("fit.total"), fitGib(used), ' class="sum"')}${more.map(([k, v]) => fitRow(t(k), v)).join("")}</tbody></table>${note && `<p class="fn">${fitEsc(note)}</p>`}</section>`;
}
// the whole answer as markup; t: a key's words
function fitAnswer(a, t) {
  const m = a.memory, head = (kind, key, why) => `<h3 class="fv ${kind}"><svg viewBox="0 0 10 11" aria-hidden="true"><path d="M5 .3l4.5 2.6v5.2L5 10.7.5 8.1V2.9z"/></svg>${fitEsc(t(key))}</h3>`
    + (why ? `<p class="fw"><bdi dir="auto">${fitEsc(why)}</bdi></p>` : "");
  const notes = [a.warning, ...(a.notes || [])].filter(Boolean).map(n => `<p class="fn"><bdi dir="auto">${fitEsc(n)}</bdi></p>`).join("");
  if (!m) return head("idle", "fit.unknown", a.memory_reason) + notes;
  const key = fitVerdict(m), kind = { fits: "ok", ram: "warn" }[m.verdict] || "bad";
  const held = !a.loaded ? [] : [[a.loaded.vram_mib, "fit.vramFree", "fit.vramUnread"], [a.loaded.ram_mib, "fit.ramFree", "fit.ramUnread"]]
    .filter(h => h[0] !== 0).map(([mib, free, unread]) => mib === null ? `<p class="fn hot">${fitEsc(t(unread))}</p>` : `<p class="fn">${fitEsc(t(free, { size: fitIso(fitGib(mib * 2 ** 20)) }))}</p>`);
  for (const [names, words] of a.loaded ? [[a.loaded.stays, "fit.loadedStays"], [a.loaded.parks, "fit.loadedParks"]] : [])
    if (names.length) held.push(`<p class="fn">${fitEsc(t(words, { models: names.map(fitIso).join(", ") }))}</p>`);
  const name = c => { const card = (a.cards || [])[c.device] || {}; return `GPU ${card.visible ?? c.device}${card.name ? `, ${card.name}` : ""}`; };
  const count = n => `${fitNum(n)} / ${fitNum(m.experts.total)}`, experts = c => c.experts.count ? [["fit.expertsNow", count(c.experts.count)], ["fit.expertsFull", count(c.experts.full)]] : [];
  const cards = (m.cards || []).map(c => fitMemory(name(c), "fit.takes", c.used, c.free, fitParts(c), [["fit.kvFull", fitGib(c.kv.full)], ...experts(c), ["fit.reserve", fitGib(c.reserve)]], t));
  const h = m.host, most = h && h.expert_bytes > 0;
  const host = h && h.total ? [fitMemory(t("fit.host"), most ? "fit.takesMax" : "fit.takes", h.total, h.available, fitHostParts(h), [], t, most ? t("fit.expertsCopy") : "")] : [];
  const kvs = Object.entries(m.largest_context || {}), exp = (a.kv || {}).experimental || [];
  const cell = (kv, n) => `<td class="r">${n ? `<button type="button" data-kv="${fitEsc(kv)}" data-n="${n}" aria-label="${fitEsc(t("fit.take", { context: fitNum(n), kv }))}">${fitNum(n)}</button>` : fitEsc(t("fit.none"))}</td>`;
  const largest = !kvs.length ? "" : `<section class="fl"><table class="mini"><caption>${fitEsc(t("fit.largest"))}</caption><thead><tr><th scope="col">${fitEsc(t("fit.kv"))}</th><th scope="col" class="r">${fitEsc(t("fit.starts"))}</th><th scope="col" class="r">${fitEsc(t("fit.stays"))}</th></tr></thead><tbody>`
    + `${kvs.map(([kv, n]) => `<tr><th scope="row"><bdi>${fitEsc(kv)}</bdi>${exp.includes(kv) ? ` <small>${fitEsc(t("fit.experimental"))}</small>` : ""}</th>${cell(kv, n.starts)}${cell(kv, n.fits)}</tr>`).join("")}</tbody></table></section>`;
  return head(kind, key, m.why) + `<p class="fn">${fitEsc(t("fit.for", { kv: fitIso(m.kv || "-"), context: fitIso(fitNum(m.context)) }))}</p>${held.join("")}${notes}<div class="fg">${cards.join("")}${host.join("")}</div>${largest}`;
}
if (typeof module !== "undefined") module.exports = { fitGib, fitParts, fitHostParts, fitChange, fitFields, fitBody, fitVerdict, fitAnswer };

const BTFit = typeof document === "undefined" ? null : (function () {
  const t = (k, p) => BTI18N.t(k, p), $ = s => host.querySelector(s);
  let host = null, uncover = null, list = null, ctl = null;
  let pick = "", context = "", kv = "";       // the fields: an option's value, and as typed
  let got = null, error = "", busy = false, add = null;     // the last answer, { ...answer, pick }; `add`: what to add by hand
  const formats = new Map();                  // each start's KV types, once the engine named them

  async function post(url, body, signal) {
    const r = await fetch(url, { method: "POST", signal, headers: { "Content-Type": "application/json", ...BTChat.auth() }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error((j.error || {}).message || `HTTP ${r.status}`);
    return j;
  }
  const chosen = () => { const [kind, i] = pick.split(":"); return kind === "pack" ? { pack: list.packs[i] } : { model: list.models[i].model }; };
  const fields = () => JSON.stringify([pick, context.trim(), kv]);
  const fresh = () => got && got.asked === fields();

  // the work under way ends: with the connection the server ends its dry run too
  const stop = () => { if (ctl) ctl.abort(); ctl = null; };
  async function work(body, then) {
    stop();
    const me = ctl = new AbortController();
    busy = true; error = ""; add = null; draw();
    try { const r = await post(...body, me.signal); if (ctl === me) { busy = false; then(r); } }
    catch (e) { if (ctl === me) { busy = false; error = e.message; } }
    if (ctl === me) { draw(); if (error) $(".fs").scrollIntoView({ block: "nearest" }); }
  }
  const load = () => work(["api/fit", {}], r => { list = r; const first = list.models.findIndex(m => m.model === (BTBar.model() || "")); choose(`model:${Math.max(0, first)}`); form(); $("#fit-model").focus(); });
  const row = () => pick.startsWith("model:") ? list.models[pick.slice(6)] : { context: list.fixed["max-context"], kv: list.fixed.kv };
  function choose(value) { pick = value; ({ context, kv } = fitFields(row())); }
  function check() {
    if (busy || !list) return;
    const asked = fields(), n = context.trim(), from = pick;
    if (n && !/^[1-9]\d{0,9}$/.test(n)) { error = t("fit.badContext"); add = null; draw(); $("#fit-context").focus(); return; }
    got = null;
    work(["api/fit", fitBody(chosen(), n, kv)], r => {
      got = { ...r, asked };
      if (r.kv) { formats.set(from, r.kv); kinds(); }
    });
  }
  const change = () => fitChange(got.memory, !!got.kv, list.fixed);
  function usable() {
    if (busy || !fresh() || !got.memory || got.memory.verdict === "no") return false;
    const c = change();
    return !c.blocked.length && (pick.startsWith("pack:") || Object.keys(c.changes).length > 0);
  }
  // nothing is written here: the editor shows the lines, and its Save writes them
  function use() {
    const c = chosen(), { changes } = change();
    work(["api/salty/propose", c.pack ? { target: "new", changes: { model: c.pack, ...changes } } : { target: c.model, changes }], p => {
      if (p.paste) { add = p; return; }
      close(); BTConfig.open({ says: "fit.suggests", card: { p, state: "open" } });
    });
  }

  /* ---- drawing: the fields stay as they are while the answer under them changes ---- */
  function kinds() {
    const known = formats.get(pick) || { supported: [], experimental: [] }, all = [...new Set([...known.supported, ...(kv ? [kv] : [])])];
    $("#fit-kv").innerHTML = `<option value="">${fitEsc(row().kv ? t("fit.asSet", { kv: fitIso(row().kv) }) : t("fit.default"))}</option>` + all.map(k => `<option value="${fitEsc(k)}"${k === kv ? " selected" : ""}>${fitEsc(k)}${known.experimental.includes(k) ? ` (${fitEsc(t("fit.experimental"))})` : ""}</option>`).join("");
  }
  function form() {
    const opt = (kind, name, i) => `<option value="${kind}:${i}"${pick === `${kind}:${i}` ? " selected" : ""}>${fitEsc(name)}</option>`, close = fitEsc(t("fit.close"));
    const packs = list ? list.packs.map((p, i) => opt("pack", p.split(/[/\\]/).pop(), i)).join("") : "";
    host.innerHTML = `<section class="fit" role="dialog" aria-modal="true" aria-labelledby="fit-h" tabindex="-1"><div class="fh"><h2 id="fit-h">${fitEsc(t("fit.title"))}</h2>`
      + `<button type="button" class="xb" data-f="close" title="${close}" aria-label="${close}"><svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg></button></div><p class="fn">${fitEsc(t("fit.about"))}</p>`
      + (!list ? "" : `<form novalidate><label class="wide"><span>${fitEsc(t("fit.model"))}</span><select id="fit-model"><optgroup label="${fitEsc(t("fit.entries"))}">${list.models.map((m, i) => opt("model", m.model, i)).join("")}</optgroup>`
        + `${packs ? `<optgroup label="${fitEsc(t("fit.packs"))}">${packs}</optgroup>` : ""}</select></label>`
        + `<label><span>${fitEsc(t("fit.context"))}</span><input id="fit-context" inputmode="numeric" autocomplete="off" dir="ltr" placeholder="${fitEsc(t("fit.default"))}"></label>`
        + `<label><span>${fitEsc(t("fit.kv"))}</span><select id="fit-kv"></select></label><button class="btn" id="fit-go"></button></form>`)
      + `<p class="fs" role="status"></p><div class="fa"></div><div class="ff"></div></section>`;
    if (list) { $("#fit-context").value = context; kinds(); }
    draw();
  }
  function draw() {
    if (!host) return;
    const go = $("#fit-go"), put = (el, h) => { if (el._h !== h) { el.innerHTML = h; el._h = h; } };
    if (go) { go.textContent = t("fit.check"); go.setAttribute("aria-disabled", String(busy)); }
    put($(".fa"), got ? fitAnswer(got, t) : "");
    const blocked = got && got.memory && fresh() ? change().blocked : [];
    const say = busy ? t("fit.checking") : error || (got && !fresh() ? t("fit.stale") : blocked.length ? blocked.map(key => t("chat.cfgCliWins", { key })).join(" ") : got ? t(got.memory ? fitVerdict(got.memory) : "fit.unknown") : "");
    const shown = busy || error || got && (!fresh() || blocked.length);      // the verdict is on screen already: the line only says it aloud
    const line = $(".fs"); line.className = `fs${error ? " bad" : ""}${shown ? "" : " sr"}`; put(line, `<bdi dir="auto">${fitEsc(say)}</bdi>`);
    const on = $(".ff").contains(document.activeElement);
    put($(".ff"), add ? `<p class="fn">${fitEsc(t(add.paste === "no-file" ? "chat.cfgNoFile" : "cfg.readOnly"))}</p><pre dir="ltr" tabindex="0">${fitEsc(add.add)}</pre>`
      : got && got.memory ? `<button type="button" class="btn" data-f="use"${usable() ? "" : ' aria-disabled="true"'}>${fitEsc(t("fit.use"))}</button>` : "");
    if (on && !$(".ff").contains(document.activeElement)) ($(".ff").querySelector("button, pre") || $(".fit")).focus();
  }
  function onClick(e) {
    const b = e.target.closest("button");
    if (!b || b.getAttribute("aria-disabled") === "true") return;
    if (b.dataset.f === "close") close();
    else if (b.dataset.f === "use") use();
    else if (b.dataset.n) { context = b.dataset.n; kv = b.dataset.kv; $("#fit-context").value = context; kinds(); add = null; draw(); $("#fit-go").focus(); }
  }
  function onInput(e) {
    if (e.target.id === "fit-model") { choose(e.target.value); $("#fit-context").value = context; kinds(); }
    else if (e.target.id === "fit-context") context = e.target.value;
    else if (e.target.id === "fit-kv") kv = e.target.value;
    error = ""; add = null; draw();
  }
  const onKey = e => { if (e.key === "Escape" && host && !e.isComposing) { e.preventDefault(); e.stopPropagation(); close(); } };
  function close() {
    if (!host) return;
    stop(); document.removeEventListener("keydown", onKey, true);
    host.remove(); host = list = got = null; busy = false; error = ""; add = null; uncover();
  }
  function open() {
    close();
    host = document.createElement("div"); host.className = "scrim fits";
    document.body.append(host); uncover = coverPage(host);
    host.addEventListener("mousedown", e => { if (e.target === host) close(); });
    host.addEventListener("click", onClick); host.addEventListener("input", onInput);
    host.addEventListener("submit", e => { e.preventDefault(); check(); });
    host.addEventListener("keydown", e => { if (e.key !== "Escape") e.stopPropagation(); });     // the page's own keys rest
    document.addEventListener("keydown", onKey, true);
    form(); $(".fit").focus({ preventScroll: true });
    load();
  }
  BTI18N.onChange(() => { if (host) form(); });
  return { open, close };
})();
