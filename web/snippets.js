// Snippets tab: cut a rendered "<song> - lyrics.mp4", close with a transition + the end card.
// Self-contained; it only shares the preview modal (#previewPanel / #previewVideo) with app.js.
(() => {
  const { $ } = Ct;
  const els = {
    layoutStudio: document.querySelector("main.studio-layout:not(.snippet-layout)"),
    layoutSnip: $("snipLayout") || $("snippetLayout"),
    songBar: $("studioSongBar"),
    video: $("snipVideo"),
    frame: $("snipFrame"),
    strip: $("snipStrip"),
    stripSel: $("snipStripSel"),
    stripHead: $("snipStripHead"),
    start: $("snipStart"),
    end: $("snipEnd"),
    loop: $("snipLoop"),
    length: $("snipLength"),
    song: $("snipSong"),
    songNote: $("snipSongNote"),
    transitions: $("snipTransitions"),
    transDur: $("snipTransDur"),
    transDurVal: $("snipTransDurVal"),
    text: $("snipText"),
    cardDur: $("snipCardDur"),
    cardDurVal: $("snipCardDurVal"),
    music: $("snipMusic"),
    fadeIn: $("snipFadeIn"),
    beat: $("snipBeat"),
    btnPlaySel: $("btnSnipPlaySel"),
    btnCard: $("btnSnipCard"),
    btnPreview: $("btnSnipPreview"),
    btnExport: $("btnSnipExport"),
    jobCard: $("snipJobCard"),
    jobTitle: $("snipJobTitle"),
    jobBar: $("snipJobBar"),
    jobMessage: $("snipJobMessage"),
    btnCancel: $("btnSnipCancel"),
    list: $("snipList"),
  };
  const NUDGE = 0.1;
  const beatMarks = RangeStrip.beatLayer($("snipBeats"), () => $("snipVideo").duration);
  $("snipVideo").addEventListener("loadedmetadata", () => beatMarks.draw());
  // the same intro panel as the Edit tab (intro.js)
  const intro = CtIntro.create($("snipIntro"), {
    styles: [["hook", "Hook intro (moving cover, teasers)"], ["logo", "Simple logo card"], ["none", "No intro"]],
    onChange: () => { hideFrame(); saveSettings(); },
  });
  // the studio's output format (Mobile / YouTube); FORMAT lives in app.js
  // sources are rendered videos (one row per video of every song); the key says which one is picked
  const keyOf = (s) => `${s.name}\u0001${s.video || ""}`;
  const labelOf = (s) => `${s.name} · ${s.tag} · ${s.format}`;
  const curFormat = () => currentSource()?.format || (typeof FORMAT !== "undefined" ? FORMAT.id : "mobile");
  // what every request says about the picked source
  const target = () => {
    const s = currentSource();
    return s ? { song_name: s.name, video: s.video || undefined, format: s.format } : { song_name: "" };
  };
  const mediaQuery = (s) => (s.video ? `video=${encodeURIComponent(s.video)}` : `format=${s.format}`);
  const TAB_KEY = "ct.activeTab";
  const settingsKey = (key) => `ct.snippet.${key}`;

  let sources = [];
  let defaults = null;
  let transitions = new Set();
  let stripRef = null;
  let jobTimer = null;
  let jobId = null;
  let frameUrl = null;
  let loaded = false;

  // ---------------- tabs ----------------
  function showTab(name) {
    if (name === "editor") name = CtEditTypes.view(); // the Edit tab shows the type used last
    const editing = CtEditTypes.shown(name);
    const snip = name === "snippets";
    const stitch = name === "stitch";
    els.layoutStudio.hidden = name !== "studio";
    els.layoutSnip.hidden = !snip;
    const stitchLayout = $("stitchLayout");
    if (stitchLayout) stitchLayout.hidden = !stitch;
    // tabs added later (edit.js, ...) declare their layout with data-tab-layout="<tab>"
    document.querySelectorAll("[data-tab-layout]").forEach((n) => { n.hidden = n.dataset.tabLayout !== name; });
    document.querySelectorAll(".studio-only").forEach((n) => { n.hidden = name !== "studio"; });
    window.ctActiveTab = name;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === (editing ? "editor" : name)));
    try { localStorage.setItem(TAB_KEY, name); } catch (_) { /* ignore */ }
    if (name !== "studio") {
      const main = document.getElementById("mainVideo");
      if (main && !main.paused) main.pause();
    }
    if (snip) {
      if (!loaded) init();
    } else {
      els.video.pause();
    }
    // other tabs (stitch.js) hook in here
    document.dispatchEvent(new CustomEvent("ct:tab", { detail: name }));
  }

  // ---------------- state <-> controls ----------------
  const duration = () => (Number.isFinite(els.video.duration) ? els.video.duration : currentSource()?.duration || 0);
  const currentSource = () => sources.find((s) => keyOf(s) === els.song.value);
  const num = (el) => Number(el.value);
  const { fmt, parseTime } = RangeStrip;
  const tval = (el) => {
    const v = parseTime(el.value);
    return Number.isFinite(v) ? v : 0;
  };

  function config() {
    return {
      start: tval(els.start),
      end: tval(els.end),
      transitions: [...transitions],
      transition_duration: num(els.transDur),
      card_duration: num(els.cardDur),
      release_text: els.text.value,
      music_under_card: els.music.checked,
      fade_in: els.fadeIn.checked,
      beat_sync: els.beat.checked,
      intro: intro.style,
      intro_text: intro.text,
    };
  }

  function applyConfig(cfg) {
    const c = { ...defaults, ...cfg };
    els.start.value = fmt(Number(c.start));
    els.end.value = fmt(Number(c.end));
    transitions = new Set(c.transitions || []);
    els.transDur.value = c.transition_duration;
    els.cardDur.value = c.card_duration;
    els.text.value = c.release_text;
    els.music.checked = !!c.music_under_card;
    els.fadeIn.checked = !!c.fade_in;
    els.beat.checked = c.beat_sync !== false;
    intro.style = c.intro;
    intro.text = c.intro_text;
    renderChips();
    refresh();
  }

  function saveSettings() {
    if (!els.song.value) return;
    try { localStorage.setItem(settingsKey(els.song.value), JSON.stringify(config())); } catch (_) { /* ignore */ }
  }

  function setTime(which, value) {
    const d = duration() || Infinity;
    let v = Math.max(0, Math.min(d, Number.isFinite(Number(value)) ? Number(value) : parseTime(value) || 0));
    if (which === "start") {
      els.start.value = fmt(v);
      if (tval(els.end) <= v) els.end.value = fmt(Math.min(d, v + 5));
    } else {
      els.end.value = fmt(v);
      if (tval(els.start) >= v) els.start.value = fmt(Math.max(0, v - 5));
    }
    hideFrame();
    refresh();
  }

  function refresh() {
    const s = tval(els.start);
    const e = tval(els.end);
    els.transDurVal.textContent = `${num(els.transDur).toFixed(2)} s`;
    els.cardDurVal.textContent = `${num(els.cardDur).toFixed(1)} s`;
    els.length.textContent = `${Math.max(0, e - s).toFixed(2)} s + ${num(els.cardDur).toFixed(1)} s card`;
    stripRef?.draw();
    saveSettings();
  }

  async function renderChips() {
    const list = await Ct.transitions().catch(() => []);
    Ct.chips(els.transitions, list, transitions, () => { hideFrame(); saveSettings(); });
  }

  // ---------------- loading ----------------
  async function init() {
    loaded = true;
    try {
      const res = await fetch("/api/snippet-sources?all=true");
      const data = await res.json();
      sources = data.songs || [];
      defaults = data.defaults;
      els.song.innerHTML = "";
      if (!sources.length) {
        els.song.innerHTML = '<option value="">No rendered videos yet</option>';
        els.songNote.textContent = "Render a lyric video in the Studio (or export an edit) first: snippets are cut from a video's export.";
      }
      sources.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = keyOf(s);
        opt.textContent = labelOf(s);
        els.song.appendChild(opt);
      });
      if (!data.logo) els.songNote.textContent += " Logo file not found: the end card will only show the text.";
      if (sources.length) selectSong(matchHeader() || sources[0]);
      else applyConfig({});
    } catch (err) {
      els.song.innerHTML = `<option value="">Failed to load: ${err.message}</option>`;
    }
    loadList();
  }

  // the header's song + video decide which row is picked
  function matchHeader() {
    const song = typeof currentSong !== "undefined" ? currentSong : null;
    const vid = typeof currentVideo !== "undefined" ? currentVideo : null;
    return sources.find((x) => x.name === song && x.video === vid) || sources.find((x) => x.name === song) || null;
  }

  function selectSong(src) {
    els.song.value = keyOf(src);
    hideFrame();
    els.video.src = `/api/video/snippet-source/${encodeURIComponent(src.name)}?${mediaQuery(src)}`;
    beatMarks.load(`/api/video/beats?song=${encodeURIComponent(src.name)}&${mediaQuery(src)}&export=true`);
    els.video.load();
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(settingsKey(keyOf(src))) || "{}"); } catch (_) { saved = {}; }
    applyConfig(src?.release_text ? { release_text: src.release_text, ...saved } : saved);
  }

  async function loadList() {
    try {
      const res = await fetch("/api/snippets?all=true");
      const items = (await res.json()).snippets || [];
      els.list.innerHTML = items.length ? "" : '<div class="placeholder-msg">None yet.</div>';
      items.forEach((it) => {
        const row = document.createElement("div");
        row.className = "snip-item";
        row.innerHTML = '<span></span><span><a href="#" data-play>play</a><a download>download</a></span>';
        row.querySelector("span").textContent = `${it.name} (${it.size_mb} MB)`;
        row.querySelector("span").title = it.name;
        row.querySelector("[download]").href = it.url;
        row.querySelector("[data-play]").addEventListener("click", (e) => {
          e.preventDefault();
          openModal(it.url);
        });
        els.list.appendChild(row);
      });
    } catch (_) { /* ignore */ }
  }

  function openModal(url) {
    const panel = document.getElementById("previewPanel");
    const pv = document.getElementById("previewVideo");
    els.video.pause();
    pv.src = url;
    panel.hidden = false;
    pv.play().catch(() => {});
  }

  // ---------------- preview frame ----------------
  function hideFrame() {
    els.frame.hidden = true;
  }

  async function previewCard() {
    if (!els.song.value) return;
    const cfg = config();
    els.btnCard.disabled = true;
    try {
      const res = await fetch("/api/snippet-frame", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...target(), config: cfg,
          time_sec: cfg.end - cfg.start + cfg.card_duration * 0.6,
        }),
      });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
      if (frameUrl) URL.revokeObjectURL(frameUrl);
      frameUrl = URL.createObjectURL(await res.blob());
      els.video.pause();
      els.frame.src = frameUrl;
      els.frame.hidden = false;
    } catch (err) {
      alert(`End card preview failed: ${err.message}`);
    } finally {
      els.btnCard.disabled = false;
    }
  }

  // ---------------- jobs ----------------
  function setBusy(busy) {
    [els.btnPreview, els.btnExport, $("btnSnipIntro")].forEach((b) => (b.disabled = busy));
  }

  async function startJob(url, title, onDone, extra = {}) {
    if (!els.song.value) return alert("Pick a video first.");
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...target(), config: config(), ...extra }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      jobId = data.job_id;
    } catch (err) {
      alert(err.message);
      return;
    }
    els.jobCard.style.display = "block";
    els.jobTitle.textContent = title;
    els.jobBar.style.width = "3%";
    els.jobMessage.textContent = "Queued...";
    els.jobMessage.style.color = "";
    setBusy(true);
    clearInterval(jobTimer);
    const mine = jobId;
    let failures = 0;
    jobTimer = setInterval(async () => {
      try {
        const r = await fetch(`/api/jobs/${mine}`);
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        failures = 0;
        const job = await r.json();
        els.jobBar.style.width = `${Math.max(3, Math.min(100, job.progress))}%`;
        els.jobMessage.textContent = job.message;
        if (job.status === "completed" || job.status === "failed" || job.status === "cancelled") {
          clearInterval(jobTimer);
          setBusy(false);
          if (job.status === "completed") onDone(job);
          else {
            els.jobMessage.textContent = job.error || "Stopped.";
            els.jobMessage.style.color = "var(--accent-danger)";
          }
        }
      } catch (err) {
        if (++failures >= 5) {
          clearInterval(jobTimer);
          setBusy(false);
          els.jobMessage.textContent = `Lost contact with the job (${err.message}).`;
          els.jobMessage.style.color = "var(--accent-danger)";
        }
      }
    }, 600);
  }

  // ---------------- wiring ----------------
  function setup() {
    document.querySelectorAll(".tab-btn").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
    window.ctShowTab = showTab;

    els.song.addEventListener("change", () => { const s = currentSource(); if (s) selectSong(s); });
    els.video.addEventListener("loadedmetadata", refresh);
    els.video.addEventListener("timeupdate", refresh);
    els.video.addEventListener("play", hideFrame);
    els.video.addEventListener("seeking", hideFrame);
    els.frame.addEventListener("click", hideFrame);

    const strip = RangeStrip.create({
      strip: els.strip, sel: els.stripSel, head: els.stripHead, video: els.video,
      duration, range: () => [tval(els.start), tval(els.end)],
      onDragStart: hideFrame,
      setRange: (s, e) => { els.start.value = fmt(s); els.end.value = fmt(e); refresh(); },
    });
    stripRef = strip;

    els.start.addEventListener("change", () => setTime("start", tval(els.start)));
    els.end.addEventListener("change", () => setTime("end", tval(els.end)));
    document.querySelectorAll("[data-snip]").forEach((b) =>
      b.addEventListener("click", () => {
        const now = els.video.currentTime || 0;
        switch (b.dataset.snip) {
          case "start-": setTime("start", tval(els.start) - NUDGE); break;
          case "start+": setTime("start", tval(els.start) + NUDGE); break;
          case "end-": setTime("end", tval(els.end) - NUDGE); break;
          case "end+": setTime("end", tval(els.end) + NUDGE); break;
          case "start-now": setTime("start", now); break;
          case "end-now": setTime("end", now); break;
        }
        // show the frame at the edited edge
        if (b.dataset.snip.startsWith("start")) els.video.currentTime = tval(els.start);
        else els.video.currentTime = tval(els.end);
      })
    );

    RangeStrip.player({
      video: els.video, button: els.btnPlaySel,
      range: () => [tval(els.start), tval(els.end)], loop: () => els.loop.checked,
    });

    [els.transDur, els.cardDur].forEach((el) => el.addEventListener("input", () => { hideFrame(); refresh(); }));
    [els.text, els.music, els.fadeIn, els.beat].forEach((el) => el.addEventListener("change", () => { hideFrame(); refresh(); }));

    els.btnCard.addEventListener("click", previewCard);
    $("btnSnipIntro").addEventListener("click", () =>
      startJob("/api/snippet-preview", "Intro preview", (job) => openModal(job.output_url), { part: "intro" }));
    els.btnPreview.addEventListener("click", () =>
      startJob("/api/snippet-preview", "Transition preview", (job) => {
        els.jobMessage.textContent = "Done.";
        openModal(job.output_url);
      })
    );
    els.btnExport.addEventListener("click", () =>
      startJob("/api/snippet", "Export snippet", (job) => {
        els.jobMessage.innerHTML = `Done. <a href="${job.output_url}" download>Download</a>`;
        loadList();
      })
    );
    els.btnCancel.addEventListener("click", () => {
      if (jobId) fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" });
    });

    let initial = "studio";
    try { initial = localStorage.getItem(TAB_KEY) || "studio"; } catch (_) { /* ignore */ }
    showTab(initial);
  }

  // the header's song / video pickers drive this tab too
  document.addEventListener("ct:video", () => {
    if (!loaded) return;
    const hit = matchHeader();
    if (hit && keyOf(hit) !== els.song.value) selectSong(hit);
  });
  // a new export (render, edit) appears in the list when the tab is opened again
  ["ct:library", "ct:exports"].forEach((ev) => document.addEventListener(ev, () => { loaded = false; }));
  document.addEventListener("DOMContentLoaded", setup);
})();
