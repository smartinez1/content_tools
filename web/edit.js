// Edit tab: trim, 9:16 crop and sound for screen recordings (editor.py).
// Self-contained; it reacts to the "ct:tab" event snippets.js fires when the tab changes and
// reuses reelsSvg() from app.js for the Instagram overlay.
(() => {
  const $ = (id) => document.getElementById(id);
  const els = {
    video: $("editVideo"), wrap: $("editVideoWrap"), crop: $("editCrop"), noVideo: $("editNoVideo"),
    info: $("editInfo"), length: $("editLength"),
    start: $("editStart"), end: $("editEnd"),
    btnIn: $("btnSetIn"), btnOut: $("btnSetOut"), btnRange: $("btnPlayRange"),
    source: $("editSource"), btnRefresh: $("btnEditRefresh"), sourceNote: $("editSourceNote"), btnProxy: $("btnEditProxy"),
    result: $("editResult"), overlay: $("editOverlay"), reels: $("editReels"), safe: $("editSafe"),
    zoom: $("editZoom"), zoomVal: $("editZoomVal"), btnCenter: $("btnEditCenter"), btnShot: $("btnEditShot"),
    cropNote: $("editCropNote"),
    btnMatch: $("btnEditMatch"), matchNote: $("editMatchNote"),
    fadeIn: $("editFadeIn"), fadeOut: $("editFadeOut"),
    name: $("editName"), outDir: $("editOutDir"), btnExport: $("btnEditExport"),
    jobCard: $("editJobCard"), jobTitle: $("editJobTitle"), jobBar: $("editJobBar"),
    jobMessage: $("editJobMessage"), btnCancel: $("btnEditCancel"),
  };
  const OUT_W = 1080, OUT_H = 1920, MAX_UPSCALE_OK = 1.5;
  const SOURCE_KEY = "ct.edit.source";
  const audioMode = () => document.querySelector('input[name="editAudio"]:checked')?.value || "recording";

  let data = null;
  let cur = null; // the selected source from /api/edit-sources
  let st = { cx: 0.5, cy: 0.5 };
  let safeBox = { top: 270, bottom: 450, sides: 60 };
  let started = false;
  let jobTimer = null, jobId = null;
  let shotTimer = null, saveTimer = null, shotSeq = 0;
  let rangeStop = null;

  // ---------------- crop maths (mirrors editor.crop_rect) ----------------
  function cropRect() {
    if (!cur) return null;
    const zoom = Math.min(8, Math.max(1, Number(els.zoom.value) || 1));
    const aspect = OUT_W / OUT_H;
    const fullH = Math.min(cur.height, cur.width / aspect);
    const h = Math.max(2, Math.floor(fullH / zoom / 2) * 2);
    const w = Math.min(Math.floor(cur.width / 2) * 2, Math.max(2, Math.round(h * aspect / 2) * 2));
    const x = Math.min(Math.max(Math.round(st.cx * cur.width - w / 2), 0), cur.width - w);
    const y = Math.min(Math.max(Math.round(st.cy * cur.height - h / 2), 0), cur.height - h);
    return { x, y, w, h };
  }

  function drawCrop() {
    const r = cropRect();
    els.crop.hidden = !r;
    if (!r) return;
    const pct = (v, total) => `${(v / total) * 100}%`;
    Object.assign(els.crop.style, {
      left: pct(r.x, cur.width), top: pct(r.y, cur.height),
      width: pct(r.w, cur.width), height: pct(r.h, cur.height),
    });
    const up = OUT_W / r.w;
    els.cropNote.textContent =
      `Crop ${r.w}x${r.h} of ${cur.width}x${cur.height}, enlarged ${up.toFixed(2)}x to 1080x1920.` +
      (up > MAX_UPSCALE_OK ? " It will look soft: zoom out or record bigger." : "");
    els.cropNote.style.color = up > MAX_UPSCALE_OK ? "var(--accent-danger)" : "";
    els.zoomVal.textContent = Number(els.zoom.value).toFixed(1);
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

  function settings() {
    const mode = audioMode();
    return {
      start: Number(els.start.value) || 0,
      end: Number(els.end.value) || 0,
      cx: st.cx, cy: st.cy, zoom: Number(els.zoom.value) || 1,
      audio: mode,
      fade_in: Number(els.fadeIn.value) || 0, fade_out: Number(els.fadeOut.value) || 0,
    };
  }

  async function shot() {
    if (!cur || !cur.playable) return;
    const mine = ++shotSeq;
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
      drawOverlay();
    } catch (e) {
      els.cropNote.textContent = `Preview failed: ${e.message}`;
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
  const changed = () => { drawCrop(); updateLength(); shotSoon(); saveSoon(); };

  function updateLength() {
    const len = (Number(els.end.value) || 0) - (Number(els.start.value) || 0);
    els.length.textContent = len > 0 ? `${len.toFixed(2)} s` : "";
  }

  // ---------------- loading ----------------
  const song = () => (typeof currentSong !== "undefined" ? currentSong : null);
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
    st = { cx: sv.cx ?? 0.5, cy: sv.cy ?? 0.5 };
    els.zoom.value = sv.zoom ?? 1;
    els.start.value = sv.start ?? 0;
    els.end.value = sv.end ?? src.duration.toFixed(2);
    els.fadeIn.value = sv.fade_in ?? 0;
    els.fadeOut.value = sv.fade_out ?? 0;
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
    drawCrop();
    updateLength();
  }

  // ---------------- interactions ----------------
  function setupDrag() {
    const grip = document.createElement("div");
    grip.className = "edit-grip";
    grip.title = "Drag to move the crop";
    grip.textContent = "✥";
    els.crop.append(grip);
    let drag = null;
    grip.addEventListener("pointerdown", (e) => {
      drag = { x: e.clientX, y: e.clientY, cx: st.cx, cy: st.cy };
      grip.setPointerCapture(e.pointerId);
      e.preventDefault();
    });
    grip.addEventListener("pointermove", (e) => {
      if (!drag) return;
      const box = els.video.getBoundingClientRect();
      st.cx = Math.min(1, Math.max(0, drag.cx + (e.clientX - drag.x) / box.width));
      st.cy = Math.min(1, Math.max(0, drag.cy + (e.clientY - drag.y) / box.height));
      drawCrop();
    });
    const end = () => { if (drag) { drag = null; changed(); } };
    grip.addEventListener("pointerup", end);
    grip.addEventListener("pointercancel", end);
  }

  function playRange() {
    const a = Number(els.start.value) || 0, b = Number(els.end.value) || 0;
    if (b <= a) return;
    els.video.currentTime = a;
    els.video.play();
    clearInterval(rangeStop);
    rangeStop = setInterval(() => {
      if (els.video.currentTime >= b || els.video.paused) { els.video.pause(); clearInterval(rangeStop); }
    }, 50);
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
        body: JSON.stringify({ song: song(), path: cur.path, at: Number(els.start.value) || 0 }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      const m = Math.floor(d.position / 60);
      els.matchNote.textContent = d.reliable
        ? `Found: your "in" point is at ${m}:${(d.position - m * 60).toFixed(2).padStart(5, "0")} of the master (${Math.round(d.confidence * 100)}% match).`
        : `No clear match (${Math.round(d.confidence * 100)}%). The export would use the recording's own sound.`;
      els.matchNote.style.color = d.reliable ? "" : "var(--accent-danger)";
    } catch (e) {
      els.matchNote.textContent = `Match failed: ${e.message}`;
    } finally {
      els.btnMatch.disabled = false;
    }
  }

  // ---------------- export ----------------
  async function exportNow() {
    if (!cur) return;
    if (audioMode() === "master" && !data?.master) { els.jobCard.style.display = ""; els.jobMessage.textContent = "This song has no master audio: use the recording's sound."; return; }
    els.btnExport.disabled = true;
    els.jobCard.style.display = "";
    els.jobBar.style.width = "3%";
    els.jobMessage.textContent = "Starting...";
    els.jobMessage.style.color = "";
    try {
      const r = await fetch("/api/edit-export", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ song: song(), path: cur.path, name: els.name.value, settings: settings() }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      jobId = d.job_id;
    } catch (e) {
      els.jobMessage.textContent = `Error: ${e.message}`;
      els.jobMessage.style.color = "var(--accent-danger)";
      els.btnExport.disabled = false;
      return;
    }
    const mine = jobId;
    jobTimer = setInterval(async () => {
      try {
        const job = await (await fetch(`/api/jobs/${mine}`)).json();
        els.jobBar.style.width = `${Math.max(3, Math.min(100, job.progress))}%`;
        els.jobMessage.textContent = job.message;
        if (["completed", "failed", "cancelled"].includes(job.status)) {
          clearInterval(jobTimer);
          els.btnExport.disabled = false;
          if (job.status === "completed" && job.output_url) {
            els.jobMessage.innerHTML = "";
            els.jobMessage.append(job.message + " ");
            const a = document.createElement("a");
            a.href = job.output_url;
            a.target = "_blank";
            a.textContent = "Open";
            els.jobMessage.append(a);
          } else if (job.status === "failed") {
            els.jobMessage.style.color = "var(--accent-danger)";
          }
        }
      } catch (_) { /* keep polling */ }
    }, 600);
  }

  // ---------------- wiring ----------------
  function setup() {
    setupDrag();
    els.source.addEventListener("change", () => select(data.sources.find((s) => s.path === els.source.value) || null));
    els.btnRefresh.addEventListener("click", load);
    els.btnProxy.addEventListener("click", proxy);
    els.zoom.addEventListener("input", () => { drawCrop(); });
    els.zoom.addEventListener("change", changed);
    els.btnCenter.addEventListener("click", () => { st = { cx: 0.5, cy: 0.5 }; changed(); });
    els.btnShot.addEventListener("click", shot);
    [els.reels, els.safe].forEach((c) => c.addEventListener("change", drawOverlay));
    [els.start, els.end, els.fadeIn, els.fadeOut].forEach((c) => c.addEventListener("change", changed));
    document.querySelectorAll('input[name="editAudio"]').forEach((r) => r.addEventListener("change", saveSoon));
    els.btnIn.addEventListener("click", () => { els.start.value = els.video.currentTime.toFixed(2); changed(); });
    els.btnOut.addEventListener("click", () => { els.end.value = els.video.currentTime.toFixed(2); changed(); });
    els.btnRange.addEventListener("click", playRange);
    els.video.addEventListener("seeked", shotSoon);
    els.video.addEventListener("loadedmetadata", shotSoon);
    els.btnMatch.addEventListener("click", match);
    els.btnExport.addEventListener("click", exportNow);
    els.btnCancel.addEventListener("click", () => { if (jobId) fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }); });
    fetch("/api/safe-area").then((r) => r.json()).then((d) => {
      safeBox = { top: d.default.top, bottom: d.default.bottom, sides: d.default.sides };
      drawOverlay();
    }).catch(() => {});
  }

  document.addEventListener("ct:tab", (e) => {
    if (e.detail !== "edit") { els.video.pause(); return; }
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
