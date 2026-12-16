"use strict";
/* PawTransfer window. Talks to Python through window.pywebview.api, or, when the
   page is opened in a normal browser by tools/devserver.py, through /api/<name>. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const svg = (name) => `<svg class="i" viewBox="0 0 256 256" aria-hidden="true">${ICONS[name] || ""}</svg>`;
const icons = (root = document) => $$("[data-icon]", root).forEach((el) => { if (!el.firstChild) el.innerHTML = svg(el.dataset.icon); });
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const THEMES = [
  { id: "sakura", name: "Sakura", g: "#f8e3ec", s: "#fffafc", a: "#c93a73" },
  { id: "lavender", name: "Lavanda", g: "#ebe5f6", s: "#fcfaff", a: "#6c45b3" },
  { id: "peach", name: "Pesca", g: "#fbe6d9", s: "#fffaf6", a: "#b8492f" },
  { id: "mint", name: "Menta", g: "#dff0e8", s: "#f9fdfb", a: "#257556" },
  { id: "night", name: "Notte", g: "#161117", s: "#1f1820", a: "#f18db5" },
  { id: "white", name: "Bianco", g: "#f1f1f2", s: "#ffffff", a: "#1d1d20" },
];
const TILES = [124, 168, 232];

// ------------------------------------------------------------------ formatting
const nf = new Intl.NumberFormat("it-IT");
const nf1 = new Intl.NumberFormat("it-IT", { maximumFractionDigits: 1 });
function bytes(n) {
  if (n == null) return "–";
  const u = ["byte", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1000 && i < u.length - 1) { n /= 1000; i++; }
  return `${i ? nf1.format(n) : nf.format(n)} ${u[i]}`;
}
const dayKey = (t) => { const d = new Date(t * 1000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };
const dayFmt = new Intl.DateTimeFormat("it-IT", { weekday: "long", day: "numeric", month: "long" });
const dayFmtY = new Intl.DateTimeFormat("it-IT", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
const dtFmt = new Intl.DateTimeFormat("it-IT", { day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" });
const shortFmt = new Intl.DateTimeFormat("it-IT", { day: "numeric", month: "long" });
function dayLabel(t) {
  const d = new Date(t * 1000);
  return (d.getFullYear() === new Date().getFullYear() ? dayFmt : dayFmtY).format(d);
}
const dur = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
function duration(sec) {
  if (sec == null || !isFinite(sec)) return "";
  if (sec < 60) return "meno di un minuto";
  const m = Math.round(sec / 60);
  return m < 60 ? `circa ${m} min` : `circa ${nf1.format(m / 60)} h`;
}
const plural = (n, one, many) => `${nf.format(n)} ${n === 1 ? one : many}`;

// ------------------------------------------------------------------ bridge
let api;
function httpApi() {
  return new Proxy({}, {
    get: (_, name) => async (...args) => {
      const r = await fetch(`/api/${name}`, { method: "POST", body: JSON.stringify(args) });
      return r.json();
    },
  });
}
async function pollEvents() {
  let after = "";
  for (;;) {
    try {
      const r = await (await fetch(`/events?after=${after}`)).json();
      after = r.next;
      for (const [n, d] of r.events) app.on(n, d);
    } catch { await new Promise((ok) => setTimeout(ok, 1000)); }
  }
}

// ------------------------------------------------------------------ state
const S = {
  base: "", settings: {}, state: { phase: "starting" }, items: [], byId: new Map(), albums: [], cloudOnly: 0,
  sel: new Set(), filter: { kind: "all", from: "", to: "", album: "", fav: false, hideDone: false },
  visible: [], anchor: null, view: "gallery", job: null, update: null, reqKind: "idea", lastFolder: "",
};

// ------------------------------------------------------------------ events from Python
window.app = {
  on(name, data) {
    if (name === "state") setState(data);
    else if (name === "items_changed") loadItems();
    else if (name === "progress") progress(data);
    else if (name === "transfer_done") transferDone(data);
    else if (name === "requests_changed" && S.view === "requests") loadRequests();
    else if (name === "update") showUpdate(data);
    else if (name === "update_progress") $("#update-fill").style.width = `${data.total ? (100 * data.done) / data.total : 50}%`;
  },
};

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.hidden = false;
  t.style.animation = "none"; void t.offsetWidth; t.style.animation = "";
  clearTimeout(toast.t);
  toast.t = setTimeout(() => (t.hidden = true), 2600);
}

// ------------------------------------------------------------------ navigation
function go(view) {
  S.view = view;
  $$(".view").forEach((v) => (v.hidden = v.id !== `view-${view}`));
  $$(".nav button").forEach((b) => b.classList.toggle("active", b.dataset.go === view));
  if (view === "history") loadHistory();
  if (view === "requests") loadRequests();
  if (view === "settings") renderSettings();
  updateSelbar();
}

// ------------------------------------------------------------------ device state
const PHASES = {
  starting: ["Un attimo…", "", "wait"],
  waiting: ["Collega l'iPhone", "Usa il cavo USB e sblocca il telefono.", ""],
  trust: ["Tocca «Autorizza» sull'iPhone", "Poi inserisci il codice del telefono, se te lo chiede.", "wait"],
  locked: ["Sblocca l'iPhone", "Le foto si vedono solo con il telefono sbloccato.", "wait"],
  denied: ["Accesso non autorizzato", "Scollega il cavo, ricollegalo e tocca «Autorizza» sull'iPhone.", "wait"],
  loading: ["Sto leggendo le foto…", "Con tante foto ci vuole qualche secondo.", "wait"],
  nodriver: ["Serve l'app Apple Devices", "È gratis sul Microsoft Store e permette a Windows di vedere l'iPhone. Installala e torna qui.", ""],
  error: ["Non riesco a leggere l'iPhone", "Scollega il cavo e ricollegalo, poi riprova.", ""],
};

const SHORT = { trust: "Aspetta «Autorizza»", locked: "Bloccato", denied: "Non autorizzato", loading: "Lettura in corso", error: "Errore di lettura", starting: "Avvio" };

function setState(st) {
  const prev = S.state.phase;
  S.state = st;
  const [title, text, kind] = PHASES[st.phase] || PHASES.error;
  const ready = st.phase === "ready";
  const dev = st.device;
  $("#device-name").textContent = dev ? dev.name : "Nessun iPhone";
  $("#device-status").innerHTML = `<i class="dot ${ready ? "on" : kind}"></i><span>${
    ready ? `iOS ${esc(dev?.ios || "")} · collegato` : SHORT[st.phase] || "Collega il cavo"
  }</span>`;
  $("#connect").hidden = ready;
  $("#library").hidden = !ready;
  if (!ready) {
    $("#connect-title").textContent = title;
    let t = text;
    if (st.phase === "nodriver" && st.reason === "starting-failed")
      t = "Apple Devices è installata ma non è ancora partita. Esci da Windows e rientra, oppure riavvia il PC.";
    $("#connect-text").textContent = t;
    $("#connect-paws").hidden = !["loading", "trust", "starting", "locked"].includes(st.phase);
    const acts = $("#connect-actions");
    acts.innerHTML = "";
    if (st.phase === "nodriver" && st.reason !== "starting-failed")
      acts.innerHTML = `<button type="button" class="primary" id="open-store"><span data-icon="arrow-square-out"></span>Apri il Microsoft Store</button>`;
    if (st.phase === "error")
      acts.innerHTML = `<button type="button" class="primary" id="retry"><span data-icon="arrow-clockwise"></span>Riprova</button>`;
    icons(acts);
    $("#open-store")?.addEventListener("click", () => api.open_store());
    $("#retry")?.addEventListener("click", () => api.rescan());
    if (prev === "ready") { S.sel.clear(); updateSelbar(); }
  }
  if (ready && prev !== "ready") loadItems();
  $("#done-resume").disabled = !ready;
}

// ------------------------------------------------------------------ gallery
async function loadItems() {
  const r = await api.items();
  const same = r.items.length === S.items.length && r.items.every((i, n) => i.id === S.items[n].id && i.date === S.items[n].date);
  if (same && S.items.length) {          // only the "already on the PC" marks changed: no flicker
    S.items = r.items;
    S.byId = new Map(r.items.map((i) => [i.id, i]));
    for (const i of r.items) {
      const t = $(`.tile[data-id="${i.id}"]`);
      if (!t || !!$(".done", t) === i.done) continue;
      if (i.done) { t.insertAdjacentHTML("beforeend", `<span class="done" title="Già sul PC" data-icon="check-bold"></span>`); icons(t); }
      else $(".done", t).remove();
    }
    if (S.filter.hideDone) renderGallery();
    return;
  }
  S.items = r.items;
  S.byId = new Map(r.items.map((i) => [i.id, i]));
  S.albums = r.albums;
  S.cloudOnly = r.cloudOnly;
  for (const id of [...S.sel]) if (!S.byId.has(id)) S.sel.delete(id);
  const alb = $("#album");
  alb.innerHTML = `<option value="">Tutti gli album</option>` + S.albums.map((a) => `<option>${esc(a)}</option>`).join("");
  alb.value = S.albums.includes(S.filter.album) ? S.filter.album : "";
  $("#album-wrap").hidden = !S.albums.length;
  $("#cloud-notice").hidden = !S.cloudOnly || sessionStorage.cloudSeen === String(S.cloudOnly);
  $("#cloud-text").textContent = `${S.cloudOnly === 1 ? "1 elemento è" : `${nf.format(S.cloudOnly)} elementi sono`} solo su iCloud e via cavo non si vede. Per averlo qui: sull'iPhone apri Impostazioni › Foto, scegli «Scarica e mantieni originali» e attendi il download.`;
  renderGallery();
}

function filtered() {
  const f = S.filter;
  const from = f.from ? new Date(f.from + "T00:00").getTime() / 1000 : -Infinity;
  const to = f.to ? new Date(f.to + "T00:00").getTime() / 1000 + 86400 : Infinity;
  return S.items.filter((i) =>
    (f.kind === "all" || i.kind === f.kind) && i.date >= from && i.date < to &&
    (!f.album || i.albums.includes(f.album)) && (!f.fav || i.fav) && (!f.hideDone || !i.done));
}

function renderGallery() {
  const base = S.items.filter((i) => true);
  $("#n-all").textContent = nf.format(base.length);
  $("#n-photo").textContent = nf.format(base.filter((i) => i.kind === "photo").length);
  $("#n-video").textContent = nf.format(base.filter((i) => i.kind === "video").length);
  const photos = S.items.filter((i) => i.kind === "photo").length, videos = S.items.length - photos;
  let sub = `${plural(photos, "foto", "foto")} e ${plural(videos, "video", "video")}`;
  if (S.items.length) {
    const first = S.items[S.items.length - 1].date, last = S.items[0].date;
    sub += dayKey(first) === dayKey(last) ? ` · ${shortFmt.format(first * 1000)}` : ` · dal ${shortFmt.format(first * 1000)} al ${shortFmt.format(last * 1000)}`;
  }
  $("#gallery-sub").textContent = sub;

  S.visible = filtered();
  const groups = [];
  for (const it of S.visible) {
    const k = dayKey(it.date);
    if (!groups.length || groups[groups.length - 1].k !== k) groups.push({ k, t: it.date, items: [] });
    groups[groups.length - 1].items.push(it);
  }
  const days = $("#days");
  days.innerHTML = groups.map((g) => `
    <section class="day" data-day="${g.k}">
      <div class="day-head"><h2>${esc(dayLabel(g.t))}</h2><span class="count">${countLabel(g.items)}</span>
        <button type="button" class="link" data-day-select="${g.k}">${g.items.every((i) => S.sel.has(i.id)) ? "Deseleziona giorno" : "Seleziona giorno"}</button></div>
      <div class="grid">${g.items.map(tileHtml).join("")}</div>
    </section>`).join("");
  $("#gallery-empty").hidden = !!S.visible.length;
  icons(days);
  $$("img[data-src]", days).forEach(lazy.observe.bind(lazy));
  $("#library").classList.toggle("selecting", S.sel.size > 0);
  $("#select-all").textContent = S.visible.length && S.visible.every((i) => S.sel.has(i.id)) ? "Deseleziona tutto" : "Seleziona tutto";
  updateSelbar();
}

function countLabel(items) {
  const p = items.filter((i) => i.kind === "photo").length, v = items.length - p;
  return [p && plural(p, "foto", "foto"), v && plural(v, "video", "video")].filter(Boolean).join(" · ");
}

function tileHtml(i) {
  const label = `${i.kind === "video" ? "Video" : "Foto"} ${esc(i.name)}`;
  return `<div class="tile${S.sel.has(i.id) ? " sel" : ""}" data-id="${i.id}" role="checkbox" tabindex="0" aria-checked="${S.sel.has(i.id)}" aria-label="${label}">
    <span class="ph" data-icon="${i.kind === "video" ? "video-camera" : "image"}"></span>
    <img alt="" data-src="${S.base}/thumb/${i.id}" draggable="false">
    ${i.fav ? `<span class="fav" data-icon="heart-fill"></span>` : ""}
    ${i.kind === "video" ? `<span class="badge"><span data-icon="play-fill"></span>${dur(i.dur || 0)}</span>` : i.live ? `<span class="badge">LIVE</span>` : ""}
    ${i.done ? `<span class="done" title="Già sul PC" data-icon="check-bold"></span>` : ""}
    <span class="pick" data-icon="paw-print-fill"></span>
  </div>`;
}

// thumbnails: lazy, a few at a time; videos without one get a frame from the video itself
const thumbQueue = [];
let thumbsBusy = 0;
const lazy = new IntersectionObserver((entries) => {
  for (const e of entries) if (e.isIntersecting) { lazy.unobserve(e.target); thumbQueue.push(e.target); }
  pumpThumbs();
}, { root: $("#view-gallery"), rootMargin: "600px" });

function pumpThumbs() {
  while (thumbsBusy < 6 && thumbQueue.length) {
    const img = thumbQueue.shift();
    if (!img.isConnected) continue;
    thumbsBusy++;
    img.onload = () => { img.classList.add("in"); img.previousElementSibling.hidden = true; thumbsBusy--; pumpThumbs(); };
    img.onerror = () => {
      thumbsBusy--; pumpThumbs();
      const id = img.closest(".tile").dataset.id;
      if (S.byId.get(id)?.kind === "video") videoFrame(id, img);
    };
    img.src = img.dataset.src;
  }
}

const frameQueue = [];
let frameBusy = false;
function videoFrame(id, img) { frameQueue.push([id, img]); if (!frameBusy) nextFrame(); }
function nextFrame() {
  const job = frameQueue.shift();
  if (!job) { frameBusy = false; return; }
  frameBusy = true;
  const [id, img] = job;
  const v = document.createElement("video");
  v.crossOrigin = "anonymous"; v.muted = true; v.preload = "auto";
  const finish = () => { v.removeAttribute("src"); v.load(); setTimeout(nextFrame, 30); };
  const timer = setTimeout(finish, 8000);
  v.onloadeddata = () => { v.currentTime = Math.min(0.5, (v.duration || 1) / 3); };
  v.onseeked = () => {
    clearTimeout(timer);
    try {
      const c = document.createElement("canvas"), s = 480 / Math.max(v.videoWidth, v.videoHeight);
      c.width = Math.round(v.videoWidth * s); c.height = Math.round(v.videoHeight * s);
      c.getContext("2d").drawImage(v, 0, 0, c.width, c.height);
      const url = c.toDataURL("image/jpeg", 0.84);
      api.save_frame(id, url);
      if (img.isConnected) { img.onload = () => { img.classList.add("in"); img.previousElementSibling.hidden = true; }; img.src = url; }
    } catch { /* codec not available here: the tile keeps its plain look */ }
    finish();
  };
  v.onerror = () => { clearTimeout(timer); finish(); };
  v.src = `${S.base}/media/${id}`;
}

