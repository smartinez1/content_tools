// Snippets tab: cut a rendered "<song> - lyrics.mp4", close with a transition + the end card.
// Self-contained; it only shares the preview modal (#previewPanel / #previewVideo) with app.js.
(() => {
  const $ = (id) => document.getElementById(id);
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
  // the studio's output format (Mobile / YouTube); FORMAT lives in app.js
  const curFormat = () => (typeof FORMAT !== "undefined" ? FORMAT.id : "mobile");
  const TAB_KEY = "ct.activeTab";
  const settingsKey = (song) => `ct.snippet.${song}`;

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
    const snip = name === "snippets";
    const stitch = name === "stitch";
    els.layoutStudio.hidden = name !== "studio";
    els.layoutSnip.hidden = !snip;
    const stitchLayout = $("stitchLayout");
    if (stitchLayout) stitchLayout.hidden = !stitch;
    // tabs added later (edit.js, ...) declare their layout with data-tab-layout="<tab>"
    document.querySelectorAll("[data-tab-layout]").forEach((n) => { n.hidden = n.dataset.tabLayout !== name; });
    document.querySelectorAll(".studio-only").forEach((n) => { n.hidden = name !== "studio"; });
    // the Mobile / YouTube switch only matters where a tab works on one format's video
    const fmtSwitch = document.getElementById("formatSwitch");
    if (fmtSwitch) fmtSwitch.hidden = !["studio", "snippets"].includes(name);
    window.ctActiveTab = name;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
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
  const currentSource = () => sources.find((s) => s.name === els.song.value);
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

  function renderChips() {
    els.transitions.innerHTML = "";
    (window.__snipTransitionList || []).forEach((t) => {
      const chip = document.createElement("button");
      chip.className = "chip" + (transitions.has(t.id) ? " on" : "");
      chip.textContent = t.label;
      chip.dataset.id = t.id;
      chip.addEventListener("click", () => {
        if (transitions.has(t.id)) transitions.delete(t.id);
        else transitions.add(t.id);
        chip.classList.toggle("on", transitions.has(t.id));
        hideFrame();
        saveSettings();
      });
      els.transitions.appendChild(chip);
    });
  }

  // ---------------- loading ----------------
  async function init() {
    loaded = true;
    try {
      const res = await fetch(`/api/snippet-sources?format=${curFormat()}`);
      const data = await res.json();
      sources = data.songs || [];
      defaults = data.defaults;
      window.__snipTransitionList = data.transitions || [];
      els.song.innerHTML = "";
      if (!sources.length) {
        els.song.innerHTML = '<option value="">No rendered videos yet</option>';
        els.songNote.textContent = 'Render a song in the Studio tab first: snippets are cut from "<song> - lyrics.mp4".';
      }
      sources.forEach((s) => {
        const opt = document.createElement("option");
        opt.value = s.name;
        opt.textContent = s.name;
        els.song.appendChild(opt);
      });
      if (!data.logo) els.songNote.textContent += " Logo file not found: the end card will only show the text.";
      const wanted = typeof currentSong !== "undefined" ? currentSong : null;
      if (sources.length) selectSong((sources.find((x) => x.name === wanted) || sources[0]).name);
      else applyConfig({});
    } catch (err) {
      els.song.innerHTML = `<option value="">Failed to load: ${err.message}</option>`;
    }
    loadList();
  }

  function selectSong(name) {
    els.song.value = name;
    hideFrame();
    els.video.src = `/api/video/snippet-source/${encodeURIComponent(name)}?format=${curFormat()}`;
    els.video.load();
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(settingsKey(name)) || "{}"); } catch (_) { saved = {}; }
    const src = sources.find((x) => x.name === name);
    applyConfig(src?.release_text ? { release_text: src.release_text, ...saved } : saved);
  }

  async function loadList() {
    try {
      const res = await fetch(`/api/snippets?format=${curFormat()}`);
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
          song_name: els.song.value, config: cfg, format: curFormat(),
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
    [els.btnPreview, els.btnExport].forEach((b) => (b.disabled = busy));
  }

  async function startJob(url, title, onDone) {
    if (!els.song.value) return alert("Pick a video first.");
    try {
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ song_name: els.song.value, config: config(), format: curFormat() }),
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

    els.song.addEventListener("change", () => selectSong(els.song.value));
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

  // switching the studio's format re-reads the sources / exports of that format's folder
  document.addEventListener("ct:format", () => { if (loaded) init(); });
  // the header's song picker drives this tab too
  document.addEventListener("ct:song", (e) => {
    if (loaded && e.detail && sources.some((x) => x.name === e.detail)) selectSong(e.detail);
  });
  document.addEventListener("DOMContentLoaded", setup);
})();
