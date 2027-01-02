"use strict";
/* Auto-tune: a few drafting settings of one configured model measured on this machine (POST api/tune, serve/tune.py), opened from the foot
   of the model menu. The run is the server's: this dialog starts and stops it and reads how it goes, and closing it ends nothing. It shows
   every run, which tests of the fastest setting got faster, and opens the change in the config editor, where Save writes it.
   The server's own reasons are shown as they come, in English. */
const tuneEsc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const tuneIso = s => `\u2068${s}\u2069`;      // a figure keeps its own order inside a right-to-left sentence
const TUNE_TESTS = ["conv", "struct", "prose"];
const tuneBusy = job => !!job && ["starting", "measuring", "restoring"].includes(job.phase);
const tuneName = (r, t) => r.key ? tuneIso(`${r.key} ${r.value}`) : t("tune.now");

// what came of a run that is done
const tuneFound = (job, t) => t(job.verdict ? "tune.best" : "tune.none", { model: tuneIso(job.model), ...(job.verdict && { setting: tuneName(job.verdict, t) }) });
// the line that says where the run is
function tuneLine(job, t) {
  if (!job) return "";
  if (job.stopping && job.phase !== "restoring") return t("tune.stopping");
  const words = { starting: "tune.starting", restoring: "tune.restoring" }[job.phase];
  if (words) return t(words);
  if (job.phase === "stopped") return t("tune.stopped", { model: tuneIso(job.model) });
  if (job.phase === "failed") return t("tune.failed", { model: tuneIso(job.model), error: tuneIso(job.error) });
  if (job.phase === "done") return tuneFound(job, t);
  return job.current ? t("tune.running", { n: Math.min(job.runs.length + 1, job.total), total: job.total, setting: tuneName(job.current, t) }) : t("tune.starting");
}
// each test's difference to the present settings, a number only where it is more than noise
const tuneChanges = (changes, t) => `<ul>${TUNE_TESTS.map(k => [k, changes[k]]).map(([k, c]) => `<li${c.clear && c.change > 0 ? ' class="up"' : ""}>`
  + `${tuneEsc(t(!c.clear ? "tune.same" : c.change > 0 ? "tune.faster" : "tune.slower", { test: t(`bench.${k}`), pct: tuneIso(`${Math.abs(Math.round(c.change * 100))}%`) }))}</li>`).join("")}</ul>`;
