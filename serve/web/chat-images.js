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
  const CROSS = `<svg class="ic" viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 4.5l7 7M11.5 4.5l-7 7"/></svg>`;
  // file names inside a sentence: each keeps its own direction (U+2068 to U+2069) and loses the marks that would turn the text after it
  const named = names => names.map(n => `\u2068${n.replace(/[\u202a-\u202e\u2066-\u2069]/g, "")}\u2069`).join(", ");

  // a user message as sent: its text, or the pictures and then the text. A picture the model can't get leaves a note in its place
  function content(m, reads) {
    if (!m.images) return m.content;
    const parts = [], words = [];
    for (const p of m.images) {
      if (p.removed) words.push("[image omitted: removed from the chat]");
      else if (!shows(p.url)) words.push("[image omitted: not kept after a reload of the page]");
      else if (!reads) words.push("[image omitted: this model reads no images]");
      else parts.push({ type: "image_url", image_url: { url: p.url } });
    }
    const text = [...words, m.content].filter(Boolean).join("\n");
    if (!parts.length) return text;
    return text ? [...parts, { type: "text", text }] : parts;
  }
  const held = m => !!m.images && m.images.some(p => shows(p.url));
  // the messages as stored for a reload: what the browser keeps is a few megabytes, so the text stays and the pictures go
  const stored = msgs => msgs.map(m => m.images ? { ...m, images: m.images.map(({ url, ...p }) => p) } : m);
  // takes a sent picture out of the chat; `at`: the message's index and the picture's, as on its button. The replies after it counted it, so their
  // counts stop being a measure of the chat
  function unsend(msgs, at) {
    const [i, k] = at.split("-").map(Number);
    msgs[i].images = msgs[i].images.map((p, j) => j === k ? { name: p.name, removed: true } : p);
    for (const m of msgs.slice(i)) if (m.reads) m.reads = false;
  }
  // the pictures above the text of the user message at `i`
  function html(m, i, t) {
    if (!m.images) return "";
    const here = m.images.map((p, k) => { if (!shows(p.url)) return ""; const label = esc(t("chat.imgRemove", { name: named([p.name]) }));
      return `<span>${img(p)}<button type="button" data-sp="${i}-${k}" aria-label="${label}" title="${label}">${CROSS}</button></span>`; }).join("");
    const line = (key, ps) => ps.length ? `<p class="cpg">${esc(t(key, { names: named(ps.map(p => p.name)) }))}</p>` : "";
    return (here ? `<div class="cps">${here}</div>` : "") + line("chat.imgRemoved", m.images.filter(p => p.removed))
      + line("chat.imgGone", m.images.filter(p => !p.removed && !shows(p.url)));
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
  /* the pictures of the message being written. `refuse`: the key of why the model takes none, "" when it does; `changed`: called after every
     change, so the chat redraws its line and its context meter */
  function panel(root, { t, refuse, changed }) {
    const strip = root.querySelector(".cpp"), add = root.querySelector("[data-attach]"), input = root.querySelector('.cbox input[type="file"]');
    let list = [], work = Promise.resolve();            // { name, url, el, off }: url "" until it is prepared, el its place in the strip, off its button
    let asked = false, big = [], over = [], bad = [];    // why files were not added: the model takes none, or the files' names
    const busy = () => list.some(p => !p.url);
    const forget = () => { asked = false; big = []; over = []; bad = []; };
    const update = () => { strip.hidden = !list.length; sync(); changed(); };
    const label = p => { p.off.title = t("chat.imgRemove", { name: named([p.name]) }); p.off.setAttribute("aria-label", p.off.title); };
    // a picture keeps its own elements from here until it goes, so the focus and a press under way stay with it whatever the others do
    function put(p) {
      p.el = document.createElement("span"); p.el.className = "cpi";
      p.off = document.createElement("button"); p.off.type = "button"; p.off.innerHTML = CROSS;
      p.off.addEventListener("click", () => {
        const i = list.indexOf(p);
        drop(p, () => list[Math.min(i, list.length - 1)]?.off);
        if (!busy()) forget();
        update();
      });
      label(p); p.el.append(p.off); strip.append(p.el); list.push(p);
    }
    // `next`: the button that takes over the focus of the one that goes, else the attach button
    function drop(p, next = () => null) {
      const held = document.activeElement === p.off;
      list.splice(list.indexOf(p), 1); p.el.remove();
      if (held) (next() || add).focus();
    }
    function empty() { const was = list; list = []; for (const p of was) p.el.remove(); forget(); update(); return was; }
    // the button follows the model; off, it can still be focused and pressed, and then says why
    function sync() {
      const why = refuse(), text = t(why || "chat.imgAdd");
      if (add.title !== text) { add.title = text; add.setAttribute("aria-label", text); }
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
        put(p);
        work = work.then(async () => {                       // one at a time: a decoded photo is large
          if (!list.includes(p)) return;
          let url = "";
          try { url = await fit(file); } catch (_) { /* named below */ }
          if (!list.includes(p)) return;
          if (url) {
            p.url = url;
            p.el.append(Object.assign(document.createElement("img"), { src: url, alt: name, title: name, draggable: false }));
          } else { bad.push(name); drop(p); }              // not to a neighbour: a press meant for this one would remove that one
          update();
        });
      }
      update();
    }
    add.addEventListener("click", () => { if (refuse()) take([]); else input.click(); });
    input.addEventListener("change", () => { take([...input.files]); input.value = ""; });
    root.addEventListener("paste", e => {
      const d = e.clipboardData, files = d ? [...d.files] : [];
      if (!files.length) return;
      // a file copied in a file manager brings its name or path along as text; any other text is meant, and the browser pastes it
      const names = files.map(f => f.name), text = d.getData("text/plain").split(/[\r\n]+/).some(l => l.trim() && !names.includes(l.trim().split(/[\\/]/).pop()));
      if (text && d.types.includes("text/html")) return;     // an office program's copy: the picture shows the same text
      if (!text) e.preventDefault();
      take(files);
    });
    const files = e => !!e.dataTransfer && e.dataTransfer.types.includes("Files");
    root.addEventListener("dragover", e => { if (files(e)) { e.preventDefault(); root.classList.add("drop"); } });
    root.addEventListener("dragleave", e => { if (!root.contains(e.relatedTarget)) root.classList.remove("drop"); });
    root.addEventListener("drop", e => { if (files(e)) { e.preventDefault(); root.classList.remove("drop"); take([...e.dataTransfer.files]); } });
    return {
      busy, sync, count: () => list.length, clear: empty,
      relabel: () => list.forEach(label),                  // another language
      // the pictures of the message that is sent now
      send: () => empty().map(({ name, url }) => ({ name, url })),
      problem: () => (asked && refuse() ? [t(refuse())] : [
        big.length && t("chat.imgBig", { n: MIB, names: named(big) }),
        over.length && t("chat.imgLimit", { n: COUNT, names: named(over) }),
        bad.length && t("chat.imgBad", { names: named(bad) })].filter(Boolean)).join("\n"),
    };
  }
  return { content, named, held, stored, unsend, html, panel, FIELD };
})();
if (typeof module !== "undefined") module.exports = BTImages;