// selection
function toggle(id, on) {
  const want = on ?? !S.sel.has(id);
  want ? S.sel.add(id) : S.sel.delete(id);
  const t = $(`.tile[data-id="${id}"]`);
  if (t) { t.classList.toggle("sel", want); t.setAttribute("aria-checked", want); }
}
function refreshSelectionUi() {
  $("#library").classList.toggle("selecting", S.sel.size > 0);
  $$("[data-day-select]").forEach((b) => {
    const ids = $$(".tile", b.closest(".day")).map((t) => t.dataset.id);
    b.textContent = ids.every((id) => S.sel.has(id)) ? "Deseleziona giorno" : "Seleziona giorno";
  });
  $("#select-all").textContent = S.visible.length && S.visible.every((i) => S.sel.has(i.id)) ? "Deseleziona tutto" : "Seleziona tutto";
  updateSelbar();
}
function updateSelbar() {
  const n = S.sel.size;
  $("#selbar").hidden = !n || S.view !== "gallery" || S.state.phase !== "ready";
  $("#sel-count").textContent = nf.format(n);
  $("#sel-noun").textContent = n === 1 ? "selezionato" : "selezionati";
  $("#sel-size").textContent = bytes([...S.sel].reduce((a, id) => a + (S.byId.get(id)?.size || 0), 0));
}

