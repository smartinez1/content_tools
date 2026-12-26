// Edit tab: cut the edges, trim on a timeline, 9:16 crop / fit, sound, the Studio look (Lo-Fi
// effects + lyrics) and export for screen recordings (editor.py).
// Self-contained; it reacts to the "ct:tab" event snippets.js fires when the tab changes, reuses
// reelsSvg() / styleState / aestheticState from app.js and RangeStrip from rangestrip.js.
(() => {
  const { $ } = Ct;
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
    btnLook: $("btnEditLook"), lookSummary: $("editLookSummary"), fx: $("editFx"), captions: $("editCaptions"), safeArea: $("editSafeArea"),
    nudge: $("editNudge"), nudgeVal: $("editNudgeVal"), nudgeGroup: $("editNudgeGroup"), lookNote: $("editLookNote"),
    btnPreview: $("btnEditPreview"),
    beatLock: $("editBeatLock"), beatGrid: $("editBeatGrid"), beatInfo: $("editBeatInfo"), beatCanvas: $("editBeats"),
    songMeta: $("editSongMeta"), fadeNote: $("editFadeNote"),
    logoOut: $("editLogoOut"), tagOn: $("editTag"), brandNote: $("editBrandNote"), btnTagPlay: $("btnEditTagPlay"),
    btnMatch: $("btnEditMatch"), matchNote: $("editMatchNote"),
    version: $("editVersion"), versionNote: $("editVersionNote"), baked: $("editVersionBaked"), bakedRow: $("editVersionBakedRow"),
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
  let started = false;
  let jobTimer = null, jobId = null;
  let shotTimer = null, saveTimer = null, shotSeq = 0;
  let stripCtl = null;
  let beats = []; // the recording's beat times (seconds), steady grid from /api/edit-beats
  let beatSeq = 0;
  let beatsFromHint = false;
  let beatsStale = false; // the song's tempo was edited while this tab was not showing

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

  // ---------------- the look ----------------
  // The caption style and effects belong to the selected video and are edited in the Look tab (the
  // server reads them from song.json); this tab only switches them on or off and places the lyrics.
  function describeLook() {
    const v = typeof selectedVideo === "function" ? selectedVideo() : null;
    return v ? `Look of "${v.tag}" (${v.format}). Change the caption style and effects in the Look tab.`
      : "The caption style and effects of this video are set in the Look tab.";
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

  // One row per saved setting: how to read it off the page and how to put a saved value back. The
  // defaults come from the server (editor.EDIT_DEFAULTS, sent as data.edit_schema).
  const num = (el, fallback = 0) => ({ get: () => (Number(el.value) || fallback), set: (v) => { el.value = v; } });
  // the same intro panel as the Snippets tab (intro.js)
  const intro = CtIntro.create($("editIntro"), {
    styles: [["logo", "Simple logo card"], ["hook", "Hook intro (moving cover, teasers)"], ["none", "No intro"]],
    onChange: () => changed(),
  });
  const check = (el) => ({ get: () => el.checked, set: (v) => { el.checked = !!v; } });
  const radios = (name) => ({
    get: () => document.querySelector(`input[name="${name}"]:checked`)?.value,
    set: (v) => { const r = document.querySelector(`input[name="${name}"][value="${v}"]`); if (r) r.checked = true; },
  });
  const FIELDS = [
    { key: "start", get: () => tval(els.start), set: (v) => { els.start.value = fmt(v ?? 0); } },
    { key: "end", get: () => tval(els.end), set: (v) => { els.end.value = fmt(v ?? cur.duration); } },
    { key: "cx", get: () => st.cx, set: (v) => { st.cx = v; } },
    { key: "cy", get: () => st.cy, set: (v) => { st.cy = v; } },
    {
      key: "region", get: () => st.region || fullRegion(),
      set: (v) => {
        const remembered = data?.edit_defaults?.regions?.[`${cur.width}x${cur.height}`];
        st.region = Array.isArray(v) ? [...v] : Array.isArray(remembered) ? [...remembered] : fullRegion();
      },
    },
    { key: "zoom", ...num(els.zoom, 1) },
    { key: "fit_y", get: () => Number(els.fitY.value), set: (v) => { els.fitY.value = v; } },
    { key: "framing", ...radios("editFraming") },
    { key: "audio", ...radios("editAudio") },
    { key: "version", get: () => els.version.value || null, set: (v) => { els.version.value = v && [...els.version.options].some((o) => o.value === v) ? v : ""; } },
    { key: "version_baked", get: () => !!els.baked.checked && !!els.version.value, set: (v) => { els.baked.checked = !!v; } },
    { key: "fade_in", ...num(els.fadeIn) },
    { key: "fade_out", ...num(els.fadeOut) },
    { key: "lyrics_nudge", ...num(els.nudge) },
    { key: "beat_lock", ...check(els.beatLock) },
    { key: "beat_grid", ...num(els.beatGrid, 1), set: (v) => { els.beatGrid.value = String(v); } },
    { key: "brand_logo_in", get: () => intro.style !== "none", set: (v) => { if (!v) intro.style = "none"; else if (intro.style === "none") intro.style = "logo"; } },
    { key: "intro_style", get: () => (intro.style === "hook" ? "hook" : "logo"), set: (v) => { if (intro.style !== "none") intro.style = v || "logo"; } },
    { key: "intro_text", get: () => intro.text, set: (v) => { intro.text = v; } },
    { key: "brand_logo_out", ...check(els.logoOut) },
    { key: "brand_tag", ...check(els.tagOn) },
    // the toggles of the video's look (saved with the look, not with the edit block)
    { key: "fx", ...check(els.fx), look: true },
    { key: "captions", ...check(els.captions), look: true },
    { key: "safe_area", ...check(els.safeArea), look: true },
  ];
  const settings = () => Object.fromEntries(FIELDS.map((f) => [f.key, f.get()]));
  function applySettings(sv) {
    const schema = data?.edit_schema || {};
    st = { cx: 0.5, cy: 0.5, region: null };
    FIELDS.forEach((f) => f.set(sv[f.key] ?? schema[f.key] ?? (f.look ? false : null)));
  }

  // ---------------- beat lock ----------------
  const beatPeriod = () => (beats.length > 1 ? (beats[beats.length - 1] - beats[0]) / (beats.length - 1) : 0);
  const gridStep = () => Number(els.beatGrid.value) || 1;
  const locked = () => els.beatLock.checked && beats.length > 1;
  // the times In / Out snap to: every beat, every half beat or every bar
  function snapPoints() {
    const step = gridStep();
    if (step === 1) return beats;
    if (step < 1) return beats.flatMap((b, i) => (i + 1 < beats.length ? [b, (b + beats[i + 1]) / 2] : [b]));
    return beats.filter((_, i) => i % step === 0);
  }
  function snap(t) {
    if (!locked()) return t;
    const pts = snapPoints();
    let lo = 0, hi = pts.length - 1;
    while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (pts[mid] < t) lo = mid; else hi = mid; }
    return Math.abs(pts[lo] - t) <= Math.abs(pts[hi] - t) ? pts[lo] : pts[hi];
  }
  const stepSeconds = () => (locked() ? beatPeriod() * gridStep() : NUDGE);
  // a song version plays the recording faster / slower: the picture and fades run in output time
  const chosenVersion = () => (data?.versions || []).find((x) => x.id === els.version.value) || null;
  const speed = () => (els.baked.checked ? 1 : chosenVersion()?.ratio || 1); // an already sped-up recording keeps its speed
  const fadePeriod = () => beatPeriod() / speed(); // one beat of the recording, as it will sound
  // a fade that is on lasts at least one beat (a smaller value would round to "off")
  const snapFade = (v) => {
    const p = fadePeriod();
    if (!locked() || !(p > 0) || !(v > 0)) return v;
    return Math.min(10, Math.max(1, Math.round(v / p))) * p;
  };
  let songAnalysis = null;
  function renderSongMeta() {
    const v = chosenVersion();
    if (!songAnalysis) return;
    els.songMeta.textContent = v
      ? `Version "${v.label}" · ${v.bpm} BPM · ${v.key || "key unknown"} (${v.semitones > 0 ? "+" : ""}${v.semitones} st) · original: ${Ct.analysisLine(songAnalysis)}`
      : Ct.analysisLine(songAnalysis);
  }
  function syncVersionUi() {
    renderSongMeta();
    const v = chosenVersion();
    document.querySelectorAll('input[name="editAudio"]').forEach((r) => { r.disabled = !!v || (r.value === "master" && !data?.master); });
    els.versionNote.hidden = !v;
    els.bakedRow.hidden = !v;
    if (v) els.versionNote.textContent = els.baked.checked
      ? `Sound: ${v.label} (${v.bpm} BPM, x${v.ratio.toFixed(3)}). The recording is already at this tempo, so the picture keeps its speed; the song version's sound replaces its own and the lyrics are sped up to match. It is placed by finding the recording in the version.`
      : `Sound: ${v.label} (${v.bpm} BPM, ${v.semitones > 0 ? "+" : ""}${v.semitones} semitones, x${v.ratio.toFixed(3)}). ` +
      "The picture is sped up or slowed down to match; the recording's own sound is not used. It is placed by finding the recording in the original master.";
  }
  function updateFadeUi() {
    const p = fadePeriod();
    const step = locked() && p > 0 ? round2(p) : 0.1; // the arrows move one beat at a time when locked
    els.fadeIn.step = els.fadeOut.step = String(step);
    const text = (v) => (v > 0 ? `${Number(v).toFixed(2)} s${p > 0 ? ` (${(v / p).toFixed(1)} beats)` : ""}` : "off");
    els.fadeNote.textContent = `Fade in ${text(Number(els.fadeIn.value) || 0)} · out ${text(Number(els.fadeOut.value) || 0)}. ` +
      "Picture and sound; whole beats while the beat is locked. A logo card blends into the clip instead (Songs tab). Hear it with Preview.";
  }
  const round2 = (v) => Math.round(v * 100) / 100;
  function snapFades() {
    for (const el of [els.fadeIn, els.fadeOut]) el.value = round2(snapFade(Number(el.value) || 0));
  }
  function drawBeats() { RangeStrip.beats(els.beatCanvas, beats, duration()); } // shared with the other timelines
  function showBeatInfo(state) {
    const p = beatPeriod();
    els.beatInfo.textContent = state || (p ? `${(60 / p).toFixed(1)} BPM${beatsFromHint ? " (the tempo you set)" : ""} · ${beats.length} beats` : "no clear beat");
    els.beatLock.disabled = !p && !state;
  }
  async function loadBeats() {
    const seq = ++beatSeq;
    const target = cur;
    beats = [];
    drawBeats();
    if (!target) { showBeatInfo(""); return; }
    showBeatInfo("finding the beat...");
    try {
      const g = await Ct.api(`/api/edit-beats?song=${encodeURIComponent(song())}&path=${encodeURIComponent(target.path)}`);
      if (seq !== beatSeq || cur !== target) return;
      beats = g.beats || [];
      beatsFromHint = !!g.from_hint;
    } catch (e) {
      if (seq !== beatSeq) return;
      beats = [];
      showBeatInfo(String(e.message || e).slice(0, 60));
      return;
    }
    showBeatInfo();
    drawBeats();
    // a recording not edited yet fades in and out over one beat; a locked one keeps its cuts on the beat
    const sv = cur.settings || {};
    if (sv.fade_in === undefined && sv.fade_out === undefined && beatPeriod()) {
      els.fadeIn.value = els.fadeOut.value = round2(fadePeriod());
    }
    if (locked()) { snapRange(); snapFades(); }
    changed();
  }
  function snapRange() {
    const step = stepSeconds();
    const s0 = snap(tval(els.start));
    let e0 = snap(tval(els.end));
    if (e0 <= s0) e0 = snap(s0 + step);
    els.start.value = fmt(s0);
    els.end.value = fmt(Math.min(e0, duration() || e0));
  }
  async function loadBrand() {
    els.brandNote.textContent = "";
    els.btnTagPlay.hidden = true;
    const name = song();
    if (!name || !window.CtBrand) return;
    try {
      const b = await window.CtBrand.info(name);
      if (song() !== name) return;
      els.tagOn.disabled = !b.tag;
      els.logoOut.disabled = !b.logo && !b.tag;
      const where = { start: "the logo at the start", end: "the logo at the end", both: "both logos" }[b.settings.placement];
      const parts = [b.logo ? null : "No logo picture was found."];
      if (b.tag) {
        const s = b.song || {};
        const move = !b.settings.repitch ? "not repitched" : !s.key ? "no master, so not repitched"
          : s.shift ? `${s.key}: +${s.shift} semitones to ${s.target}` : `${s.key}: unchanged`;
        const tempo = b.settings.match_tempo && s.bpm && Math.abs((s.speed || 1) - 1) > 0.005
          ? `, tempo ×${s.speed.toFixed(2)} (${b.settings.tag_bpm} → ${s.bpm} BPM)` : "";
        parts.push(`Tag ${b.tag.name} on ${where} (${move}${tempo}). Exports add the logo at the start and end.`);
        els.btnTagPlay.hidden = false;
      } else {
        parts.push("No producer tag yet: add one in the Songs tab (it works for every song).");
      }
      els.brandNote.textContent = parts.filter(Boolean).join(" ");
    } catch (_) { /* ignore */ }
  }
  async function loadSongMeta() {
    els.songMeta.textContent = "";
    songAnalysis = null;
    const name = song();
    if (!name || !data?.master) return;
    els.songMeta.textContent = "analysing the song...";
    try {
      const r = await fetch(`/api/library/songs/${encodeURIComponent(name)}/analysis`);
      if (!r.ok) throw new Error();
      const a = await r.json();
      if (song() !== name) return;
      songAnalysis = a;
      renderSongMeta();
    } catch (_) { els.songMeta.textContent = ""; }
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
      }).then((r) => r.json()).then((d) => {
        document.dispatchEvent(new CustomEvent("ct:edit-saved"));
        // the first save turns the recording into a video of the song: select it in the header
        if (d && d.video && cur && !cur.video) {
          cur.video = d.video;
          window.reloadSongs?.(song(), d.video);
        }
      }).catch(() => {});
    }, 500);
  }

  function updateLength() {
    const len = tval(els.end) - tval(els.start);
    const p = beatPeriod();
    els.length.textContent = len > 0
      ? `${len.toFixed(2)} s` + (p ? ` · ${(len / p).toFixed(len / p >= 10 ? 0 : 1)} beats (${(len / p / 4).toFixed(1)} bars)` : "")
        + (speed() !== 1 ? ` · plays ${(len / speed()).toFixed(2)} s at x${speed().toFixed(3)}` : "")
      : "";
    stripCtl?.draw();
    updateFadeUi();
  }
  const changed = () => { syncVersionUi(); updateFadeUi(); drawCrop(); updateLength(); syncLookControls(); shotSoon(); saveSoon(); };

  function setTime(which, value) {
    const d = duration() || Infinity;
    const v = clamp(snap(clamp(Number.isFinite(Number(value)) ? Number(value) : parseTime(value) || 0, 0, d)), 0, d);
    const gap = locked() ? stepSeconds() : 5;
    if (which === "start") {
      els.start.value = fmt(v);
      if (tval(els.end) <= v) els.end.value = fmt(snap(Math.min(d, v + gap)));
    } else {
      els.end.value = fmt(v);
      if (tval(els.start) >= v) els.start.value = fmt(snap(Math.max(0, v - gap)));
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
    els.version.replaceChildren(new Option("Original", ""),
      ...(data.versions || []).map((x) => new Option(`${x.label} · ${x.bpm} BPM · ${x.semitones > 0 ? "+" : ""}${x.semitones} st`, x.id)));
    loadSongMeta();
    loadBrand();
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
    applySettings(src.settings || {});
    els.lookSummary.textContent = describeLook();
    els.name.value = src.output_name || `${src.name.replace(/\.[^.]+$/, "")} - edit`;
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
    loadBeats();
    if (src.video) window.pickVideo?.(src.video); // the header's video follows the recording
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
  function setBusy(busy) { [els.btnExport, els.btnPreview, $("btnEditIntroPreview")].forEach((b) => { b.disabled = busy; }); }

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
      document.dispatchEvent(new CustomEvent("ct:exports")); // the export can now be a snippet source
      els.jobMessage.textContent = "";
      els.jobMessage.append(`${job.message} `);
      const a = document.createElement("a");
      a.href = job.output_url;
      a.target = "_blank";
      a.textContent = "Open";
      els.jobMessage.append(a);
    });
  }

  function previewNow(withIntro) {
    if (!cur) return;
    const at = clamp(els.video.currentTime || 0, tval(els.start), Math.max(tval(els.start), tval(els.end) - 0.5));
    runJob("/api/edit-preview", { song: song(), path: cur.path, settings: settings(), at, seconds: withIntro ? 3 : 5, intro: withIntro }, withIntro ? "Intro preview" : "Preview", (job) => {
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
      setRange: (s, e) => {
        const [s0, e0] = [tval(els.start), tval(els.end)];
        if (locked()) {
          const moved = Math.abs((e - s) - (e0 - s0)) < 1e-6; // same length: the whole selection moves
          const min = stepSeconds();
          if (moved) { const ns = snap(s); e = ns + (e0 - s0); s = ns; }
          else if (Math.abs(s - s0) > 1e-6) s = Math.min(snap(s), e0 - min);
          else e = Math.max(snap(e), s0 + min);
        }
        els.start.value = fmt(s); els.end.value = fmt(e); updateLength();
      },
    });
    // dragging the selection saves once, when the mouse is released
    els.stripSel.addEventListener("pointerup", changed);
    RangeStrip.player({ video: els.video, button: els.btnRange, range: () => [tval(els.start), tval(els.end)], loop: () => els.loop.checked });
    els.video.addEventListener("timeupdate", () => stripCtl.draw());
    els.video.addEventListener("loadedmetadata", () => { stripCtl.draw(); drawBeats(); shotSoon(); });
    window.addEventListener("resize", drawBeats);
    els.beatLock.addEventListener("change", () => { if (locked()) { snapRange(); snapFades(); } changed(); });
    els.beatGrid.addEventListener("change", () => { if (locked()) snapRange(); changed(); });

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
    [els.fx, els.captions, els.safeArea].forEach((c) => c.addEventListener("change", changed));
    $("btnEditIntroPreview").addEventListener("click", () => previewNow(true));
    [els.logoOut, els.tagOn].forEach((c) => c.addEventListener("change", changed));
    els.btnTagPlay.addEventListener("click", () => window.CtBrand?.playForSong(song()));
    document.addEventListener("ct:brand", () => { if (window.ctActiveTab === "edit") loadBrand(); });
    els.btnLook.addEventListener("click", () => document.querySelector('.tab-btn[data-tab="look"]').click());
    els.btnCenter.addEventListener("click", () => { st.cx = 0.5; st.cy = 0.5; changed(); });
    els.btnShot.addEventListener("click", shot);
    els.btnJump.addEventListener("click", () => { if (jumpTo !== null) els.video.currentTime = jumpTo; });
    [els.reels, els.safe].forEach((c) => c.addEventListener("change", drawOverlay));
    [els.fadeIn, els.fadeOut].forEach((c) => c.addEventListener("change", () => { snapFades(); changed(); }));
    els.start.addEventListener("change", () => setTime("start", tval(els.start)));
    els.end.addEventListener("change", () => setTime("end", tval(els.end)));
    document.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => {
      const now = els.video.currentTime || 0;
      switch (b.dataset.edit) {
        case "start-": setTime("start", tval(els.start) - stepSeconds() * 1.0001); break;
        case "start+": setTime("start", tval(els.start) + stepSeconds() * 1.0001); break;
        case "end-": setTime("end", tval(els.end) - stepSeconds() * 1.0001); break;
        case "end+": setTime("end", tval(els.end) + stepSeconds() * 1.0001); break;
        case "start-now": setTime("start", now); break;
        case "end-now": setTime("end", now); break;
      }
      els.video.currentTime = b.dataset.edit.startsWith("start") ? tval(els.start) : tval(els.end);
    }));
    document.querySelectorAll('input[name="editAudio"]').forEach((r) => r.addEventListener("change", saveSoon));
    els.version.addEventListener("change", () => { snapFades(); changed(); });
    els.baked.addEventListener("change", () => { syncVersionUi(); snapFades(); changed(); });
    els.video.addEventListener("seeked", shotSoon);
    els.btnMatch.addEventListener("click", match);
    els.btnPreview.addEventListener("click", () => previewNow(false));
    els.btnExport.addEventListener("click", exportNow);
    els.btnCancel.addEventListener("click", () => { if (jobId) fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }); });
    fetch("/api/safe-area").then((r) => r.json()).then((d) => {
      safeBox = { top: d.default.top, bottom: d.default.bottom, sides: d.default.sides };
      drawOverlay();
    }).catch(() => {});
  }

  // a tempo set by hand in the Songs tab changes the beat grid
  document.addEventListener("ct:analysis", () => {
    if (window.ctActiveTab === "edit") { loadBeats(); loadSongMeta(); } else beatsStale = true;
  });
  document.addEventListener("ct:tab", (e) => {
    if (e.detail !== "edit") { els.video.pause(); return; }
    if (beatsStale && started && cur) { beatsStale = false; loadBeats(); loadSongMeta(); }
    if (!started || loadedFor !== song()) { started = true; load(); }
    else if (typeof selectedVideo === "function" && selectedVideo()?.kind === "edit") document.dispatchEvent(new CustomEvent("ct:video"));
  });
  document.addEventListener("ct:song", () => { if (window.ctActiveTab === "edit" && loadedFor !== song()) load(); });
  // choosing an edit video in the header shows its recording here
  document.addEventListener("ct:video", () => {
    if (window.ctActiveTab !== "edit" || !data || typeof selectedVideo !== "function") return;
    const v = selectedVideo();
    if (!v || v.kind !== "edit" || !v.path || els.source.value === v.path) return;
    const src = data.sources.find((x) => x.path === v.path);
    if (src) { els.source.value = src.path; select(src); }
  });
  // snippets.js restores the last tab before this file's listener exists
  document.addEventListener("DOMContentLoaded", () => {
    let last = "";
    try { last = localStorage.getItem("ct.activeTab") || ""; } catch (_) { /* ignore */ }
    if (window.ctActiveTab === "edit" && !started) { started = true; load(); }
  });
  document.addEventListener("DOMContentLoaded", setup);
})();
