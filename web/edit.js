// Edit tab: cut the edges, trim on a timeline, 9:16 crop / fit, sound, the Studio look (Lo-Fi
// effects + lyrics) and export for screen recordings (editor.py).
// Self-contained; it reacts to the "ct:tab" event snippets.js fires when the tab changes, reuses
// reelsSvg() / styleState / aestheticState from app.js and RangeStrip from rangestrip.js.
(() => {
  const $ = (id) => document.getElementById(id);
  const { fmt, parseTime } = RangeStrip;
  const els = {
    video: $("editVideo"), wrap: $("editVideoWrap"), crop: $("editCrop"), region: $("editRegion"), noVideo: $("editNoVideo"),
    info: $("editInfo"), length: $("editLength"),
    mode: $("editMode"), cutBox: $("editCutBox"),
    cutT: $("editCutT"), cutB: $("editCutB"), cutL: $("editCutL"), cutR: $("editCutR"), btnCutReset: $("btnCutReset"),
    strip: $("editStrip"), stripSel: $("editStripSel"), stripHead: $("editStripHead"),
    start: $("editStart"), end: $("editEnd"), loop: $("editLoop"), btnRange: $("btnPlayRange"),
    source: $("editSource"), btnRefresh: $("btnEditRefresh"), sourceNote: $("editSourceNote"), btnProxy: $("btnEditProxy"),
    result: $("editResult"), overlay: $("editOverlay"), reels: $("editReels"), safe: $("editSafe"),
    zoom: $("editZoom"), zoomVal: $("editZoomVal"), zoomGroup: $("editZoomGroup"),
    fitY: $("editFitY"), fitYVal: $("editFitYVal"), fitYGroup: $("editFitYGroup"),
    btnCenter: $("btnEditCenter"), btnShot: $("btnEditShot"), cropNote: $("editCropNote"),
    shotNote: $("editShotNote"), btnJump: $("btnJumpLyric"),
    look: $("editLook"), fx: $("editFx"), captions: $("editCaptions"), safeArea: $("editSafeArea"),
    nudge: $("editNudge"), nudgeVal: $("editNudgeVal"), nudgeGroup: $("editNudgeGroup"), lookNote: $("editLookNote"),
    btnPreview: $("btnEditPreview"),
    btnMatch: $("btnEditMatch"), matchNote: $("editMatchNote"),
    fadeIn: $("editFadeIn"), fadeOut: $("editFadeOut"),
    name: $("editName"), outDir: $("editOutDir"), btnExport: $("btnEditExport"),
    jobCard: $("editJobCard"), jobTitle: $("editJobTitle"), jobBar: $("editJobBar"),
    jobMessage: $("editJobMessage"), btnCancel: $("btnEditCancel"),
  };
  const OUT_W = 1080, OUT_H = 1920, MAX_UPSCALE_OK = 1.5, MIN_REGION = 64, NUDGE = 0.1;
  const SOURCE_KEY = "ct.edit.source";
  const audioMode = () => document.querySelector('input[name="editAudio"]:checked')?.value || "recording";
  const framing = () => document.querySelector('input[name="editFraming"]:checked')?.value || "fill";
  const even = (v) => Math.round(v / 2) * 2;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const tval = (el) => { const v = parseTime(el.value); return Number.isFinite(v) ? v : 0; };

  let data = null;
  let cur = null; // the selected source from /api/edit-sources
  let st = { cx: 0.5, cy: 0.5, region: null };
  let mode = "frame"; // "frame" (move the 9:16 window) | "cut" (cut the edges)
  let safeBox = { top: 270, bottom: 450, sides: 60 };
  let presets = {};
  let started = false;
  let jobTimer = null, jobId = null;
  let shotTimer = null, saveTimer = null, shotSeq = 0;
  let stripCtl = null;

  const song = () => (typeof currentSong !== "undefined" ? currentSong : null);
  const fullRegion = () => (cur ? [0, 0, cur.width - (cur.width % 2), cur.height - (cur.height % 2)] : [0, 0, 0, 0]);
  const isFull = (r) => { const f = fullRegion(); return r.every((v, i) => v === f[i]); };
  const duration = () => (cur?.duration || (Number.isFinite(els.video.duration) ? els.video.duration : 0));

  // ---------------- crop maths (mirrors editor.crop_rect / picture_geometry) ----------------
  function cropRect() {
    if (!cur) return null;
    const [rx, ry, rw, rh] = st.region || fullRegion();
    if (framing() === "fit") return { x: rx, y: ry, w: rw, h: rh };
    const zoom = clamp(Number(els.zoom.value) || 1, 1, 8);
    const aspect = OUT_W / OUT_H;
    const fullH = Math.min(rh, rw / aspect);
    const h = Math.max(2, Math.floor(fullH / zoom / 2) * 2);
    const w = Math.min(Math.floor(rw / 2) * 2, Math.max(2, Math.round(h * aspect / 2) * 2));
    const x = Math.floor(clamp(Math.round(st.cx * cur.width - w / 2), rx, rx + rw - w) / 2) * 2;
    const y = Math.floor(clamp(Math.round(st.cy * cur.height - h / 2), ry, ry + rh - h) / 2) * 2;
    return { x, y, w, h };
  }

  const pct = (v, total) => `${(v / total) * 100}%`;
  function place(el, r) {
    Object.assign(el.style, { left: pct(r.x, cur.width), top: pct(r.y, cur.height), width: pct(r.w, cur.width), height: pct(r.h, cur.height) });
  }

  function drawCrop() {
    const r = cropRect();
    const fit = framing() === "fit";
    els.crop.hidden = !r || fit;
    els.zoomGroup.hidden = fit;
    els.fitYGroup.hidden = !fit;
    els.wrap.classList.toggle("cutting", mode === "cut");
    els.cutBox.hidden = mode !== "cut";
    const reg = st.region;
    els.region.hidden = !cur || !reg || (mode !== "cut" && isFull(reg));
    els.zoomVal.textContent = Number(els.zoom.value).toFixed(1);
    els.fitYVal.textContent = Math.round(Number(els.fitY.value) * 100);
    els.nudgeVal.textContent = Number(els.nudge.value).toFixed(2);
    if (!r) return;
    if (!els.region.hidden) place(els.region, { x: reg[0], y: reg[1], w: reg[2], h: reg[3] });
    if (!els.crop.hidden) place(els.crop, r);
    const scale = fit ? Math.min(OUT_W / r.w, OUT_H / r.h) : OUT_W / r.w;
    els.cropNote.textContent = fit
      ? `The cut area ${r.w}x${r.h} of ${cur.width}x${cur.height} is shown ${scale >= 1 ? "enlarged" : "reduced"} ${(scale >= 1 ? scale : 1 / scale).toFixed(2)}x.`
      : `Crop ${r.w}x${r.h} of ${cur.width}x${cur.height}, enlarged ${scale.toFixed(2)}x to 1080x1920.`;
    const soft = scale > MAX_UPSCALE_OK;
    if (soft) els.cropNote.textContent += " It will look soft: zoom out or record bigger.";
    els.cropNote.style.color = soft ? "var(--accent-danger)" : "";
  }

  function syncCut() {
    const [x, y, w, h] = st.region || fullRegion();
    els.cutT.value = y;
    els.cutL.value = x;
    els.cutB.value = cur.height - (y + h);
    els.cutR.value = cur.width - (x + w);
  }

  function setMode(next) {
    mode = next;
    els.mode.querySelectorAll(".fmt-btn").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
    drawCrop();
  }

  // ---------------- 9:16 result preview ----------------
  function drawOverlay() {
    const showReels = els.reels.checked, showBox = els.safe.checked;
    els.overlay.hidden = !(showReels || showBox) || els.result.hidden;
    if (els.overlay.hidden) return;
    let inner = showReels && typeof reelsSvg === "function" ? reelsSvg() : "";
    if (showBox) {
      inner += `<rect x="${safeBox.sides}" y="${safeBox.top}" width="${OUT_W - 2 * safeBox.sides}" ` +
        `height="${OUT_H - safeBox.top - safeBox.bottom}" fill="none" stroke="#22d3ee" stroke-width="4" stroke-dasharray="22 14"/>`;
    }
    els.overlay.innerHTML = `<svg viewBox="0 0 ${OUT_W} ${OUT_H}" preserveAspectRatio="none">${inner}</svg>`;
  }

  // ---------------- the Studio look ----------------
  function studioStyle() {
    let look = {};
    if (typeof styleState !== "undefined" && (typeof FORMAT === "undefined" || FORMAT.id === "mobile")) look = styleState;
    else {
      try { look = (JSON.parse(localStorage.getItem("ct.styleByFormat") || "{}") || {}).mobile || {}; } catch (_) { look = {}; }
    }
    const { time_offset: _ignored, ...rest } = look;
    return { ...rest };
  }
  const studioAesthetics = () => (typeof aestheticState !== "undefined" ? { ...aestheticState } : {});

  function lookPayload() {
    const v = els.look.value || "studio";
    let style = studioStyle();
    let aesthetics = studioAesthetics();
    const name = v.startsWith("preset:") ? v.slice(7) : "";
    const p = name ? presets[name] : null;
    if (p) {
      if (p.style) style = { ...style, ...p.style };
      if (p.aesthetics) aesthetics = { ...aesthetics, ...p.aesthetics };
    }
    return { source: p ? "preset" : "studio", preset: p ? name : "", style, aesthetics };
  }

  async function loadPresets() {
    try {
      presets = await (await fetch("/api/presets")).json();
    } catch (_) { presets = {}; }
    const keep = els.look.value;
    const entries = Object.entries(presets);
    els.look.replaceChildren(new Option("Same as Studio (the sliders you have open there)", "studio"));
    for (const [label, pick] of [["Built-in", (p) => p.builtin], ["My presets", (p) => !p.builtin]]) {
      const group = entries.filter(([, p]) => pick(p));
      if (!group.length) continue;
      const og = document.createElement("optgroup");
      og.label = label;
      og.append(...group.map(([name]) => new Option(name, `preset:${name}`)));
      els.look.append(og);
    }
    if ([...els.look.options].some((o) => o.value === keep)) els.look.value = keep;
  }

  function syncLookControls() {
    const lyricsOk = !!(data?.master && data?.lyrics_ready);
    els.captions.disabled = !lyricsOk;
    if (!lyricsOk) els.captions.checked = false;
    els.nudgeGroup.hidden = !els.captions.checked;
    els.lookNote.textContent = lyricsOk
      ? (els.captions.checked ? "Lyrics are placed by finding this recording inside the song's master, so the in point needs audible music." : "")
      : !data?.master ? "Lyrics need the song's master (add it in the Songs tab)." : "Lyrics need timings: run Re-align in the Studio.";
  }

  function settings() {
    return {
      start: tval(els.start),
      end: tval(els.end),
      cx: st.cx, cy: st.cy, zoom: Number(els.zoom.value) || 1,
      region: st.region || fullRegion(),
      framing: framing(), fit_y: Number(els.fitY.value),
      audio: audioMode(),
      fade_in: Number(els.fadeIn.value) || 0, fade_out: Number(els.fadeOut.value) || 0,
      fx: els.fx.checked, captions: els.captions.checked, safe_area: els.safeArea.checked,
      lyrics_nudge: Number(els.nudge.value) || 0,
      look: lookPayload(),
    };
  }

  let jumpTo = null; // source time of the next lyric line, for the "Jump" button
  async function shot() {
    if (!cur || !cur.playable) return;
    const mine = ++shotSeq;
    const heavy = els.fx.checked || els.captions.checked;
    els.result.style.opacity = "0.55";
    els.shotNote.style.color = "";
    if (heavy) els.shotNote.textContent = "Rendering the preview" + (els.captions.checked ? " (finding the song in the master the first time can take a few seconds)" : "") + "...";
    try {
      const r = await fetch("/api/edit-frame", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ song: song(), path: cur.path, t: els.video.currentTime || 0, ...settings() }),
      });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
      const blob = await r.blob();
      if (mine !== shotSeq) return; // a newer request is in flight
      const old = els.result.src;
      els.result.src = URL.createObjectURL(blob);
      if (old.startsWith("blob:")) URL.revokeObjectURL(old);
      els.result.hidden = false;
      els.result.style.opacity = "";
      drawOverlay();
      // say what the picture shows: effects and whether a lyric line is on screen right now
      const bits = [];
      if (els.fx.checked) bits.push("Lo-Fi effects on");
      jumpTo = null;
      const lyr = r.headers.get("X-Lyrics");
      if (lyr === "on") bits.push("lyrics on");
      else if (lyr === "none") {
        const next = parseFloat(r.headers.get("X-Lyrics-Next"));
        bits.push("no lyric is sung at this moment");
        if (Number.isFinite(next)) { jumpTo = tval(els.start) + next; bits.push(`the next line starts ${fmt(next)} into the clip`); }
      }
      els.shotNote.textContent = bits.join(" · ");
      els.btnJump.hidden = jumpTo === null;
    } catch (e) {
      if (mine !== shotSeq) return;
      els.result.style.opacity = "";
      els.btnJump.hidden = true;
      els.shotNote.textContent = `Preview failed: ${e.message}`;
      els.shotNote.style.color = "var(--accent-danger)";
    }
  }
  const shotSoon = () => { clearTimeout(shotTimer); shotTimer = setTimeout(shot, 250); };

  function saveSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      if (!cur) return;
      cur.settings = settings();
      fetch("/api/edit-settings", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ song: song(), path: cur.path, settings: cur.settings }),
      }).catch(() => {});
    }, 500);
  }

  function updateLength() {
    const len = tval(els.end) - tval(els.start);
    els.length.textContent = len > 0 ? `${len.toFixed(2)} s` : "";
    stripCtl?.draw();
  }
  const changed = () => { drawCrop(); updateLength(); syncLookControls(); shotSoon(); saveSoon(); };

  function setTime(which, value) {
    const d = duration() || Infinity;
    const v = clamp(Number.isFinite(Number(value)) ? Number(value) : parseTime(value) || 0, 0, d);
    if (which === "start") {
      els.start.value = fmt(v);
      if (tval(els.end) <= v) els.end.value = fmt(Math.min(d, v + 5));
    } else {
      els.end.value = fmt(v);
      if (tval(els.start) >= v) els.start.value = fmt(Math.max(0, v - 5));
    }
    changed();
  }

  // ---------------- loading ----------------
  let loadedFor = null;

  async function load() {
    loadedFor = song();
    if (!loadedFor) {
      data = null;
      els.source.replaceChildren(new Option("(pick a song first)", ""));
      els.sourceNote.textContent = "Pick a song in the header.";
      select(null);
      return;
    }
    els.source.replaceChildren(new Option("Reading the footage...", ""));
    try {
      const r = await fetch(`/api/edit-sources?song=${encodeURIComponent(loadedFor)}`);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
      data = await r.json();
    } catch (e) {
      els.source.replaceChildren(new Option(`Could not load: ${e.message}`, ""));
      return;
    }
    els.outDir.textContent = data.output;
    const masterRadio = document.querySelector('input[name="editAudio"][value="master"]');
    if (masterRadio) {
      masterRadio.disabled = !data.master;
      if (!data.master && masterRadio.checked) document.querySelector('input[name="editAudio"][value="recording"]').checked = true;
    }
    if (!data.sources.length) {
      els.source.replaceChildren(new Option("(no footage yet)", ""));
      els.sourceNote.textContent =
        `No editable footage in "${data.folder}". Open the Songs tab to drop a recording onto this song, ` +
        `or assign one from the inbox ("${data.inbox}").`;
      select(null);
      return;
    }
    els.sourceNote.textContent = `${data.sources.length} video(s) in this song's footage.`;
    els.source.replaceChildren(...data.sources.map((s) => new Option(s.label || s.name, s.path)));
    let want = "";
    try { want = localStorage.getItem(`${SOURCE_KEY}.${loadedFor}`) || ""; } catch (_) { /* ignore */ }
    const pick = data.sources.find((s) => s.path === want) || data.sources[0];
    els.source.value = pick.path;
    select(pick);
  }

  function select(src) {
    cur = src;
    els.result.hidden = true;
    els.matchNote.textContent = "";
    els.btnProxy.hidden = true;
    els.noVideo.hidden = true;
    els.wrap.hidden = !src;
    if (!src) { els.info.textContent = "Pick a recording on the right."; els.video.removeAttribute("src"); drawOverlay(); return; }
    try { localStorage.setItem(`${SOURCE_KEY}.${song()}`, src.path); } catch (_) { /* ignore */ }
    const sv = src.settings || {};
    const remembered = data?.edit_defaults?.regions?.[`${src.width}x${src.height}`];
    st = {
      cx: sv.cx ?? 0.5, cy: sv.cy ?? 0.5,
      region: Array.isArray(sv.region) ? [...sv.region] : Array.isArray(remembered) ? [...remembered] : fullRegion(),
    };
    els.zoom.value = sv.zoom ?? 1;
    els.fitY.value = sv.fit_y ?? 0.5;
    const fr = document.querySelector(`input[name="editFraming"][value="${sv.framing === "fit" ? "fit" : "fill"}"]`);
    if (fr) fr.checked = true;
    els.start.value = fmt(sv.start ?? 0);
    els.end.value = fmt(sv.end ?? src.duration);
    els.fadeIn.value = sv.fade_in ?? 0;
    els.fadeOut.value = sv.fade_out ?? 0;
    els.fx.checked = !!sv.fx;
    els.captions.checked = !!sv.captions;
    els.safeArea.checked = !!sv.safe_area;
    els.nudge.value = sv.lyrics_nudge ?? 0;
    const wantLook = sv.look?.source === "preset" && sv.look.preset ? `preset:${sv.look.preset}` : "studio";
    els.look.value = [...els.look.options].some((o) => o.value === wantLook) ? wantLook : "studio";
    const radio = document.querySelector(`input[name="editAudio"][value="${sv.audio || "recording"}"]`);
    if (radio) radio.checked = true;
    els.name.value = `${src.name.replace(/\.[^.]+$/, "")} - edit`;
    els.info.textContent = `${src.width}x${src.height} @ ${src.fps} fps, ${src.duration.toFixed(1)} s, ${src.size_mb} MB` +
      (src.has_audio ? "" : ", no sound");
    if (src.playable) {
      els.video.src = src.url;
    } else {
      els.video.removeAttribute("src");
      els.noVideo.hidden = false;
      els.noVideo.textContent = "This format can't play in the browser. Prepare a preview copy (the export always uses the original).";
      els.btnProxy.hidden = false;
      els.wrap.hidden = true;
    }
    syncCut();
    syncLookControls();
    drawCrop();
    updateLength();
  }

  // ---------------- interactions ----------------
  function setupDrag() {
    // Frame mode: drag anywhere on the picture (except the player's control bar) to move the 9:16
    // window. The crop box itself ignores the mouse so the controls stay usable, hence the listener
    // on the wrapper.
    const CONTROLS_PX = 52;
    const grip = document.createElement("div");
    grip.className = "edit-grip";
    grip.textContent = "✥";
    els.crop.append(grip);
    let drag = null;
    let wasDrag = false;
    const movable = () => cur && mode === "frame" && framing() === "fill";
    const inPicture = (e) => {
      const box = els.video.getBoundingClientRect();
      return e.clientY < box.bottom - CONTROLS_PX && e.clientY >= box.top && e.clientX >= box.left && e.clientX <= box.right;
    };
    els.wrap.addEventListener("pointerdown", (e) => {
      if (!movable() || e.button !== 0 || e.target.closest(".edit-rh") || !inPicture(e)) return;
      drag = { x: e.clientX, y: e.clientY, cx: st.cx, cy: st.cy, moved: false };
      els.wrap.setPointerCapture(e.pointerId);
    });
    els.wrap.addEventListener("pointermove", (e) => {
      if (!drag) { els.wrap.style.cursor = movable() && inPicture(e) ? "move" : ""; return; }
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true;
      const box = els.video.getBoundingClientRect();
      st.cx = clamp(drag.cx + dx / box.width, 0, 1);
      st.cy = clamp(drag.cy + dy / box.height, 0, 1);
      drawCrop();
    });
    const end = (e) => {
      if (!drag) return;
      const moved = drag.moved;
      wasDrag = moved;
      drag = null;
      if (els.wrap.hasPointerCapture?.(e.pointerId)) els.wrap.releasePointerCapture(e.pointerId);
      if (moved) changed();
    };
    els.wrap.addEventListener("pointerup", end);
    els.wrap.addEventListener("pointercancel", end);
    // a drag must not also toggle play/pause
    els.wrap.addEventListener("click", (e) => { if (wasDrag) { wasDrag = false; e.stopPropagation(); e.preventDefault(); } }, true);
    // arrow keys nudge the crop when the picture has focus
    els.wrap.tabIndex = 0;
    els.wrap.addEventListener("keydown", (e) => {
      const step = e.shiftKey ? 0.05 : 0.01;
      const d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
      if (!d || !movable() || e.target !== els.wrap) return;
      e.preventDefault();
      st.cx = clamp(st.cx + d[0], 0, 1);
      st.cy = clamp(st.cy + d[1], 0, 1);
      drawCrop();
      shotSoon();
      saveSoon();
    });
  }

  function setupRegion() {
    els.region.querySelectorAll(".edit-rh").forEach((h) => {
      h.addEventListener("pointerdown", (e) => {
        if (!cur || mode !== "cut" || e.button !== 0) return;
        e.preventDefault();
        e.stopPropagation();
        const dir = h.dataset.h;
        const [x0, y0, w0, h0] = st.region || fullRegion();
        const box = els.video.getBoundingClientRect();
        const kx = cur.width / box.width, ky = cur.height / box.height;
        const px = e.clientX, py = e.clientY;
        h.setPointerCapture(e.pointerId);
        const move = (ev) => {
          const dx = (ev.clientX - px) * kx, dy = (ev.clientY - py) * ky;
          let x = x0, y = y0, w = w0, hh = h0;
          if (dir.includes("w")) { const nx = clamp(x0 + dx, 0, x0 + w0 - MIN_REGION); w = w0 + (x0 - nx); x = nx; }
          if (dir.includes("e")) w = clamp(w0 + dx, MIN_REGION, cur.width - x0);
          if (dir.includes("n")) { const ny = clamp(y0 + dy, 0, y0 + h0 - MIN_REGION); hh = h0 + (y0 - ny); y = ny; }
          if (dir.includes("s")) hh = clamp(h0 + dy, MIN_REGION, cur.height - y0);
          st.region = [even(x), even(y), even(w), even(hh)];
          syncCut();
          drawCrop();
        };
        const up = () => {
          h.removeEventListener("pointermove", move);
          h.removeEventListener("pointerup", up);
          h.removeEventListener("pointercancel", up);
          changed();
        };
        h.addEventListener("pointermove", move);
        h.addEventListener("pointerup", up);
        h.addEventListener("pointercancel", up);
      });
    });
    const fromInputs = () => {
      if (!cur) return;
      const n = (el) => Math.max(0, Number(el.value) || 0);
      const f = fullRegion();
      const x = clamp(n(els.cutL), 0, f[2] - MIN_REGION), y = clamp(n(els.cutT), 0, f[3] - MIN_REGION);
      const w = clamp(cur.width - x - n(els.cutR), MIN_REGION, f[2] - x), h = clamp(cur.height - y - n(els.cutB), MIN_REGION, f[3] - y);
      st.region = [even(x), even(y), even(w), even(h)];
      syncCut();
      changed();
    };
    [els.cutT, els.cutB, els.cutL, els.cutR].forEach((i) => i.addEventListener("change", fromInputs));
    els.btnCutReset.addEventListener("click", () => { st.region = fullRegion(); syncCut(); changed(); });
  }

  async function proxy() {
    if (!cur) return;
    els.btnProxy.disabled = true;
    els.btnProxy.textContent = "Preparing...";
    try {
      const r = await fetch("/api/edit-proxy", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ song: song(), path: cur.path }),
      });
      const { job_id } = await r.json();
      const t = setInterval(async () => {
        const job = await (await fetch(`/api/jobs/${job_id}`)).json();
        if (["completed", "failed", "cancelled"].includes(job.status)) {
          clearInterval(t);
          els.btnProxy.disabled = false;
          els.btnProxy.textContent = "Prepare preview (this format can't play in the browser)";
          if (job.status === "completed") {
            const keep = cur.path;
            await load();
            const again = data.sources.find((s) => s.path === keep);
            if (again) { els.source.value = keep; select(again); }
          } else {
            els.sourceNote.textContent = job.message;
          }
        }
      }, 800);
    } catch (e) {
      els.btnProxy.disabled = false;
      els.sourceNote.textContent = `Could not start: ${e.message}`;
    }
  }

  async function match() {
    if (!cur || !data?.master) { els.matchNote.textContent = "This song has no master audio yet (add it in the Songs tab)."; return; }
    els.btnMatch.disabled = true;
    els.matchNote.textContent = "Searching the whole master...";
    try {
      const r = await fetch("/api/edit-match", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ song: song(), path: cur.path, at: tval(els.start) }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      els.matchNote.textContent = d.reliable
        ? `Found: your "in" point is at ${fmt(d.position)} of the master (${Math.round(d.confidence * 100)}% match).`
        : `No clear match (${Math.round(d.confidence * 100)}%). The export would use the recording's own sound` +
          (els.captions.checked ? ", and the lyrics can't be placed." : ".");
      els.matchNote.style.color = d.reliable ? "" : "var(--accent-danger)";
    } catch (e) {
      els.matchNote.textContent = `Match failed: ${e.message}`;
    } finally {
      els.btnMatch.disabled = false;
    }
  }

  // ---------------- jobs: export and the 5 s preview ----------------
  function setBusy(busy) { [els.btnExport, els.btnPreview].forEach((b) => { b.disabled = busy; }); }

  async function runJob(url, body, title, onDone) {
    els.jobCard.style.display = "";
    els.jobTitle.textContent = title;
    els.jobBar.style.width = "3%";
    els.jobMessage.textContent = "Starting...";
    els.jobMessage.style.color = "";
    setBusy(true);
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      jobId = d.job_id;
    } catch (e) {
      els.jobMessage.textContent = `Error: ${e.message}`;
      els.jobMessage.style.color = "var(--accent-danger)";
      setBusy(false);
      return;
    }
    const mine = jobId;
    clearInterval(jobTimer);
    jobTimer = setInterval(async () => {
      try {
        const job = await (await fetch(`/api/jobs/${mine}`)).json();
        els.jobBar.style.width = `${Math.max(3, Math.min(100, job.progress))}%`;
        els.jobMessage.textContent = job.message;
        if (["completed", "failed", "cancelled"].includes(job.status)) {
          clearInterval(jobTimer);
          setBusy(false);
          if (job.status === "completed") onDone(job);
          else if (job.status === "failed") els.jobMessage.style.color = "var(--accent-danger)";
        }
      } catch (_) { /* keep polling */ }
    }, 600);
  }

  function exportNow() {
    if (!cur) return;
    if (audioMode() === "master" && !data?.master) { els.jobCard.style.display = ""; els.jobMessage.textContent = "This song has no master audio: use the recording's sound."; return; }
    runJob("/api/edit-export", { song: song(), path: cur.path, name: els.name.value, settings: settings() }, "Exporting...", (job) => {
      els.jobMessage.textContent = "";
      els.jobMessage.append(`${job.message} `);
      const a = document.createElement("a");
      a.href = job.output_url;
      a.target = "_blank";
      a.textContent = "Open";
      els.jobMessage.append(a);
    });
  }

  function previewNow() {
    if (!cur) return;
    const at = clamp(els.video.currentTime || 0, tval(els.start), Math.max(tval(els.start), tval(els.end) - 0.5));
    runJob("/api/edit-preview", { song: song(), path: cur.path, settings: settings(), at, seconds: 5 }, "Preview", (job) => {
      els.jobMessage.textContent = "Done.";
      const pv = $("previewVideo");
      els.video.pause();
      pv.src = job.output_url;
      $("previewPanel").hidden = false;
      pv.play().catch(() => {});
    });
  }

  // ---------------- wiring ----------------
  function setup() {
    setupDrag();
    setupRegion();
    stripCtl = RangeStrip.create({
      strip: els.strip, sel: els.stripSel, head: els.stripHead, video: els.video,
      duration, range: () => [tval(els.start), tval(els.end)],
      setRange: (s, e) => { els.start.value = fmt(s); els.end.value = fmt(e); updateLength(); },
    });
    // dragging the selection saves once, when the mouse is released
    els.stripSel.addEventListener("pointerup", changed);
    RangeStrip.player({ video: els.video, button: els.btnRange, range: () => [tval(els.start), tval(els.end)], loop: () => els.loop.checked });
    els.video.addEventListener("timeupdate", () => stripCtl.draw());
    els.video.addEventListener("loadedmetadata", () => { stripCtl.draw(); shotSoon(); });

    els.source.addEventListener("change", () => select(data.sources.find((s) => s.path === els.source.value) || null));
    els.btnRefresh.addEventListener("click", load);
    els.btnProxy.addEventListener("click", proxy);
    els.mode.querySelectorAll(".fmt-btn").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
    els.zoom.addEventListener("input", drawCrop);
    els.zoom.addEventListener("change", changed);
    els.fitY.addEventListener("input", drawCrop);
    els.fitY.addEventListener("change", changed);
    els.nudge.addEventListener("input", drawCrop);
    els.nudge.addEventListener("change", changed);
    document.querySelectorAll('input[name="editFraming"]').forEach((r) => r.addEventListener("change", changed));
    [els.look, els.fx, els.captions, els.safeArea].forEach((c) => c.addEventListener("change", changed));
    els.btnCenter.addEventListener("click", () => { st.cx = 0.5; st.cy = 0.5; changed(); });
    els.btnShot.addEventListener("click", shot);
    els.btnJump.addEventListener("click", () => { if (jumpTo !== null) els.video.currentTime = jumpTo; });
    [els.reels, els.safe].forEach((c) => c.addEventListener("change", drawOverlay));
    [els.fadeIn, els.fadeOut].forEach((c) => c.addEventListener("change", changed));
    els.start.addEventListener("change", () => setTime("start", tval(els.start)));
    els.end.addEventListener("change", () => setTime("end", tval(els.end)));
    document.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => {
      const now = els.video.currentTime || 0;
      switch (b.dataset.edit) {
        case "start-": setTime("start", tval(els.start) - NUDGE); break;
        case "start+": setTime("start", tval(els.start) + NUDGE); break;
        case "end-": setTime("end", tval(els.end) - NUDGE); break;
        case "end+": setTime("end", tval(els.end) + NUDGE); break;
        case "start-now": setTime("start", now); break;
        case "end-now": setTime("end", now); break;
      }
      els.video.currentTime = b.dataset.edit.startsWith("start") ? tval(els.start) : tval(els.end);
    }));
    document.querySelectorAll('input[name="editAudio"]').forEach((r) => r.addEventListener("change", saveSoon));
    els.video.addEventListener("seeked", shotSoon);
    els.btnMatch.addEventListener("click", match);
    els.btnPreview.addEventListener("click", previewNow);
    els.btnExport.addEventListener("click", exportNow);
    els.btnCancel.addEventListener("click", () => { if (jobId) fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }); });
    fetch("/api/safe-area").then((r) => r.json()).then((d) => {
      safeBox = { top: d.default.top, bottom: d.default.bottom, sides: d.default.sides };
      drawOverlay();
    }).catch(() => {});
    loadPresets();
  }

  document.addEventListener("ct:tab", (e) => {
    if (e.detail !== "edit") { els.video.pause(); return; }
    loadPresets();
    if (!started || loadedFor !== song()) { started = true; load(); }
  });
  document.addEventListener("ct:song", () => { if (window.ctActiveTab === "edit") load(); });
  // snippets.js restores the last tab before this file's listener exists
  document.addEventListener("DOMContentLoaded", () => {
    let last = "";
    try { last = localStorage.getItem("ct.activeTab") || ""; } catch (_) { /* ignore */ }
    if (last === "edit" && !started) { started = true; load(); }
  });
  document.addEventListener("DOMContentLoaded", setup);
})();