$("#days").addEventListener("click", (e) => {
  const daySel = e.target.closest("[data-day-select]");
  if (daySel) {
    const ids = $$(".tile", daySel.closest(".day")).map((t) => t.dataset.id);
    const on = !ids.every((id) => S.sel.has(id));
    ids.forEach((id) => toggle(id, on));
    refreshSelectionUi();
    return;
  }
  const tile = e.target.closest(".tile");
  if (!tile) return;
  const id = tile.dataset.id;
  if (e.shiftKey && S.anchor) {
    const ids = S.visible.map((i) => i.id), a = ids.indexOf(S.anchor), b = ids.indexOf(id);
    if (a >= 0 && b >= 0) ids.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((x) => toggle(x, true));
  } else if (e.target.closest(".pick") || S.sel.size || e.ctrlKey) {
    toggle(id);
  } else {
    openViewer(id);
    return;
  }
  S.anchor = id;
  refreshSelectionUi();
});
$("#days").addEventListener("dblclick", (e) => { const t = e.target.closest(".tile"); if (t) openViewer(t.dataset.id); });
$("#days").addEventListener("keydown", (e) => {
  const t = e.target.closest(".tile");
  if (!t) return;
  if (e.key === " ") { e.preventDefault(); toggle(t.dataset.id); refreshSelectionUi(); }
  if (e.key === "Enter") openViewer(t.dataset.id);
});

