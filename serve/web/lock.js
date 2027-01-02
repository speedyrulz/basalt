"use strict";
/* The locked screen, one copy for the Console and the Requests views: while the server asks for a key and the browser has none (or a
   wrong one) the page body is replaced by one centred panel over the Share card's contour terrain (share.js's lockTerrain).
   BTLock.init(onKey) once; BTLock.key() is the key both views and the stream read (kept in sessionStorage where the browser allows it); BTLock.refusal(response) says whether an answer asks for another key, BTLock.show(note) opens the panel with what it said, BTLock.hide() when data flows. */
const BTLock = (function () {
  const t = (k, p) => BTI18N.t(k, p);
  const EYE = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>`;
  const EYE_OFF = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/><path d="M4 4l16 16"/></svg>`;
  const LOCK = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>`;
  const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  let host = null, onKey = null, shown = false, note = "", resize = 0, typed = null;
  const key = () => { if (typed !== null) return typed; try { return sessionStorage.getItem("basalt.key") || ""; } catch (_) { return ""; } };
  const keep = k => { typed = k; try { sessionStorage.setItem("basalt.key", k); } catch (_) { /* private mode: kept for this page only */ } };

  // what the panel holds besides its words: the typed key, whether it shows, and where the focus is
  function build(saved) {
    const [pre, post] = t("lock.hint", { flag: "\u0001" }).split("\u0001");
    host.innerHTML = `<div class="lk"><canvas aria-hidden="true"></canvas><form autocomplete="off">`
      + `<div class="k">${LOCK}<span>${esc(t("lock.label"))}</span></div><h1>${esc(t("lock.title"))}</h1>`
      + `<p>${esc(pre)}<code>--api-key</code>${esc(post)}</p>`
      + `<div class="field"><div class="inp${note ? " bad" : ""}"><input id="key" type="password" autocomplete="off" spellcheck="false" aria-label="${esc(t("lock.label"))}" placeholder="${esc(t("lock.placeholder"))}">`
      + `<button type="button" id="lk-eye" aria-label="${esc(t("lock.show"))}" title="${esc(t("lock.show"))}">${EYE}</button></div>`
      + `<button class="btn">${esc(t("lock.connect"))}</button></div>`
      + `<div class="note" role="alert">${note ? esc(t(note)) : ""}</div></form></div>`
      + `<footer class="foot">${esc(location.host)}</footer>`;
    const input = host.querySelector("#key"), eye = host.querySelector("#lk-eye");
    const reveal = on => {
      input.type = on ? "text" : "password";
      eye.innerHTML = on ? EYE_OFF : EYE; eye.setAttribute("aria-label", t(on ? "lock.hide" : "lock.show")); eye.title = t(on ? "lock.hide" : "lock.show");
    };
    eye.onclick = () => { reveal(input.type === "password"); input.focus(); };
    if (saved) { input.value = saved.value; reveal(saved.shown); }
    input.oninput = () => { host.querySelector(".inp").classList.remove("bad"); host.querySelector(".note").textContent = ""; };
    host.querySelector("form").onsubmit = e => {
      e.preventDefault();
      const k = input.value.trim();
      if (/[^\x00-\xff]/.test(k)) return show("lock.refused");     // no header can carry it, so no server can take it
      if (k) { keep(k); if (onKey) onKey(k); }
    };
    lockTerrain(host.querySelector("canvas"));
    if (!saved || saved.focus) input.focus();
  }

  function init(handler) {
    onKey = handler;
    window.addEventListener("resize", () => {
      clearTimeout(resize);
      resize = setTimeout(() => { if (shown) lockTerrain(host.querySelector("canvas")); }, 150);
    });
  }
  // a language switch while the panel is up: the same panel in the new words, with the typed key and the focus kept
  BTI18N.onChange(() => {
    if (!shown) return;
    const input = host.querySelector("#key");
    build({ value: input.value, shown: input.type === "text", focus: host.contains(document.activeElement) });
  });
  // whether the server turned a request down for its key: what the panel says of that key (a dictionary key, "" when none was sent), else null
  async function refusal(r) {
    if (r.status === 401) return key() ? "lock.refused" : "";
    if (r.status !== 403) return null;
    const said = await r.clone().json().catch(() => null);
    return said?.error?.code === "admin_key_required" ? "keys.locked" : null;
  }
  function show(said) {
    note = said;
    if (shown) {   // a refused key on the open panel: keep the terrain and what was typed
      host.querySelector(".inp").classList.toggle("bad", !!note);
      host.querySelector(".note").textContent = note ? t(note) : "";
      return;
    }
    host = document.getElementById("lock");
    shown = true; host.hidden = false; document.body.classList.add("locked"); build();
  }
  function hide() {
    if (!shown) return;
    const held = host.contains(document.activeElement);
    shown = false; host.hidden = true; host.replaceChildren(); document.body.classList.remove("locked");
    if (held) document.querySelector("main:not([hidden])")?.focus({ preventScroll: true });
  }
  return { init, refusal, show, hide, key };
})();