// which tests the fastest setting is faster on and which it is not, or why there is none
function tuneVerdict(job, t) {
  const v = job.verdict, p = s => `<p>${tuneEsc(s)}</p>`;
  return `<h3 class="fv ${v ? "ok" : "idle"}"><svg viewBox="0 0 10 11" aria-hidden="true"><path d="M5 .3l4.5 2.6v5.2L5 10.7.5 8.1V2.9z"/></svg><span>${tuneEsc(tuneFound(job, t))}</span></h3>`
    + (job.changed ? p(t("tune.changed", { model: tuneIso(job.model) })) : "")
    + (v ? tuneChanges(v.changes, t) + (TUNE_TESTS.some(k => !v.changes[k].clear) ? p(t("tune.only")) : "")
      : p(t(job.compared ? "tune.noneWhy" : "tune.noneRan")) + job.mixed.map(m => p(t("tune.mixed", { setting: tuneName(m, t) })) + tuneChanges(m.changes, t)).join(""));
}
// every run in the order it ran; where the engine put the experts has a column when it was not the same each time
function tuneRuns(job, t) {
  if (!job.runs.length) return "";
  const best = job.verdict || {}, num = n => n == null ? "-" : n.toLocaleString("en-US", { maximumFractionDigits: 0 });
  const held = k => [...new Set(job.runs.filter(r => r.experts).map(r => r.experts[k]))], vram = held("vram");
  const places = [["vram", "hardware.expertsInVram"], ["ssd", "tune.ssd"]].filter(([k]) => held(k).length > 1);
  const cols = [...TUNE_TESTS.map(k => [t(`bench.${k}`), r => r[k]]), ...places.map(([k, name]) => [t(name), r => r.experts[k]])];
  const rows = job.runs.map(r => `<tr${r.key && r.key === best.key && r.value === best.value ? ' class="sum"' : ""}><th scope="row">${r.key ? `<bdi dir="ltr">${tuneEsc(`${r.key} ${r.value}`)}</bdi>` : tuneEsc(t("tune.now"))}</th>`
    + (r.error ? `<td colspan="${cols.length}"><bdi dir="auto">${tuneEsc(r.error)}</bdi></td>` : cols.map(([, of]) => `<td class="r">${num(of(r))}</td>`).join("")) + "</tr>").join("");
  const notes = [t("tune.how"), places.length ? t("tune.moved") : vram[0] ? t("tune.sameVram", { n: tuneIso(num(vram[0])) }) : "", job.power.length ? t("tune.power", { power: tuneIso(job.power.join(", ")) }) : ""];
  const name = tuneEsc(t("tune.runs", { model: tuneIso(job.model) }));
  return `<div class="tw"${places.length ? ` role="group" tabindex="0" aria-label="${name}"` : ""}><table class="mini"><caption>${name}</caption><thead><tr><th scope="col">${tuneEsc(t("tune.setting"))}</th>${cols.map(([name]) => `<th scope="col" class="r">${tuneEsc(name)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`
    + `<p class="fn">${tuneEsc(notes.filter(Boolean).join(" "))}</p>`;
}
// the whole report: once it is over what came of it and when it was, then the runs so far. `tag`: the language of the time
function tuneReport(job, t, tag) {
  if (!job) return "";
  const lost = job.restore_error ? `<p class="bad">${tuneEsc(t("tune.notBack", { error: tuneIso(job.restore_error) }))}</p>` : "";
  const left = job.phase !== "measuring" || job.stopping ? "" : `<p class="fn">${job.left_s ? `${tuneEsc(t("tune.left", { min: tuneIso(Math.max(1, Math.round(job.left_s / 60))) }))} ` : ""}${tuneEsc(t("tune.goesOn"))}</p>`;
  const when = tuneBusy(job) ? "" : `<p class="fn">${tuneEsc(t("tune.when", { time: tuneIso(new Date(job.since * 1000).toLocaleString(tag, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })) }))}</p>`;
  return lost + left + (job.phase === "done" ? tuneVerdict(job, t) : "") + when + tuneRuns(job, t);
}
if (typeof module !== "undefined") module.exports = { tuneBusy, tuneLine, tuneReport };

const BTTune = typeof document === "undefined" ? null : (function () {
  const t = (k, p) => BTI18N.t(k, p), $ = s => host.querySelector(s), POLL_MS = 2000;
  let host = null, uncover = null, timer = 0, ctl = null, acting = false;
  let models = null, pick = "", job = null, error = "", add = null;    // `add`: the change to make by hand
  let broken = false;      // the config file has an error, so the server can't list its models

  async function post(url, body) {
    const r = await fetch(url, { method: "POST", signal: ctl.signal, headers: { "Content-Type": "application/json", ...BTChat.auth() }, body: JSON.stringify(body) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error((j.error || {}).message || `HTTP ${r.status}`);
    return j;
  }
  // a press takes the place of a look under way, never of another press; a run that goes on is looked at again after each
  async function send(url, body, then) {
    const press = Object.keys(body).length > 0;
    if (press && acting) return;
    clearTimeout(timer);
    if (ctl) ctl.abort();
    const me = ctl = new AbortController();
    if (press) { acting = true; error = ""; add = null; }
    try { const r = await post(url, body); if (ctl === me) then(r); }
    catch (e) { if (ctl === me) error = e.message; }
    if (ctl !== me) return;
    acting = false; draw();
    if (tuneBusy(job) || broken) timer = setTimeout(look, POLL_MS);
  }
  const look = () => send("api/tune", {}, r => {
    job = r.job; broken = !!r.error; error = !tuneBusy(job) && r.error || "";
    const list = tuneBusy(job) && !r.models.includes(job.model) ? [job.model, ...r.models] : r.models;     // its Stop stays, whatever the file says
    if (models && models.join("\n") === list.join("\n")) return;
    models = list;
    pick = [tuneBusy(job) && job.model, pick, job && job.model, BTBar.model()].find(m => models.includes(m)) || models[0] || ""; form();
  });
  const start = () => { if (!tuneBusy(job)) send("api/tune", { model: pick }, r => { job = r.job; }); };
  const stop = () => send("api/tune", { stop: true }, r => { job = r.job; });
  const usable = () => !!job && job.phase === "done" && !!job.verdict && !job.changed && !add;
  // nothing is written here: the editor shows the line, and its Save writes it
  const use = () => send("api/salty/propose", { target: job.model, changes: { [job.verdict.key]: job.verdict.value } }, p => {
    if (p.paste) { add = p; return; }
    close(); BTConfig.open({ says: "tune.suggests", card: { p, state: "open" } });
  });

  function form() {
    const x = tuneEsc(t("fit.close")), on = host.contains(document.activeElement) && document.activeElement.id;
    host.innerHTML = `<section class="fit tune" role="dialog" aria-modal="true" aria-labelledby="tune-h" tabindex="-1"><div class="fh"><h2 id="tune-h">${tuneEsc(t("tune.title"))}</h2>`
      + `<button type="button" class="xb" data-f="close" title="${x}" aria-label="${x}"><svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg></button></div>`
      + `<p class="fn">${tuneEsc(t("tune.about"))}</p><p id="tune-warn">${tuneEsc(t("tune.warn"))}</p>`
      + (!models || !models.length ? "" : `<form novalidate><label><span>${tuneEsc(t("fit.model"))}</span><select id="tune-model">${models.map(m => `<option${m === pick ? " selected" : ""}>${tuneEsc(m)}</option>`).join("")}</select></label>`
        + `<button class="btn" id="tune-go" aria-describedby="tune-warn"></button></form>`)
      + `<p class="fs" role="status"></p><div class="fa"></div><div class="ff"></div></section>`;
    draw();
    ((on && $(`#${on}`)) || $("#tune-go") || $(".fit")).focus({ preventScroll: true });
  }
  function draw() {
    if (!host) return;
    const put = (el, h) => { if (el._h !== h) { el.innerHTML = h; el._h = h; } }, go = $("#tune-go"), busy = tuneBusy(job);
    if (go) {
      const ends = busy && job.phase !== "restoring" && !job.stopping;
      go.textContent = t(busy ? "tune.stop" : "tune.start"); go.classList.toggle("q", busy);
      go.setAttribute("aria-disabled", String(busy && !ends));
      if (busy) { pick = job.model; $("#tune-model").value = pick; }
      $("#tune-model").disabled = busy;
    }
    const line = $(".fs"), over = !error && !!job && job.phase === "done";      // the verdict stands below: the line only says it aloud
    line.className = `fs${error || job && job.phase === "failed" ? " bad" : ""}${over ? " sr" : ""}`; put(line, `<bdi dir="auto">${tuneEsc(error || tuneLine(job, t))}</bdi>`);
    put($(".fa"), tuneReport(job, t, BTI18N.tag));
    const on = $(".ff").contains(document.activeElement);
    put($(".ff"), add ? `<p class="fn">${tuneEsc(t(add.paste === "no-file" ? "chat.cfgNoFile" : "cfg.readOnly"))}</p><pre dir="ltr" tabindex="0">${tuneEsc(add.add)}</pre>`
      : usable() ? `<button type="button" class="btn" data-f="use">${tuneEsc(t("tune.use"))}</button>` : "");
    if (on && !$(".ff").contains(document.activeElement)) ($(".ff").querySelector("pre") || $(".fit")).focus();
  }
  const onKey = e => { if (e.key === "Escape" && host && !e.isComposing) { e.preventDefault(); e.stopPropagation(); close(); } };
  function close() {
    if (!host) return;
    clearTimeout(timer); if (ctl) ctl.abort(); ctl = null; document.removeEventListener("keydown", onKey, true);
    host.remove(); host = models = job = add = null; error = ""; acting = broken = false; uncover();
  }
  function open() {
    close();
    host = document.createElement("div"); host.className = "scrim fits";
    document.body.append(host); uncover = coverPage(host);
    host.addEventListener("mousedown", e => { if (e.target === host) close(); });
    host.addEventListener("click", e => { const b = e.target.closest("button[data-f]"); if (b) (b.dataset.f === "close" ? close : use)(); });
    host.addEventListener("change", e => { if (e.target.id === "tune-model") pick = e.target.value; });
    host.addEventListener("submit", e => { e.preventDefault(); if ($("#tune-go").getAttribute("aria-disabled") !== "true") (tuneBusy(job) ? stop : start)(); });
    host.addEventListener("keydown", e => { if (e.key !== "Escape") e.stopPropagation(); });     // the page's own keys rest
    document.addEventListener("keydown", onKey, true);
    form(); look();
  }
  BTI18N.onChange(() => { if (host) form(); });
  return { open, close };
})();