$("#select-all").addEventListener("click", () => {
  const on = !S.visible.every((i) => S.sel.has(i.id));
  S.visible.forEach((i) => toggle(i.id, on));
  refreshSelectionUi();
});
$("#sel-clear").addEventListener("click", () => { [...S.sel].forEach((id) => toggle(id, false)); refreshSelectionUi(); });

// filters
$("#kind-seg").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  $$("#kind-seg button").forEach((x) => x.setAttribute("aria-checked", x === b));
  S.filter.kind = b.dataset.kind; renderGallery();
});
$("#date-from").addEventListener("change", (e) => { S.filter.from = e.target.value; renderGallery(); });
$("#date-to").addEventListener("change", (e) => { S.filter.to = e.target.value; renderGallery(); });
$("#album").addEventListener("change", (e) => { S.filter.album = e.target.value; renderGallery(); });
for (const [id, key] of [["#fav-chip", "fav"], ["#new-chip", "hideDone"]])
  $(id).addEventListener("click", (e) => {
    S.filter[key] = !S.filter[key];
    e.currentTarget.setAttribute("aria-pressed", S.filter[key]);
    renderGallery();
  });
$("#cloud-close").addEventListener("click", () => { sessionStorage.cloudSeen = String(S.cloudOnly); $("#cloud-notice").hidden = true; });
function setZoom(d) {
  const z = Math.max(0, Math.min(2, (S.settings.thumb_size ?? 1) + d));
  S.settings.thumb_size = z;
  document.documentElement.style.setProperty("--tile", `${TILES[z]}px`);
  if (d) api.set_settings({ thumb_size: z });
}
$("#zoom-in").addEventListener("click", () => setZoom(1));
$("#zoom-out").addEventListener("click", () => setZoom(-1));

