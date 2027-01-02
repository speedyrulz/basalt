"use strict";
/* Benchmark history: the runs the server keeps (GET api/bench, newest first) and one sentence on how the newest compares with the
   last run of another build. The server compares; this only words it. BTBenchHistory.open(model) is the dialog, say(compare) the line
   under the result card. historyDialog is the frame of every dialog that reads one of the server's histories. */

const BENCH_ROWS = { conv: "bench.conv", struct: "bench.struct", prose: "bench.prose", prefill: "bench.prefill" };
// why there is no comparison, by the server's `status`; "not_kept" is the page's own, for a run the server did not take
const BENCH_WHY = { setup: "benchHistory.setup", prompts: "benchHistory.prompts", first: "benchHistory.first",
  unknown_build: "benchHistory.unknownBuild", shared: "benchHistory.shared", estimated: "benchHistory.estimated", not_kept: "benchHistory.notKept" };

// a difference in whole percent, a half rounded away from 0 on both sides: the sentence and the rows show one figure
const benchWhole = v => Math.sign(v) * Math.round(Math.abs(v));
function benchDiff(v, t, num) {
  const d = benchWhole(v);
  return d ? t(d < 0 ? "benchHistory.slower" : "benchHistory.faster", { pct: num(Math.abs(d)) }) : t("benchHistory.equal");
}
// a name or figure put into a sentence keeps its own direction
const benchIso = s => `\u2068${s}\u2069`;
function benchSentence(c, t, num) {
  if (!c) return t("benchHistory.empty");
  const build = benchIso(buildOf(c.build));
  return c.status === "compared" ? t("benchHistory.compared", { decode: benchDiff(c.decode, t, num), prefill: benchDiff(c.prefill, t, num), build })
    : t(BENCH_WHY[c.status], { build });
}

const histEsc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* A dialog on GET `path`?model=: a title, the model, what `say` tells above, `middle`, and the history's `rows` as a list. `say` and
   `rows` return markup from the answer; `ready(host, draw)` binds what `middle` holds. `open` takes the model's name, "" for the one the
   server shows. An error and the wait take the place of both. */
function historyDialog({ path, title, middle = "", ready = () => {}, say, rows, drawn = () => {} }) {
  const t = (k, p) => BTI18N.t(k, p);
  const ICON_CLOSE = `<svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg>`;
  let host = null, uncover = null, model = "", data = null, failed = "";
  function draw() {
    if (!host) return;
    host.querySelector(".bhm").textContent = data ? data.model : model;
    host.querySelector("#bh-say").innerHTML = data ? say(data)
      : `<p class="bhs">${histEsc(failed ? t("benchHistory.failed", { msg: failed }) : t("benchHistory.loading"))}</p>`;
    const list = host.querySelector("#bh-runs"), items = data ? rows(data) : [];
    list.hidden = !items.length;
    list.innerHTML = items.join("");
    drawn(host, data);
  }
  function close() {
    if (!host) return;
    host.remove(); host = null; uncover();
    document.removeEventListener("keydown", onKey, true);
  }
  function onKey(e) { if (e.key === "Escape") { e.stopPropagation(); close(); } }
  async function read(mine) {
    const k = typeof BTLock !== "undefined" && BTLock ? BTLock.key() : "";
    let got = null, why = "";
    try {
      const r = await fetch(path + (model ? `?model=${encodeURIComponent(model)}` : ""), { cache: "no-store", headers: k ? { Authorization: `Bearer ${k}` } : {} });
      const j = await r.json().catch(() => null);
      if (!r.ok || !j) throw new Error(j && j.error && j.error.message || `HTTP ${r.status}`);
      got = j;
    } catch (e) { why = e.message; }
    if (host !== mine) return;                        // closed, or opened again, meanwhile
    data = got; failed = why;
    draw();
  }
  function open(name) {
    close();
    model = name; data = null; failed = "";
    host = document.createElement("div"); host.className = "scrim";
    host.innerHTML = `<div class="bnp bnh" role="dialog" aria-modal="true" aria-labelledby="bh-t" tabindex="-1"><div class="bh"><h2 id="bh-t" data-i18n="${title}"></h2>`
      + `<button type="button" class="xb" id="bh-close" data-i18n-aria-label="topbar.close">${ICON_CLOSE}</button></div><p class="bhm"></p><div id="bh-say" role="status"></div>${middle}`
      + `<ol id="bh-runs" tabindex="0" data-i18n-aria-label="${title}" hidden></ol></div>`;
    BTI18N.apply(host);
    document.body.append(host); uncover = coverPage(host);
    host.addEventListener("mousedown", e => { if (e.target === host) close(); });
    host.querySelector("#bh-close").onclick = close;
    document.addEventListener("keydown", onKey, true);
    ready(host, draw);
    draw();
    host.querySelector(".bnp").focus();
    return read(host);
  }
  // the dialog's own words are data-i18n; the sentence and the rows are redrawn from the answer
  BTI18N.onChange(draw);
  return { open, close };
}

