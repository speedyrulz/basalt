"use strict";
/* The named API keys, a dialog the "..." menu opens: each key with its dates and use, a new one, and Revoke. It asks GET api/keys and
   posts to api/keys/create and api/keys/revoke. A new key is in `made` and on the page only until Done or the dialog's end: nothing
   stores it, and it is in no address. */
const BTKeys = (function () {
  const { $, esc, html, big, usd, num } = BTConsoleKit;
  const t = (k, p) => BTI18N.t(k, p);
  const isolated = name => `\u2068${name}\u2069`;              // a name inside a sentence keeps its own direction
  const date = s => BTI18N.date(s * 1000, { day: "numeric", month: "short", year: "numeric" });
  const moment = s => BTI18N.date(s * 1000, { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  const LEVELS = { "-1": "keys.urgent", 0: "keys.normal", 1: "keys.background" };      // the priorities the form offers; the API takes more
  let d = null, rows = null, unavailable = null, made = null, busy = false;
  let visit = 0, reading = 0;                                  // count openings and reads of the list: an answer to an earlier one is dropped

  async function ask(path, body) {
    const key = BTLock.key();
    const r = await fetch(path, { cache: "no-store", headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...(key ? { Authorization: `Bearer ${key}` } : {}) },
                                  ...(body ? { method: "POST", body: JSON.stringify(body) } : {}) });
    const refused = await BTLock.refusal(r);
    if (refused !== null) { BTLock.show(refused); throw new Error(t("monitor.serverNeedsApiKey")); }      // the lock screen waits under the dialog
    const got = await r.json().catch(() => null);
    if (!r.ok || !got) throw new Error(got?.error?.message || t("ui.errorStatus", { status: r.status }));
    return got;
  }

  /* ---- what the dialog shows ---- */
  function say(words, kind = "") {
    const m = $("#k-msg");
    m.textContent = words; m.className = "price-msg" + (kind ? " " + kind : "");
  }
  // a sentence whose {names} are code: the flags that make keys possible
  const withCode = (key, code) => Object.entries(code).reduce((h, [k, v]) => h.replace(`{${k}}`, () => `<code>${esc(v)}</code>`), esc(t(key)));
  function why() {
    if (!unavailable) return "";
    if (unavailable.code === "no_server_key") return withCode("keys.noServerKey", { flag: "--api-key" });
    return withCode("keys.noFile", { flag: "--keys-file", config: "--config" });
  }
  const used = u => `<li><bdi class="m">${esc(u.model)}</bdi><span>${esc(t("pricing.metaRequests", { n: big(u.requests) }))}</span><span>${esc(t("pricing.metaPromptOutput", { prompt: big(u.prompt), output: big(u.written) }))}</span>`
    + `${num(u.cost_usd) && u.cost_usd > 0 ? `<span>${usd(u.cost_usd)}</span>` : ""}</li>`;
  function row(k) {
    const last = Math.max(0, ...k.usage.map(u => u.last));
    const facts = [t("keys.created", { date: date(k.created) }), k.revoked === null ? "" : t("keys.revoked", { date: date(k.revoked) }), last ? t("keys.lastUse", { date: moment(last) }) : t("keys.noUse"),
                   !k.priority ? "" : LEVELS[k.priority] ? `${t("keys.priority")}: ${t(LEVELS[k.priority])}` : t("monitor.index.priority", { n: k.priority })];
    return `<li class="row"><div class="h"><bdi class="n" id="n-${esc(k.id)}">${esc(k.name)}</bdi>`
      + (k.revoked === null ? `<button type="button" class="price-ghost" id="r-${esc(k.id)}" data-id="${esc(k.id)}" aria-labelledby="r-${esc(k.id)} n-${esc(k.id)}"${busy ? " disabled" : ""}>${esc(t("keys.revoke"))}</button>` : "")
      + `</div><p>${facts.filter(Boolean).map(f => `<span>${esc(f)}</span>`).join("")}</p>${k.usage.length ? `<ul class="use">${k.usage.map(used).join("")}</ul>` : ""}</li>`;
  }
  function draw() {
    const open = !made && !!rows && !unavailable;
    $("#k-form").hidden = !open;
    for (const el of $("#k-form").elements) el.disabled = busy;
    $("#k-why").hidden = !unavailable; html($("#k-why"), why());
    $("#k-list").hidden = !!made || !!unavailable && !rows.length;
    if (!rows) { html($("#k-list"), ""); return; }
    const newest = [...rows].reverse(), active = newest.filter(k => k.revoked === null), past = newest.filter(k => k.revoked !== null);
    const unfolded = !!$("#k-list details")?.open;
    html($("#k-list"), (active.length ? `<ul>${active.map(row).join("")}</ul>` : unavailable ? "" : `<p class="nil">${esc(t("keys.none"))}</p>`)
      + (past.length ? `<details${unfolded ? " open" : ""}><summary>${esc(t("keys.revokedList", { n: past.length }))}</summary><ul>${past.map(row).join("")}</ul></details>` : ""));
  }
  function drawMade() {
    const host = $("#k-made");
    host.hidden = !made;
    if (!made) { host.replaceChildren(); return; }
    host.innerHTML = `<h4 id="k-made-t">${esc(t("keys.made", { name: isolated(made.name) }))}</h4><p id="k-made-n">${esc(t("keys.once"))}</p><code id="k-key"></code>`
      + `<div><button type="button" class="price-save" id="k-copy">${esc(t("monitor.copy"))}</button><button type="button" class="price-ghost" id="k-done">${esc(t("keys.done"))}</button></div>`;
    $("#k-key").textContent = made.key;
    $("#k-copy").onclick = copy;
    $("#k-done").onclick = async () => { if (await leave()) { forget(); $("#k-name").focus(); } };
  }
  function forget() { made = null; drawMade(); say(""); draw(); }

  /* ---- what it does ---- */
  async function load() {
    const mine = ++reading;
    try {
      const got = await ask("api/keys");
      if (mine !== reading) return;
      rows = got.keys; unavailable = got.unavailable;
    } catch (e) { if (mine === reading) say(e.message, "err"); }
    if (mine === reading) draw();
  }
  // one change at a time; its failure is said, and the list read again, since an answer that got lost may have changed it
  async function change(path, body, then) {
    const mine = visit;
    busy = true; say(""); draw();
    try {
      const got = await ask(path, body);
      if (mine === visit) then(got);
    } catch (e) { if (mine === visit) say(e.message, "err"); }
    if (mine !== visit) return;
    busy = false;
    await load();
  }
  async function create(e) {
    e.preventDefault();
    if (busy) return;
    const field = $("#k-name"), name = field.value.trim();
    const wrong = !name ? "keys.needName" : rows.some(k => k.revoked === null && k.name === name) ? "keys.taken" : "";
    if (wrong) { say(t(wrong), "err"); field.focus(); return; }
    await change("api/keys/create", { name, priority: Number($("#k-prio").value) }, got => {
      field.value = ""; $("#k-prio").value = "0";
      made = { name: got.name, key: got.key, copied: false };
      drawMade(); $("#k-copy").focus();
    });
    if (d.open && !made) field.focus();
  }
  async function revoke(id) {
    const key = rows.find(k => k.id === id);
    if (busy || !key) return;
    const name = isolated(key.name);
    if (!await BTViews.console.confirm({ title: "keys.revokeName", params: { name }, note: "keys.revokeNote", yes: "keys.revoke", no: "keys.keep" }) || !d.open) return;
    await change("api/keys/revoke", { id }, () => say(t("keys.revokedNow", { name }), "ok"));
    if (d.open) ($(`#r-${id}`) || $("#k-list")).focus();        // the button went with its key
  }
  async function copy() {
    const own = made, ok = await BTBar.copy(own.key);
    if (made !== own) return;
    $("#k-copy").focus();
    if (!ok) { getSelection().selectAllChildren($("#k-key")); say(t("keys.copyFailed"), "err"); return; }
    own.copied = true; say(t("monitor.copied"), "ok");
  }
  // whether what is on screen may go: not while a change is on its way, and a key not yet copied asks first
  async function leave() {
    if (busy) return false;
    return !made || made.copied || BTViews.console.confirm({ title: "keys.leave", note: "keys.leaveNote", yes: "keys.leaveYes", no: "keys.leaveNo" });
  }
  async function close() { if (await leave()) d.close(); }

  function build() {
    d = document.createElement("dialog"); d.id = "keys-dlg"; d.className = "price keys";
    d.setAttribute("aria-labelledby", "k-title");
    d.innerHTML = `<div class="price-head"><h3 id="k-title" data-i18n="keys.title"></h3><p data-i18n="keys.lede"></p></div><p class="why" id="k-why" hidden></p>`
      + `<form id="k-form" hidden><label class="price-f"><span data-i18n="keys.name"></span><span class="price-in"><input id="k-name" type="text" dir="auto" maxlength="64" autocomplete="off" spellcheck="false"></span></label><label class="price-f lvl"><span data-i18n="keys.priority"></span><span class="price-in"><select id="k-prio">${Object.entries(LEVELS).sort((a, b) => a[0] - b[0]).map(([n, k]) => `<option value="${n}"${n === "0" ? " selected" : ""} data-i18n="${k}"></option>`).join("")}</select></span></label><button class="price-save" data-i18n="keys.create"></button></form>`
      + `<section id="k-made" role="group" aria-labelledby="k-made-t" aria-describedby="k-made-n" hidden></section><div id="k-list" tabindex="-1"></div>`
      + `<div class="price-foot"><span class="price-msg" id="k-msg" role="status"></span><span class="grow"></span><button type="button" class="price-ghost" id="k-close" autofocus data-i18n="topbar.close"></button></div>`;
    BTI18N.apply(d);
    document.body.append(d);
    $("#k-form").onsubmit = create;
    $("#k-close").onclick = close;
    $("#k-list").onclick = e => { const b = e.target.closest("[data-id]"); if (b) revoke(b.dataset.id); };
    $("#k-made").addEventListener("copy", () => { if (made && String(getSelection()).includes(made.key)) made.copied = true; });       // copied by hand
    d.onclick = e => { if (e.target === d) close(); };
    // Escape is taken before the browser sees it: a browser lets a page refuse only the first of several close requests in a row. The
    // focus may be on the page itself, as while a change disables the form, so the document listens
    document.addEventListener("keydown", e => {
      if (e.key !== "Escape" || !d.open || e.isComposing || $("#ask-dlg")?.open) return;
      e.preventDefault(); e.stopPropagation(); close();
    }, true);
    d.oncancel = e => { e.preventDefault(); close(); };            // the other close requests, such as Back on a phone
    d.onclose = () => {
      if (d.open) return;                                          // opened again meanwhile
      $("#ask-dlg")?.close("");                                    // a question about what is gone
      clear();
      // the bar may have redrawn the button that opened it
      document.querySelector(document.body.classList.contains("locked") ? "#key" : '#top [data-k="more"]')?.focus();
    };
  }
  // nothing of one opening is left for the next one, or on the page between them
  function clear() {
    visit++; reading++; busy = false; rows = unavailable = null; $("#k-name").value = ""; $("#k-prio").value = "0";
    forget();
  }
  BTI18N.onChange(() => { if (d?.open) { draw(); drawMade(); } });
  function open() {
    if (!d) build();
    clear();
    d.showModal();
    load();
  }
  return { open };
})();