// ------------------------------------------------------------------ viewer
let vIndex = -1;
function openViewer(id) {
  vIndex = S.visible.findIndex((i) => i.id === id);
  if (vIndex < 0) return;
  const d = $("#viewer");
  if (!d.open) d.showModal();
  showViewer();
}
function showViewer() {
  const it = S.visible[vIndex];
  const stage = $("#v-stage");
  stage.innerHTML = "";
  $("#v-name").textContent = it.name;
  $("#v-info").textContent = [dtFmt.format(it.date * 1000), bytes(it.size), it.kind === "video" ? dur(it.dur || 0) : it.live ? "Live Photo" : "", it.done ? "già sul PC" : ""].filter(Boolean).join(" · ");
  if (it.kind === "video") {
    const v = document.createElement("video");
    v.controls = true; v.autoplay = true; v.src = `${S.base}/media/${it.id}`;
    v.onerror = () => { stage.innerHTML = `<div class="msg"><span>Questo video non si può vedere qui, ma si copia senza problemi.</span></div>`; };
    stage.append(v);
  } else {
    const img = new Image();
    img.alt = it.name;
    img.src = `${S.base}/preview/${it.id}`;
    img.onerror = () => { stage.innerHTML = `<div class="msg"><span>Anteprima non disponibile, ma la foto si copia senza problemi.</span></div>`; };
    stage.append(img);
  }
  const on = S.sel.has(it.id);
  $("#v-select").classList.toggle("on", on);
  $("#v-select-text").textContent = on ? "Selezionato" : "Seleziona";
  $("#v-prev").hidden = vIndex <= 0;
  $("#v-next").hidden = vIndex >= S.visible.length - 1;
}
function step(d) { const n = vIndex + d; if (n >= 0 && n < S.visible.length) { vIndex = n; showViewer(); } }
$("#v-prev").addEventListener("click", () => step(-1));
$("#v-next").addEventListener("click", () => step(1));
$("#v-close").addEventListener("click", () => $("#viewer").close());
$("#v-select").addEventListener("click", () => { toggle(S.visible[vIndex].id); refreshSelectionUi(); showViewerSel(); });
function showViewerSel() { const on = S.sel.has(S.visible[vIndex].id); $("#v-select").classList.toggle("on", on); $("#v-select-text").textContent = on ? "Selezionato" : "Seleziona"; }
$("#viewer").addEventListener("close", () => { $("#v-stage").innerHTML = ""; });
document.addEventListener("keydown", (e) => {
  if ($("#viewer").open) {
    if (e.key === "ArrowRight") step(1);
    if (e.key === "ArrowLeft") step(-1);
    if (e.key === " ") { e.preventDefault(); $("#v-select").click(); }
    return;
  }
  if (S.view !== "gallery" || $("#copy-dialog").open || /INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) return;
  if (e.key === "a" && e.ctrlKey) { e.preventDefault(); S.visible.forEach((i) => toggle(i.id, true)); refreshSelectionUi(); }
  if (e.key === "Escape" && S.sel.size) { [...S.sel].forEach((id) => toggle(id, false)); refreshSelectionUi(); }
});

// ------------------------------------------------------------------ copy
const copyOpts = () => ({
  dest: S.copyDest || S.settings.destination,
  folder: $("#copy-folder").value.trim(),
  layout: $("#copy-layout button[aria-checked=true]")?.dataset.v || S.settings.layout,
  split: $("#copy-split").checked,
});
function segValue(sel, v) { $$(`${sel} button`).forEach((b) => b.setAttribute("aria-checked", b.dataset.v === v)); }

$("#sel-copy").addEventListener("click", () => {
  S.copyDest = S.settings.destination;
  $("#copy-dest").textContent = S.copyDest;
  $("#copy-folder").value = S.filter.album || S.lastFolder || "";
  segValue("#copy-layout", S.settings.layout);
  $("#copy-split").checked = S.settings.split;
  showPane("copy-setup");
  $("#copy-dialog").showModal();
  estimate();
});
$("#copy-layout").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { segValue("#copy-layout", b.dataset.v); estimate(); } });
$("#copy-split").addEventListener("change", estimate);
$("#copy-folder").addEventListener("input", () => { clearTimeout(estimate.t); estimate.t = setTimeout(estimate, 250); });
$("#copy-dest-btn").addEventListener("click", async () => {
  const p = await api.choose_folder(S.copyDest);
  if (p) { S.copyDest = p; $("#copy-dest").textContent = p; estimate(); }
});

async function estimate() {
  const r = await api.estimate([...S.sel], copyOpts());
  const n = S.sel.size;
  const lack = r.free != null && r.bytes > r.free;
  $("#copy-summary").innerHTML = `
    <span class="big">${plural(r.files, "file", "file")} · ${bytes(r.bytes)}</span>
    ${r.already ? `<small>${plural(r.already, "file è", "file sono")} già sul PC e ${r.already === 1 ? "verrà saltato" : "verranno saltati"}.</small>` : ""}
    ${lack ? `<span class="warn">Spazio libero insufficiente: ${bytes(r.free)} disponibili.</span>` : r.free != null ? `<small>Liberi sul disco: ${bytes(r.free)}</small>` : ""}
    <small>Per esempio in ${esc(r.example)}</small>`;
  $("#copy-go-text").textContent = `Copia ${plural(n, "elemento", "elementi")}`;
  $("#copy-go").disabled = lack || !n;
}

