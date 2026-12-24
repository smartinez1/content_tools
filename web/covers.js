// Covers tab: still images (single / album art) with the same Lo-Fi effects as the videos.
// The picture is rendered by the server (POST /api/covers/preview) every time a control moves, so what you see is
// exactly what gets saved. Controls come from GET /api/covers/schema (the cover's own knobs + the effect schema).
(() => {
  const { $, el, api } = Ct;
  const KEY = "ct.cover";
  const els = {};
  let schema = null;
  let state = null;          // the settings sent to the server (flat, with state.fx = the effect settings)
  let picture = null;        // project-relative path of the picture being edited
  let sources = [];
  let started = false;
  let req = 0;               // latest preview wins
  let abort = null;
  let timer = null;
  let shownUrl = null;
  const own = {};            // own knob -> { input, value }
  const fxEls = {};          // effect knob -> { input, value }
  const fxToggles = {};      // effect toggle -> checkbox
  const ownToggles = {};     // the cover's own switches (the logo) -> checkbox
  let logoSelect = null;
  let logoScreen = null;
  let defaultLogo = null;

  const clone = (o) => JSON.parse(JSON.stringify(o));
  const decimals = (step) => (String(step).includes(".") ? String(step).split(".")[1].length : 0);
  const fmt = (v, step) => Number(v).toFixed(decimals(step));

  // ---------------------------------------------------------------- state

  function merged(partial) {
    const out = clone(schema.defaults);
    Object.assign(out, partial || {});
    out.fx = { ...schema.defaults.fx, ...((partial || {}).fx || {}) };
    return out;
  }

  function remember() {
    try { localStorage.setItem(KEY, JSON.stringify({ path: picture, settings: state })); } catch (_) { /* private mode */ }
  }

  function restore() {
    try {
      const saved = JSON.parse(localStorage.getItem(KEY) || "null");
      if (saved && saved.settings) {
        state = merged(saved.settings);
        return saved.path || null;
      }
    } catch (_) { /* ignore */ }
    state = merged({});
    return null;
  }

  // ---------------------------------------------------------------- preview

  function schedule(delay = 140) {
    remember();
    clearTimeout(timer);
    timer = setTimeout(render, delay);
  }

  async function render() {
    if (!picture) return;
    const mine = ++req;
    if (abort) abort.abort();
    abort = new AbortController();
    els.busy.hidden = false;
    try {
      const res = await fetch("/api/covers/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: picture, settings: state }),
        signal: abort.signal,
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `HTTP ${res.status}`);
      }
      const blob = await res.blob();
      if (mine !== req) return;
      show(URL.createObjectURL(blob));
      els.info.textContent = `${picture.split("/").pop()}`;
    } catch (err) {
      if (err.name === "AbortError") return;
      els.info.textContent = `Error: ${err.message}`;
    } finally {
      if (mine === req) els.busy.hidden = true;
    }
  }

  function show(url) {
    if (shownUrl && shownUrl.startsWith("blob:")) URL.revokeObjectURL(shownUrl);
    shownUrl = url;
    els.img.src = url;
    els.img.hidden = false;
    els.empty.hidden = true;
  }

  // ---------------------------------------------------------------- controls

  function slider(spec, value, onInput) {
    const row = el("div", { className: "fx-row" });
    if (spec.hint) row.title = spec.hint;
    const label = el("label", {}, el("span", { className: "fx-label", textContent: spec.label }), " ",
      el("span", { className: "fx-val" }));
    const input = el("input", { type: "range", min: spec.min, max: spec.max, step: spec.step });
    const valueEl = label.querySelector(".fx-val");
    const set = (v) => { input.value = v; valueEl.textContent = fmt(v, spec.step); };
    set(value);
    input.addEventListener("input", () => {
      const v = spec.kind === "int" || Number.isInteger(spec.step) ? Math.round(Number(input.value)) : Number(input.value);
      valueEl.textContent = fmt(v, spec.step);
      onInput(v);
      schedule();
    });
    row.append(label, input);
    return { row, input, set };
  }

  function card({ title, hint, toggle, onReset }) {
    const box = el("section", { className: "fx-card" });
    box.innerHTML = `<header class="fx-card-head">${toggle ? '<input type="checkbox" class="fx-toggle" aria-label="Enable">' : ""}
      <button type="button" class="fx-expand" aria-expanded="false"><span class="fx-title"></span><span class="fx-hint"></span></button>
      <button type="button" class="mini fx-reset" title="Reset this section">↺</button></header>
      <div class="fx-card-body" hidden></div>`;
    box.querySelector(".fx-title").textContent = title;
    box.querySelector(".fx-hint").textContent = hint || "";
    const body = box.querySelector(".fx-card-body");
    const expand = box.querySelector(".fx-expand");
    expand.addEventListener("click", () => {
      body.hidden = !body.hidden;
      expand.setAttribute("aria-expanded", String(!body.hidden));
      box.classList.toggle("open", !body.hidden);
    });
    box.querySelector(".fx-reset").addEventListener("click", onReset);
    return { box, body, toggle: box.querySelector(".fx-toggle"), open: () => expand.click() };
  }

  function buildOwn() {
    els.own.replaceChildren();
    schema.groups.forEach((group, i) => {
      const names = Object.keys(schema.fields).filter((n) => schema.fields[n].group === group.id);
      const c = card({
        title: group.label, hint: group.hint, toggle: !!group.toggle,
        onReset: () => {
          names.forEach((n) => { state[n] = schema.defaults[n]; own[n].set(state[n]); });
          if (group.id === "logo") { state.logo_path = ""; state.logo_screen = true; fillLogoControls(); }
          schedule(0);
        },
      });
      if (group.toggle) {
        ownToggles[group.toggle] = c.toggle;
        c.toggle.addEventListener("change", () => { state[group.toggle] = c.toggle.checked; schedule(0); });
      }
      if (group.id === "logo") {
        logoSelect = el("select", { className: "full-select", title: "The picture used as the logo" });
        logoSelect.addEventListener("change", () => { state.logo_path = logoSelect.value; schedule(0); });
        const screen = el("input", { type: "checkbox" });
        logoScreen = screen;
        screen.addEventListener("change", () => { state.logo_screen = screen.checked; schedule(0); });
        c.body.append(logoSelect, el("label", { className: "switch-label", title: "Black disappears and only the light part stays" }, screen, " Hide the black (screen)"));
      }
      names.forEach((name) => {
        const spec = { ...schema.fields[name], kind: name === "seed" ? "int" : "float" };
        const s2 = slider(spec, state[name], (v) => { state[name] = v; });
        own[name] = { set: s2.set };
        c.body.appendChild(s2.row);
      });
      els.own.appendChild(c.box);
      if (i < 2) c.open();
    });
    fillLogoControls();
  }

  // the logo picker lists the project logo first, then every picture
  function fillLogoControls() {
    if (!logoSelect) return;
    const first = el("option", { value: "", textContent: defaultLogo ? `Project logo (${defaultLogo.split("/").pop()})` : "Project logo (none found)" });
    logoSelect.replaceChildren(first, ...sources.map((s) => el("option", { value: s.path, textContent: s.path })));
    if (state.logo_path && !sources.some((s) => s.path === state.logo_path)) {
      logoSelect.append(el("option", { value: state.logo_path, textContent: state.logo_path }));
    }
    logoSelect.value = state.logo_path || "";
    if (logoScreen) logoScreen.checked = !!state.logo_screen;
  }

  function buildFx() {
    els.fx.replaceChildren();
    const fx = schema.fx;
    fx.groups.forEach((group) => {
      const names = Object.keys(fx.fields).filter((n) => fx.fields[n].group === group.id && fx.fields[n].ui);
      const c = card({
        title: group.label, hint: group.hint, toggle: !!group.toggle,
        onReset: () => {
          if (group.toggle) { state.fx[group.toggle] = fx.defaults[group.toggle]; fxToggles[group.toggle].checked = !!state.fx[group.toggle]; }
          names.forEach((n) => { state.fx[n] = fx.defaults[n]; fxEls[n].set(state.fx[n]); });
          schedule(0);
        },
      });
      if (group.toggle) {
        fxToggles[group.toggle] = c.toggle;
        c.toggle.addEventListener("change", () => { state.fx[group.toggle] = c.toggle.checked; schedule(0); });
      }
      names.forEach((name) => {
        const spec = fx.fields[name];
        const s = slider(spec, state.fx[name], (v) => { state.fx[name] = v; });
        fxEls[name] = { set: s.set };
        c.body.appendChild(s.row);
      });
      els.fx.appendChild(c.box);
    });
  }

  // push `state` into every control
  function sync() {
    Object.entries(own).forEach(([n, o]) => o.set(state[n]));
    Object.entries(fxEls).forEach(([n, o]) => o.set(state.fx[n]));
    Object.entries(fxToggles).forEach(([n, box]) => { box.checked = !!state.fx[n]; });
    Object.entries(ownToggles).forEach(([n, box]) => { box.checked = !!state[n]; });
    fillLogoControls();
    els.project.value = state.name || "";
    els.projectColor.value = state.name_color;
    els.fxOn.checked = !!state.fx.enabled;
    els.title.value = state.title || "";
    els.titleColor.value = state.title_color;
    els.bg.value = state.bg;
    els.size.value = String(state.size);
  }

  function buildPresets() {
    els.presets.replaceChildren(...schema.presets.map((p) => {
      const b = el("button", { type: "button", className: "chip", textContent: p.label, title: p.hint || "" });
      b.addEventListener("click", () => {
        const keep = {
          title: state.title, title_color: state.title_color, name: state.name, name_color: state.name_color,
          logo_on: state.logo_on, logo_path: state.logo_path, logo_screen: state.logo_screen, size: state.size,
        };
        state = merged({ ...p.settings, ...keep });
        sync();
        els.presetNote.textContent = p.hint || "";
        schedule(0);
      });
      return b;
    }));
  }

  // the file types come from the server; quality only shows for the ones where it matters (jpeg, webp)
  function buildFormats() {
    const keep = els.format.value;
    els.format.replaceChildren(...schema.formats.map((f) => el("option", { value: f.id, textContent: f.label })));
    els.format.value = schema.formats.some((f) => f.id === keep) ? keep : "png";
    showQuality();
  }

  function showQuality() {
    const f = schema.formats.find((x) => x.id === els.format.value);
    els.qualityRow.hidden = !(f && f.quality);
    els.qualityVal.textContent = Number(els.quality.value) >= 100 && els.format.value === "webp" ? "100 (lossless)" : els.quality.value;
  }

  function buildSizes() {
    const sizes = [...new Set([...schema.sizes, schema.defaults.size])].sort((a, b) => a - b);
    els.size.replaceChildren(...sizes.map((s) => el("option", { value: String(s), textContent: `${s} × ${s}` })));
  }

  // ---------------------------------------------------------------- pictures

  async function loadSources() {
    try {
      sources = (await api("/api/covers/sources")).images;
    } catch (err) {
      els.grid.innerHTML = "";
      els.grid.append(el("div", { className: "placeholder-msg", textContent: err.message }));
      return;
    }
    if (!sources.length) {
      els.grid.replaceChildren(el("div", { className: "placeholder-msg", textContent: "No pictures yet: drop one on the preview." }));
      return;
    }
    els.grid.replaceChildren(...sources.map((s) => {
      const t = el("button", { type: "button", className: "cover-thumb" + (s.path === picture ? " on" : ""), title: `${s.path} (${s.size_mb} MB)` });
      t.dataset.path = s.path;
      const img = el("img", { loading: "lazy", alt: s.name });
      img.src = `/api/covers/image?path=${encodeURIComponent(s.path)}&thumb=220`;
      t.append(img, el("span", { textContent: s.name }));
      t.addEventListener("click", () => open(s.path));
      return t;
    }));
    fillLogoControls();
  }

  function markActive() {
    els.grid.querySelectorAll(".cover-thumb").forEach((t) => t.classList.toggle("on", t.dataset.path === picture));
  }

  // choose a picture; an exported cover opens its own source with the settings it was made with
  async function open(path) {
    let source = path;
    try {
      const saved = await api(`/api/covers/settings?path=${encodeURIComponent(path)}`);
      if (saved.settings && saved.source) {
        source = saved.source;
        state = merged(saved.settings);
        sync();
      }
    } catch (_) { /* a plain picture */ }
    picture = source;
    if (!els.name.value) els.name.value = `${source.split("/").pop().replace(/\.[^.]+$/, "")} - cover`;
    markActive();
    schedule(0);
  }

  function upload(file) {
    if (!file || !file.type.startsWith("image/")) {
      els.info.textContent = "Drop a picture file (jpg, png, webp).";
      return Promise.resolve();
    }
    els.info.textContent = `Uploading ${file.name}...`;
    return api(`/api/covers/upload?filename=${encodeURIComponent(file.name)}`, { method: "PUT", body: file })
      .then(async (done) => {
        await loadSources();
        els.name.value = "";
        await open(done.path);
      })
      .catch((err) => { els.info.textContent = `Upload failed: ${err.message}`; });
  }

  // ---------------------------------------------------------------- export

  function songId() {
    return ($("songSelect") || {}).value || "";
  }

  function whereNote() {
    const id = songId();
    els.where.textContent = id
      ? `Saved to songs/${id}/exports/covers/ (with its settings, so it can be opened again).`
      : "No song selected: saved to other_pics/.";
  }

  async function exportCover() {
    if (!picture) { els.exportMsg.textContent = "Pick a picture first."; return; }
    els.btnExport.disabled = true;
    els.exportMsg.textContent = `Rendering ${state.size} px...`;
    try {
      const done = await api("/api/covers/export", {
        method: "POST",
        body: { path: picture, settings: state, name: els.name.value.trim(), format: els.format.value, quality: Number(els.quality.value), song: songId() },
      });
      els.exportMsg.textContent = `Saved ${done.path} (${done.size} × ${done.size}, ${done.size_mb} MB).`;
      loadSources();
    } catch (err) {
      els.exportMsg.textContent = `Error: ${err.message}`;
    } finally {
      els.btnExport.disabled = false;
    }
  }

  // ---------------------------------------------------------------- setup

  function dropZone(node) {
    ["dragenter", "dragover"].forEach((ev) => node.addEventListener(ev, (e) => { e.preventDefault(); node.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => node.addEventListener(ev, (e) => { e.preventDefault(); node.classList.remove("over"); }));
    node.addEventListener("drop", (e) => {
      const files = [...e.dataTransfer.files].filter((f) => f.type.startsWith("image/"));
      if (files.length) upload(files[0]);
      else els.info.textContent = "Drop a picture file (jpg, png, webp).";
    });
  }

  function setupEvents() {
    dropZone(els.stage);
    dropZone(els.grid);
    els.btnPick.addEventListener("click", () => els.file.click());
    els.file.addEventListener("change", () => { if (els.file.files[0]) upload(els.file.files[0]); els.file.value = ""; });
    els.btnRefresh.addEventListener("click", loadSources);
    els.project.addEventListener("input", () => { state.name = els.project.value; schedule(); });
    els.projectColor.addEventListener("input", () => { state.name_color = els.projectColor.value; schedule(); });
    els.title.addEventListener("input", () => { state.title = els.title.value; schedule(); });
    els.titleColor.addEventListener("input", () => { state.title_color = els.titleColor.value; schedule(); });
    els.bg.addEventListener("input", () => { state.bg = els.bg.value; schedule(); });
    els.fxOn.addEventListener("change", () => { state.fx.enabled = els.fxOn.checked; schedule(0); });
    els.format.addEventListener("change", () => { showQuality(); try { localStorage.setItem("ct.cover.format", els.format.value); } catch (_) { /* ignore */ } });
    els.quality.addEventListener("input", showQuality);
    els.size.addEventListener("change", () => { state.size = Number(els.size.value); remember(); });
    els.btnReset.addEventListener("click", () => {
      const keep = { title: state.title, name: state.name, size: state.size };
      state = merged(keep);
      sync();
      els.presetNote.textContent = "";
      schedule(0);
    });
    els.btnExport.addEventListener("click", exportCover);
    document.addEventListener("ct:song", whereNote);
    // hold the button: the picture as it is, without the effects
    const original = () => { if (picture) els.img.src = `/api/covers/image?path=${encodeURIComponent(picture)}&thumb=1100`; };
    const back = () => { if (shownUrl) els.img.src = shownUrl; };
    els.btnHold.addEventListener("pointerdown", original);
    ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => els.btnHold.addEventListener(ev, back));
  }

  async function start() {
    started = true;
    try {
      schema = await api("/api/covers/schema");
    } catch (err) {
      els.info.textContent = `Could not load the cover settings: ${err.message}`;
      started = false;
      return;
    }
    defaultLogo = schema.default_logo || null;
    const last = restore();
    await loadSources();
    buildOwn();
    buildFx();
    buildPresets();
    buildSizes();
    buildFormats();
    try { const f = localStorage.getItem("ct.cover.format"); if (f && schema.formats.some((x) => x.id === f)) { els.format.value = f; showQuality(); } } catch (_) { /* ignore */ }
    sync();
    whereNote();
    if (last && sources.some((s) => s.path === last)) {
      picture = last;
      markActive();
      render();
    }
  }

  function setup() {
    const ids = {
      stage: "coverStage", img: "coverImg", empty: "coverEmpty", busy: "coverBusy", info: "coverInfo", grid: "coverGrid",
      btnPick: "btnCoverPick", file: "coverFile", btnRefresh: "btnCoverRefresh", btnHold: "btnCoverHold",
      presets: "coverPresets", presetNote: "coverPresetNote", title: "coverTitle", project: "coverProject", projectColor: "coverProjectColor", titleColor: "coverTitleColor", bg: "coverBg",
      own: "coverOwn", fx: "coverFx", fxOn: "coverFxOn", btnReset: "btnCoverReset", name: "coverName", size: "coverSize",
      format: "coverFormat", quality: "coverQuality", qualityRow: "coverQualityRow", qualityVal: "coverQualityVal", where: "coverWhere", btnExport: "btnCoverExport", exportMsg: "coverExportMsg",
    };
    for (const [k, id] of Object.entries(ids)) els[k] = $(id);
    if (!els.stage) return;
    setupEvents();
    document.addEventListener("ct:tab", (e) => { if (e.detail === "covers" && !started) start(); });
    // snippets.js restores the last tab before this listener exists
    let last = "";
    try { last = localStorage.getItem("ct.activeTab") || ""; } catch (_) { /* ignore */ }
    if (last === "covers" && !started) start();
  }

  document.addEventListener("DOMContentLoaded", setup);
})();