if (typeof module !== "undefined") module.exports = { BENCH_WHY, benchDiff, benchSentence };

const BTBenchHistory = (typeof document === "undefined") ? null : (function () {
  const t = (k, p) => BTI18N.t(k, p), num = (v, d) => BTI18N.num(v, d);
  const esc = histEsc;

  const watts = list => list.map(w => `${num(w)} W`).join(" + ");
  const change = (key, [a, b], show) => `<p>${esc(t(key, { old: benchIso(show(a)), new: benchIso(show(b)) }))}</p>`;
  function summary(c) {
    return `<p class="bhs">${esc(benchSentence(c, t, num))}</p>`
      + (c.power_limits ? change("benchHistory.power", c.power_limits, watts) : "") + (c.driver ? change("benchHistory.driver", c.driver, String) : "")
      + `<p>${esc(t("benchHistory.noisy"))}</p>`;
  }
  function runHtml(data, r, i) {
    const f = r.facts, diffs = !i && data.compare.rows || {};
    const facts = [f.cards.join(" + "), f.kv && `${t("topbar.factKv")} ${f.kv}`, f.context && `${t("slots.context")} ${num(f.context)}`, f.slots && `${num(f.slots)} ${t("topbar.factSlots")}`];
    const tags = [r.setup !== data.runs[0].setup && t("benchHistory.tagSetup"), r.shared && t("benchHistory.tagShared"),
      Object.values(r.rows).some(x => x.est) && t("benchHistory.tagEst")];
    const spans = (list, cls) => list.filter(Boolean).map(x => `<span${cls}>${esc(x)}</span>`).join("");
    const figure = id => {
      const d = id in diffs ? benchWhole(diffs[id]) : null, diff = d == null ? "" : `<small>${d > 0 ? "+" : d < 0 ? "\u2212" : ""}${num(Math.abs(d))}%</small>`;
      return `<div><dt>${esc(t(BENCH_ROWS[id]))}</dt><dd><bdi>${num(r.rows[id].tps, id === "prefill" ? 0 : 1)} <i>tok/s</i>${diff && " " + diff}</bdi></dd></div>`;
    };
    return `<li><div class="bhw"><b>${esc(buildOf(r.build) || "-")}</b><time datetime="${new Date(r.at * 1000).toISOString()}">${esc(new Date(r.at * 1000).toLocaleString(BTI18N.tag, { dateStyle: "medium", timeStyle: "short" }))}</time>${spans(tags, ' class="bht"')}</div>`
      + `<dl>${Object.keys(BENCH_ROWS).map(figure).join("")}</dl><div class="bhf">${spans(facts, "")}</div></li>`;
  }
  const { open, close } = historyDialog({ path: "api/bench", title: "benchHistory.title",
    say: d => (d.runs.length ? summary(d.compare) : `<p class="bhs">${esc(benchSentence(null, t, num))}</p>`) + (d.saved ? "" : `<p>${esc(t("benchHistory.memory"))}</p>`),
    rows: d => d.runs.map((r, i) => runHtml(d, r, i)) });
  return { open, close, say: c => [benchSentence(c, t, num), c.status === "compared" && t("benchHistory.noisy")].filter(Boolean).join(" ") };
})();
