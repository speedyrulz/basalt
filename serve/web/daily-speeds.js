"use strict";
/* Speeds by day: the averages of the finished requests the server keeps (GET api/speeds), one group of comparable requests at a time,
   as two charts and the same figures as a list. How much they vary by themselves is not known, so nothing here judges a difference.
   BTDailySpeeds.open(model) is the dialog. */

const DAY_SIZES = [0, 8192, 32768];
const DAY_SPEEDS = { decode: "hero.decode", prefill: "hero.prefill" };

/* One chart's marks from a group's rows, oldest first: points and slowest-to-fastest bars in percent of the box, a line for each setup,
   and where another build is first seen. The place of a day is its place in the calendar, over the DAY_SPAN days up to the newest: the
   older ones, and a day counted while the clock was wrong, are in the list only. */
const DAY_SPAN = 30;
function dayChart(rows, speed, setup, nice) {
  const at = r => Date.parse(r.day) / 864e5, last = at(rows[rows.length - 1]), from = rows.findIndex(r => at(r) > last - DAY_SPAN);
  const shown = rows.slice(from), first = at(shown[0]), span = last - first;
  const x = r => span ? 1 + (at(r) - first) / span * 98 : 50, max = nice(Math.max(...shown.map(r => r[speed] ? r[speed].high : 0)));
  const y = v => 100 - v / max * 100, points = [], lines = new Map(), builds = [], seen = new Set(rows.slice(0, from || 1).map(r => buildOf(r.build)));
  for (const r of shown) {
    const build = buildOf(r.build), s = r[speed];
    if (!seen.has(build)) builds.push(x(r));
    seen.add(build);
    if (!s) continue;
    points.push({ r, x: x(r), y: y(s.tok_s), top: y(s.high), low: y(s.low), now: r.setup === setup });
    if (!lines.has(r.setup)) lines.set(r.setup, []);
    lines.get(r.setup).push(`${x(r).toFixed(2)},${y(s.tok_s).toFixed(2)}`);
  }
  return { max, points, lines: [...lines.values()].filter(l => l.length > 1), builds, days: [...new Set([shown[0].day, rows[rows.length - 1].day])] };
}

if (typeof module !== "undefined") module.exports = { dayChart };

const BTDailySpeeds = (typeof document === "undefined") ? null : (function () {
  const t = (k, p) => BTI18N.t(k, p), num = (v, d) => BTI18N.num(v, d), esc = histEsc;
  let size = 0, beside = false, shown = null;

  const date = day => new Date(day).toLocaleDateString(BTI18N.tag, { dateStyle: "medium", timeZone: "UTC" });
  const figure = v => num(v, v < 100 ? 1 : 0);
  const range = s => `${figure(s.low)}\u00a0\u2013\u00a0${figure(s.high)}`;
  const group = d => d.days.filter(r => r.size === size && r.beside === beside);

  function chartHtml(rows, speed, setup) {
    const c = dayChart(rows, speed, setup, BTConsoleKit.nice);
    if (!c.points.length) return "";
    return `<figure><figcaption>${esc(t(DAY_SPEEDS[speed]))} <bdi>tok/s</bdi></figcaption><div class="dsc"><span class="tk">${num(c.max)}</span><svg viewBox="0 0 100 100" preserveAspectRatio="none">${BTConsoleKit.baseLine}`
      + c.builds.map(x => `<line class="nb" x1="${x}" y1="0" x2="${x}" y2="100" vector-effect="non-scaling-stroke"/>`).join("")
      + c.lines.map(l => BTConsoleKit.poly(l, `stroke="var(--fg-3)" stroke-width="1.4"`)).join("") + `</svg>`
      + c.points.map(p => `<u style="left:${p.x}%;top:${p.top}%;height:${p.low - p.top}%"></u><i${p.now ? "" : ' class="old"'} style="left:${p.x}%;top:${p.y}%" title="${esc(`${date(p.r.day)}\n${figure(p.r[speed].tok_s)} tok/s (${range(p.r[speed])})\n${buildOf(p.r.build)}`)}"></i>`).join("")
      + `</div><div class="dsx">${c.days.map(d => `<span>${esc(date(d))}</span>`).join("")}</div></figure>`;
  }
  function rowHtml(r, setup) {
    const speed = id => {
      const s = r[id];
      return `<div><dt>${esc(t(DAY_SPEEDS[id]))}</dt><dd>${s ? `<bdi>${figure(s.tok_s)} <i>tok/s</i></bdi><small>${esc(t("dailySpeeds.range", { range: benchIso(range(s)) }))}</small><small>${esc(t("dailySpeeds.requests", { n: num(s.n) }))}</small>` : "-"}</dd></div>`;
    };
    return `<li><div class="bhw"><b><time datetime="${r.day}">${esc(date(r.day))}</time></b><span>${esc(buildOf(r.build) || "-")}</span>${r.setup !== setup ? `<span class="bht">${esc(t("benchHistory.tagSetup"))}</span>` : ""}</div>`
      + `<dl class="two">${Object.keys(DAY_SPEEDS).map(speed).join("")}</dl></li>`;
  }
  // the first answer picks the group of the newest day; the two menus pick another
  function pick(d) {
    if (shown === d) return;
    shown = d;
    if (d.days.length) ({ size, beside } = d.days[0]);
  }
  const option = (value, on, words) => `<option value="${value}"${on ? " selected" : ""}>${esc(words)}</option>`;
  function drawn(host, d) {
    host.querySelector("#ds-pick").hidden = host.querySelector("#ds-charts").hidden = !d || !d.days.length;
    if (!d) return;
    host.querySelector("#ds-size").innerHTML = DAY_SIZES.map((from, i) => option(from, from === size,
      !i ? t("dailySpeeds.sizeUnder", { to: num(DAY_SIZES[1]) }) : i === 1 ? t("dailySpeeds.sizeBetween", { from: num(from), to: num(DAY_SIZES[2] - 1) }) : t("dailySpeeds.sizeFrom", { from: num(from) }))).join("");
    host.querySelector("#ds-beside").innerHTML = option(0, !beside, t("dailySpeeds.alone")) + option(1, beside, t("dailySpeeds.together"));
    const rows = group(d).reverse();
    host.querySelector("#ds-charts").innerHTML = rows.length ? `<div aria-hidden="true">${Object.keys(DAY_SPEEDS).map(id => chartHtml(rows, id, d.setup)).join("")}</div><p>${esc(t("dailySpeeds.legend", { days: num(DAY_SPAN) }))}</p>` : `<p>${esc(t("dailySpeeds.none"))}</p>`;
  }
  return historyDialog({ path: "api/speeds", title: "dailySpeeds.title",
    middle: `<div id="ds-pick" hidden><label><span data-i18n="dailySpeeds.size"></span><select id="ds-size"></select></label><label><span data-i18n="dailySpeeds.others"></span><select id="ds-beside"></select></label></div><div id="ds-charts" hidden></div>`,
    ready: (host, draw) => {
      host.querySelector(".bnh").classList.add("dsp");
      host.querySelector("#ds-size").onchange = e => { size = +e.target.value; draw(); };
      host.querySelector("#ds-beside").onchange = e => { beside = e.target.value === "1"; draw(); };
    },
    say: d => { pick(d); return `<p>${esc(t(d.days.length ? "dailySpeeds.intro" : "dailySpeeds.empty"))}</p>` + (d.saved ? "" : `<p>${esc(t("dailySpeeds.memory"))}</p>`); },
    rows: d => group(d).map(r => rowHtml(r, d.setup)), drawn });
})();