function showPane(id) { ["copy-setup", "copy-progress", "copy-done"].forEach((p) => ($(`#${p}`).hidden = p !== id)); }

$("#copy-go").addEventListener("click", async () => {
  const opts = copyOpts();
  S.lastFolder = opts.folder;
  const r = await api.start_transfer([...S.sel], opts);
  if (r.error) { toast(r.error === "busy" ? "C'è già una copia in corso." : "L'iPhone non è più collegato."); return; }
  S.job = r.job;
  $("#bar-fill").style.width = "0%";
  $("#prog-files").textContent = "";
  $("#prog-bytes").textContent = "";
  $("#prog-current").textContent = "";
  showPane("copy-progress");
});
$("#copy-cancel").addEventListener("click", () => { api.cancel_transfer(); $("#copy-cancel").disabled = true; });
$("#copy-dialog").addEventListener("cancel", (e) => { if (!$("#copy-progress").hidden) e.preventDefault(); });

function progress(p) {
  if ($("#copy-progress").hidden) return;
  const pct = p.total ? (100 * p.bytes) / p.total : 0;
  $("#bar-fill").style.width = `${pct}%`;
  $("#prog-files").textContent = `${nf.format(Math.min(p.files + 1, p.count))} di ${nf.format(p.count)}`;
  $("#prog-bytes").textContent = `${bytes(p.bytes)} di ${bytes(p.total)}${p.speed > 0 ? ` · ${bytes(p.speed)}/s` : ""}${p.eta != null && p.files > 0 ? ` · ${duration(p.eta)}` : ""}`;
  $("#prog-current").textContent = p.current;
}

function transferDone(d) {
  $("#copy-cancel").disabled = false;
  const dlg = $("#copy-dialog");
  if (!dlg.open) dlg.showModal();
  showPane("copy-done");
  S.doneFolder = d.folder;
  S.doneJob = d.job;
  const title = { done: "Fatto", partial: "Fatto, con qualche errore", cancelled: "Copia interrotta", interrupted: "L'iPhone si è scollegato", nospace: "Spazio insufficiente", failed: "Qualcosa non ha funzionato" }[d.status] || "Fatto";
  $("#done-title").textContent = title;
  let text = "";
  if (d.status === "nospace") text = `Servono ${bytes(d.need)}, sul disco ce ne sono ${bytes(d.free)}. Libera spazio o scegli un'altra cartella.`;
  else if (d.status === "failed") text = d.message || "";
  else {
    text = d.copied ? `${plural(d.copied, "file copiato", "file copiati")} e verificati, identici all'originale.` : "Nessun file nuovo da copiare.";
    if (d.skipped) text += ` ${plural(d.skipped, "file era", "file erano")} già sul PC.`;
    if (d.status === "interrupted") text += " Ricollega l'iPhone e premi Riprendi: quello che è già stato copiato non viene ricopiato.";
    if (d.status === "cancelled") text += " Puoi riprendere più tardi da Trasferimenti.";
  }
  $("#done-text").textContent = text;
  const errs = (d.errors || []).filter(([rel]) => rel);
  $("#done-errors").hidden = !errs.length || d.status === "interrupted";
  $("#done-errors").innerHTML = errs.map(([rel, msg]) => `<li>${esc(rel.split("/").pop())}: ${esc(msg)}</li>`).join("");
  $("#done-resume").hidden = !["interrupted", "cancelled", "partial"].includes(d.status);
  $("#done-open").hidden = !d.copied && !d.skipped;
  $(".done-art").style.animation = "none"; void $(".done-art").offsetWidth; $(".done-art").style.animation = "";
  if (d.status === "done" || d.status === "partial") { [...S.sel].forEach((id) => toggle(id, false)); refreshSelectionUi(); }
  loadItems();
}
$("#done-open").addEventListener("click", () => api.open_folder(S.doneFolder));
$("#done-resume").addEventListener("click", async () => {
  const r = await api.resume(S.doneJob);
  if (r.error) { toast("Ricollega lo stesso iPhone per riprendere."); return; }
  S.job = r.job; showPane("copy-progress");
});
$$("[data-close]").forEach((b) => b.addEventListener("click", () => b.closest("dialog").close()));

