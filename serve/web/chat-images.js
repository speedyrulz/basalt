"use strict";
/* Pictures in the chat: attached with the button in the message field, pasted or dropped on the drawer. Every one goes the same way: decoded by
   the browser, scaled down to SIDE pixels on its long side and written again as PNG or JPEG, so what is sent is small, needs no decoder the
   server lacks and holds none of the file's metadata. They live in memory only; the copy chat.js stores for a reload keeps their names. */
const BTImages = (function () {
  const COUNT = 8, MIB = 32, SIDE = 2048;               // pictures in a message, a source file's size, the long side as sent
  const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ESC[c]);
  // the only addresses ever drawn or sent as a picture
  const shows = url => typeof url === "string" && /^data:image\/(png|jpeg);base64,/.test(url);
  const img = p => `<img src="${esc(p.url)}" alt="${esc(p.name)}" title="${esc(p.name)}" draggable="false">`;

  // a user message as sent: its text, or the pictures and then the text. A picture the model can't get leaves a note in its place
  function content(m, reads) {
    if (!m.images) return m.content;
    const parts = [], words = [];
    for (const p of m.images) {
      if (!shows(p.url)) words.push("[image omitted: not kept after a reload of the page]");
      else if (!reads) words.push("[image omitted: this model reads no images]");
      else parts.push({ type: "image_url", image_url: { url: p.url } });
    }
    const text = [...words, m.content].filter(Boolean).join("\n");
    if (!parts.length) return text;
    return text ? [...parts, { type: "text", text }] : parts;
  }
  const held = m => !!m.images && m.images.some(p => shows(p.url));
  // the messages as stored for a reload: what the browser keeps is a few megabytes, so the text stays and the pictures go
  const stored = msgs => msgs.map(m => m.images ? { ...m, images: m.images.map(p => ({ name: p.name })) } : m);
  // the pictures above a user message's text
  function html(m, t) {
    if (!m.images) return "";
    const here = m.images.filter(p => shows(p.url)), gone = m.images.filter(p => !shows(p.url));
    return (here.length ? `<div class="cps">${here.map(img).join("")}</div>` : "")
      + (gone.length ? `<p class="cpg">${esc(t("chat.imgGone", { names: gone.map(p => p.name).join(", ") }))}</p>` : "");
  }

  // one picture file as the data URL that is sent; throws when the browser can't decode it
  async function fit(file) {
    const bmp = await createImageBitmap(file);
    try {
      const k = Math.min(1, SIDE / Math.max(bmp.width, bmp.height)), png = file.type === "image/png";
      const cv = document.createElement("canvas"), pen = cv.getContext("2d");
      cv.width = Math.max(1, Math.round(bmp.width * k)); cv.height = Math.max(1, Math.round(bmp.height * k));
      if (!png) { pen.fillStyle = "#fff"; pen.fillRect(0, 0, cv.width, cv.height); }      // JPEG has no transparency
      pen.imageSmoothingQuality = "high";
      pen.drawImage(bmp, 0, 0, cv.width, cv.height);
      const url = png ? cv.toDataURL("image/png") : cv.toDataURL("image/jpeg", .9);
      if (!shows(url)) throw new Error("the canvas gave no picture");
      return url;
    } finally { bmp.close(); }
  }

  const FIELD = `<div class="cpp" hidden></div><button type="button" class="att" data-attach><svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><rect x="2" y="3" width="12" height="10" rx="1.5"/><circle cx="5.5" cy="6.5" r="1"/><path d="M14 10.5l-3-3L5.5 13"/></svg></button>`
    + `<input type="file" accept="image/*" multiple hidden>`;
  const CROSS = `<svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>`;
  /* the pictures of the message being written. `refuse`: the key of why the model takes none, "" when it does; `changed`: called after every
     change, so the chat redraws its line and its context meter */
  function panel(root, { t, refuse, changed }) {
    const strip = root.querySelector(".cpp"), add = root.querySelector("[data-attach]"), input = root.querySelector('.cbox input[type="file"]');
    let list = [], work = Promise.resolve();
    let asked = false, big = [], over = [], bad = [];    // why files were not added: the model takes none, or the files' names
    const busy = () => list.some(p => !p.url);
    const forget = () => { asked = false; big = []; over = []; bad = []; };
    // a redraw keeps the focus on the same place's button
    function draw() {
      const at = strip.contains(document.activeElement) ? +document.activeElement.dataset.unpic : -1;
      strip.hidden = !list.length;
      strip.innerHTML = list.map((p, i) => { const label = esc(t("chat.imgRemove", { name: p.name }));
        return `<span class="cpi">${p.url ? img(p) : ""}<button type="button" data-unpic="${i}" aria-label="${label}" title="${label}">${CROSS}</button></span>`; }).join("");
      if (at >= 0) focus(at);
      sync(); changed();
    }
    const focus = i => (strip.querySelectorAll("button")[Math.min(i, list.length - 1)] || add).focus();
    // the button follows the model; off, it can still be focused and pressed, and then says why
    function sync() {
      const why = refuse(), label = t(why || "chat.imgAdd");
      if (add.title !== label) { add.title = label; add.setAttribute("aria-label", label); }
      if (add.getAttribute("aria-disabled") !== String(!!why)) add.setAttribute("aria-disabled", String(!!why));
    }
    function take(files) {
      if (!busy()) forget();
      if (refuse()) { asked = true; changed(); return; }
      for (const file of files) {
        const name = file.name.length > 40 ? `${file.name.slice(0, 40)}...` : file.name || t("chat.imgPicture");
        if (file.size > MIB << 20) { big.push(name); continue; }
        if (list.length >= COUNT) { over.push(name); continue; }
        const p = { name, url: "" };
        list.push(p);
        work = work.then(async () => {                       // one at a time: a decoded photo is large
          if (!list.includes(p)) return;
          try { p.url = await fit(file); }
          catch (_) { if (!list.includes(p)) return; list.splice(list.indexOf(p), 1); bad.push(name); }
          draw();
        });
      }
      draw();
    }
    add.addEventListener("click", () => { if (refuse()) take([]); else input.click(); });
    input.addEventListener("change", () => { take([...input.files]); input.value = ""; });
    strip.addEventListener("click", e => {
      const b = e.target.closest("[data-unpic]");
      if (!b) return;
      list.splice(+b.dataset.unpic, 1);
      if (!busy()) forget();
      draw();
    });
    root.addEventListener("paste", e => {
      const d = e.clipboardData, files = d ? [...d.files] : [];
      // a copy from an office program holds its text and a picture of it: the text is meant
      if (!files.length || d.types.includes("text/plain") && d.types.includes("text/html")) return;
      e.preventDefault(); take(files);
    });
    const files = e => !!e.dataTransfer && e.dataTransfer.types.includes("Files");
    root.addEventListener("dragover", e => { if (files(e)) { e.preventDefault(); root.classList.add("drop"); } });
    root.addEventListener("dragleave", e => { if (!root.contains(e.relatedTarget)) root.classList.remove("drop"); });
    root.addEventListener("drop", e => { if (files(e)) { e.preventDefault(); root.classList.remove("drop"); take([...e.dataTransfer.files]); } });
    return {
      busy, draw, sync, count: () => list.length,
      clear() { list = []; forget(); draw(); },
      // the pictures of the message that is sent now
      send() { const out = list; list = []; forget(); draw(); return out; },
      problem: () => (asked && refuse() ? [t(refuse())] : [
        big.length && t("chat.imgBig", { n: MIB, names: big.join(", ") }),
        over.length && t("chat.imgLimit", { n: COUNT, names: over.join(", ") }),
        bad.length && t("chat.imgBad", { names: bad.join(", ") })].filter(Boolean)).join("\n"),
    };
  }
  return { content, held, stored, html, panel, FIELD };
})();
if (typeof module !== "undefined") module.exports = BTImages;