// ------------------------------------------------------------------ history
const STATUS = { done: "Completato", partial: "Con errori", interrupted: "Interrotto", cancelled: "Annullato", failed: "Non riuscito", running: "In corso" };
async function loadHistory() {
  const jobs = await api.history();
  $("#jobs-empty").hidden = !!jobs.length;
  $("#jobs").innerHTML = jobs.map((j) => `
    <li class="job">
      <div class="job-main">
        <strong>${esc(dtFmt.format(j.started * 1000))}</strong>
        <span class="meta">${plural(j.copied, "file copiato", "file copiati")}${j.skipped ? ` · ${plural(j.skipped, "già presente", "già presenti")}` : ""}${j.copied ? ` · ${bytes(j.bytes)}` : ""} · da ${esc(j.device)}</span>
        <span class="dest">${esc(j.dest)}</span>
      </div>
      <div class="job-actions">
        <span class="status ${j.status}">${STATUS[j.status] || j.status}</span>
        ${["interrupted", "cancelled", "partial"].includes(j.status) ? `<button type="button" class="ghost" data-resume="${j.id}"><span data-icon="arrow-clockwise"></span>Riprendi</button>` : ""}
        <button type="button" class="ghost" data-open="${esc(j.dest)}"><span data-icon="folder-simple"></span>Apri</button>
      </div>
      ${j.errors.length ? `<details><summary>${plural(j.errors.length, "errore", "errori")}</summary>${j.errors.map((e) => `<div>${esc((e.rel || "").split("/").pop())} ${esc(e.error)}</div>`).join("")}</details>` : ""}
    </li>`).join("");
  icons($("#jobs"));
}
$("#jobs").addEventListener("click", async (e) => {
  const o = e.target.closest("[data-open]"), r = e.target.closest("[data-resume]");
  if (o) api.open_folder(o.dataset.open);
  if (r) {
    const res = await api.resume(+r.dataset.resume);
    if (res.error) { toast("Collega lo stesso iPhone per riprendere."); return; }
    S.job = res.job; showPane("copy-progress"); $("#copy-dialog").showModal();
  }
});

// ------------------------------------------------------------------ requests
const KIND = { idea: "Idea", bug: "Problema", other: "Altro" };
$("#req-kind").addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return;
  $$("#req-kind button").forEach((x) => x.setAttribute("aria-checked", x === b));
  S.reqKind = b.dataset.kind;
  $("#req-diag").checked = S.reqKind === "bug";
  $("#req-text").placeholder = { idea: "Cosa ti piacerebbe avere?", bug: "Cosa stavi facendo e cosa è successo?", other: "Scrivi qui" }[S.reqKind];
});
// photos: the picker, Ctrl+V of a screenshot, or a drop on the form; at most 4
S.reqImages = [];
const MAX_PICS = 4;
function renderPics() {
  $("#req-thumbs").innerHTML = S.reqImages.map((p, i) => `
    <li class="req-thumb"><img src="${p.thumb}" alt="Foto ${i + 1}">
      <button type="button" data-i="${i}" aria-label="Togli foto ${i + 1}"><span data-icon="x"></span></button></li>`).join("");
  icons($("#req-thumbs"));
  const full = S.reqImages.length >= MAX_PICS;
  $("#req-pick").disabled = full;
  $("#req-hint").hidden = full || S.reqImages.length > 0;
}
function addPics(list) {
  S.reqImages = S.reqImages.concat(list || []).slice(0, MAX_PICS);
  renderPics();
}
$("#req-thumbs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-i]"); if (!b) return;
  S.reqImages.splice(+b.dataset.i, 1);
  renderPics();
});
$("#req-pick").addEventListener("click", async () => addPics(await api.pick_images()));
function readAsDataURL(file) {
  return new Promise((ok, ko) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = ko; r.readAsDataURL(file); });
}
async function takeFiles(files) {
  for (const f of files) {
    if (!f.type.startsWith("image/") || S.reqImages.length >= MAX_PICS) continue;
    addPics(await api.paste_image(await readAsDataURL(f)));
  }
}
$("#req-text").addEventListener("paste", (e) => {
  const files = [...(e.clipboardData?.files || [])].filter((f) => f.type.startsWith("image/"));
  if (files.length) { e.preventDefault(); takeFiles(files); }
});
const form = $("#request-form");
form.addEventListener("dragover", (e) => { e.preventDefault(); form.classList.add("drop"); });
form.addEventListener("dragleave", () => form.classList.remove("drop"));
form.addEventListener("drop", (e) => { e.preventDefault(); form.classList.remove("drop"); takeFiles([...e.dataTransfer.files]); });

$("#request-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = $("#req-text").value.trim();
  if (!text) { $("#req-text").focus(); return; }
  $("#req-send").disabled = true;
  await api.send_request(S.reqKind, text, $("#req-diag").checked, S.reqImages.map((p) => p.id));
  $("#req-text").value = "";
  S.reqImages = [];
  renderPics();
  $("#req-send").disabled = false;
  toast("Richiesta inviata");
  loadRequests();
  setTimeout(loadRequests, 2500);
});
async function loadRequests() {
  const r = await api.requests();
  $("#reqs-empty").hidden = !!r.items.length;
  $("#reqs").innerHTML = r.items.map((q) => `
    <li class="req">
      <div class="req-head"><span class="kind">${KIND[q.kind] || "Altro"}</span><span>${esc(dtFmt.format(q.at * 1000))}</span>
        <span class="status ${q.sent ? "done" : "interrupted"}">${q.sent ? "Consegnata" : "In attesa di invio"}</span></div>
      <p>${esc(q.text)}</p>
    </li>`).join("");
}

// ------------------------------------------------------------------ settings
function applyTheme(id) {
  document.documentElement.dataset.theme = id;
}
function renderSettings() {
  const s = S.settings;
  $("#themes").innerHTML = THEMES.map((t) => `
    <button type="button" class="theme" role="radio" aria-checked="${s.theme === t.id}" data-theme-id="${t.id}">
      <span class="theme-swatch" style="background:${t.s}"><i style="background:${t.g}"></i><span class="s"><b style="background:${t.a}"></b></span></span>
      <span class="theme-name">${t.name}<span data-icon="paw-print-fill"></span></span>
    </button>`).join("");
  icons($("#themes"));
  $("#set-dest").textContent = s.destination;
  segValue("#set-layout", s.layout);
  $$("[data-set]").forEach((el) => (el.checked = !!s[el.dataset.set]));
  $("#set-version").textContent = S.version;
}
async function saveSettings(changes) { S.settings = await api.set_settings(changes); }
$("#themes").addEventListener("click", (e) => {
  const b = e.target.closest("[data-theme-id]"); if (!b) return;
  applyTheme(b.dataset.themeId); saveSettings({ theme: b.dataset.themeId }).then(renderSettings);
  $$("#themes .theme").forEach((x) => x.setAttribute("aria-checked", x === b));
});
$("#set-layout").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) { segValue("#set-layout", b.dataset.v); saveSettings({ layout: b.dataset.v }); } });
$$("[data-set]").forEach((el) => el.addEventListener("change", () => saveSettings({ [el.dataset.set]: el.checked })));
$("#set-dest-btn").addEventListener("click", async () => {
  const p = await api.choose_folder(S.settings.destination);
  if (p) { await saveSettings({ destination: p }); $("#set-dest").textContent = p; }
});
$("#set-logs").addEventListener("click", () => api.open_logs());
$("#set-check").addEventListener("click", async () => {
  $("#set-update-status").textContent = "Controllo…";
  const u = await api.check_update();
  $("#set-update-status").textContent = u ? `È disponibile la versione ${u.version}` : "Hai l'ultima versione";
  if (u) showUpdate(u);
});

// ------------------------------------------------------------------ updates
function showUpdate(u) {
  S.update = u;
  $("#update-pill").hidden = false;
  $("#update-text").textContent = `Versione ${u.version} pronta`;
}
function notesHtml(md) {
  const lines = String(md || "").split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const items = lines.filter((l) => /^[-*]\s/.test(l)).map((l) => `<li>${esc(l.replace(/^[-*]\s+/, ""))}</li>`);
  const text = lines.filter((l) => !/^[-*]\s/.test(l) && !/^#/.test(l)).map((l) => `<p>${esc(l)}</p>`);
  return text.join("") + (items.length ? `<ul>${items.join("")}</ul>` : "");
}
$("#update-pill").addEventListener("click", () => {
  $("#update-title").textContent = `Versione ${S.update.version}`;
  $("#update-notes").innerHTML = notesHtml(S.update.notes) || "<p>Miglioramenti e correzioni.</p>";
  $("#update-bar").hidden = true;
  $("#update-go").hidden = false; $("#update-go").disabled = false;
  $("#update-later").textContent = "Più tardi";
  $("#update-dialog").showModal();
});
$("#update-go").addEventListener("click", async () => {
  $("#update-go").disabled = true;
  $("#update-bar").hidden = false;
  const r = await api.install_update();
  if (r.error) {
    $("#update-bar").hidden = true; $("#update-go").disabled = false;
    toast(r.error === "busy" ? "Aspetta che finisca la copia." : r.error === "dev" ? "Aggiornamento disponibile solo nell'app installata." : "Download non riuscito, riprova più tardi.");
  }
});
function showNews(version, notes) {
  if (!notes) return;
  $("#update-title").textContent = `Novità della versione ${version}`;
  $("#update-notes").innerHTML = notesHtml(notes);
  $("#update-bar").hidden = true;
  $("#update-go").hidden = true;
  $("#update-later").textContent = "Chiudi";
  $("#update-dialog").showModal();
}

// ------------------------------------------------------------------ start
$$(".nav button, [data-go]").forEach((b) => b.addEventListener("click", () => go(b.dataset.go)));

async function start() {
  icons();
  const init = await api.init();
  S.base = init.base;
  S.settings = init.settings;
  S.version = init.version;
  applyTheme(S.settings.theme);
  setZoom(0);
  $("#version").textContent = `Versione ${init.version}`;
  if (init.update) showUpdate(init.update);
  setState(init.state);
  if (init.news) showNews(init.version, init.news);
  if (S.settings.check_updates) api.check_update().then((u) => { if (u) showUpdate(u); }).catch(() => {});
  if (new URLSearchParams(location.search).get("view")) go(new URLSearchParams(location.search).get("view"));
}

if (new URLSearchParams(location.search).has("dev")) { api = httpApi(); start(); pollEvents(); }
else if (window.pywebview?.api) { api = window.pywebview.api; start(); }
else window.addEventListener("pywebviewready", () => { api = window.pywebview.api; start(); });
