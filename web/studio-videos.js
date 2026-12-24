// Studio: output formats, the header's song / video pickers and the stage that moves between tabs.
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// ---------------------------------------------------------------------------
// Output formats (Mobile 9:16 / YouTube 16:9)
async function initFormats() {
  try {
    const r = await fetch("/api/formats");
    if (r.ok) {
      const d = await r.json();
      if (d.formats && d.formats.length) formats = d.formats;
    }
  } catch (_) { /* built-in definitions are used */ }
  let saved = "mobile";
  try { saved = localStorage.getItem("ct.format") || "mobile"; } catch (_) { /* ignore */ }
  setFormat(formats.some((f) => f.id === saved) ? saved : formats[0].id);
}

function renderFormatSwitch() {
  const box = document.getElementById("formatSwitch");
  if (!box) return;
  box.replaceChildren(
    ...formats.map((f) => {
      const b = document.createElement("button");
      b.className = "fmt-btn";
      b.dataset.format = f.id;
      b.textContent = f.label;
      b.addEventListener("click", () => f.id !== FORMAT.id && setFormat(f.id));
      return b;
    })
  );
}

// Each format keeps its own caption look (a mobile 48 px / 760 px-margin style makes no sense on the
// 1920x1080 canvas). The first time a format is used it starts from the current look plus the
// format's caption defaults.
const STYLE_STORE_KEY = "ct.styleByFormat";
function readStyleStore() {
  try { return JSON.parse(localStorage.getItem(STYLE_STORE_KEY) || "{}") || {}; } catch (_) { return {}; }
}
function swapCaptionStyle(prevId, next) {
  const store = readStyleStore();
  if (prevId) {
    const { time_offset: _o, ...look } = styleState;
    store[prevId] = look;
    try { localStorage.setItem(STYLE_STORE_KEY, JSON.stringify(store)); } catch (_) { /* ignore */ }
  }
  if (store[next.id]) applyStyle(store[next.id]);
  else if (next.caption_defaults && Object.keys(next.caption_defaults).length) {
    applyStyle(next.caption_defaults);
  }
}

// The format is a property of the selected video: this only switches the canvas (reference size,
// overlays, limits). The look comes from the video (applyVideoLook), never from the browser.
function setFormat(id) {
  FORMAT = formats.find((f) => f.id === id) || formats[0];
  RW = FORMAT.ref_w;
  RH = FORMAT.ref_h;
  safeDefaults = { ...FORMAT.safe_area };
  safeTop.max = FORMAT.safe_limits.top;
  safeBottom.max = FORMAT.safe_limits.bottom;
  safeSides.max = FORMAT.safe_limits.sides;
  const mobile = FORMAT.id === "mobile";
  document.getElementById("overlayLabelText").textContent = mobile ? "Instagram Reels overlay" : "YouTube player overlay";
  document.getElementById("ytEndLabel").hidden = mobile;
  document.getElementById("videoBadge").textContent = `${FORMAT.label}`;
  document.dispatchEvent(new CustomEvent("ct:format", { detail: FORMAT.id }));
  syncSafeControls();
  renderReelsOverlay();
}

function setupSafeArea() {
  const onChange = () => {
    syncSafeControls();
    saveSafeState();
    renderReelsOverlay();
    if (!safeState.enabled && !fxAutoRefresh.checked) hideStageFx();
    else scheduleFxFrame();
  };
  safeAreaToggle.addEventListener("change", () => {
    safeState.enabled = safeAreaToggle.checked;
    onChange();
  });
  [[safeTop, "top"], [safeBottom, "bottom"], [safeSides, "sides"]].forEach(([el, key]) => {
    el.addEventListener("input", () => {
      safeState[key] = parseInt(el.value, 10);
      onChange();
    });
  });
  document.getElementById("btnSafeReset").addEventListener("click", () => {
    Object.assign(safeState, safeDefaults);
    onChange();
  });
  reelsToggle.addEventListener("change", renderReelsOverlay);
  document.getElementById("ytEndToggle").addEventListener("change", renderReelsOverlay);
  document.getElementById("btnDetectOffset").addEventListener("click", () => detectOffset());
  safeGuidesToggle.addEventListener("change", renderReelsOverlay);
  syncSafeControls();
  renderReelsOverlay();
}

function setupPanels() {
  btnClosePreview.addEventListener("click", closePreviewModal);
  // click on the dimmed backdrop (not the dialog) closes the preview
  previewPanel.addEventListener("click", (e) => {
    if (e.target === previewPanel) closePreviewModal();
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!previewPanel.hidden) closePreviewModal();
  });
}

async function loadFonts() {
  try {
    const res = await fetch("/api/fonts");
    const data = await res.json();
    fontsList.innerHTML = "";
    (data.fonts || []).forEach((f) => {
      const opt = document.createElement("option");
      opt.value = f;
      fontsList.appendChild(opt);
    });
  } catch (err) {
    console.warn("Failed to load fonts:", err);
  }
}

async function loadPresets(selectName) {
  try {
    const res = await fetch("/api/presets");
    presets = await res.json();
    const previous = selectName ?? presetSelect.value;
    presetSelect.innerHTML = "";
    const groups = [
      ["Built-in", Object.keys(presets).filter((n) => presets[n].builtin)],
      ["My presets", Object.keys(presets).filter((n) => !presets[n].builtin)],
    ];
    groups.forEach(([label, names]) => {
      if (!names.length) return;
      const group = document.createElement("optgroup");
      group.label = label;
      names.forEach((name) => {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        group.appendChild(opt);
      });
      presetSelect.appendChild(group);
    });
    if (previous && presets[previous]) presetSelect.value = previous;
    updatePresetButtons();
  } catch (err) {
    console.warn("Failed to load presets:", err);
  }
}

// Rename/Delete only make sense for presets the user saved, not the built-in ones.
function updatePresetButtons() {
  const p = presets[presetSelect.value];
  const editable = !!p && !p.builtin;
  btnRenamePreset.disabled = !editable;
  btnDeletePreset.disabled = !editable;
}

async function presetRequest(url, method, body) {
  const res = await fetch(url, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    alert(err.detail || `Request failed (${res.status})`);
    return false;
  }
  return true;
}

// The picker lists the library's songs; each song's videos fill the second picker. The saved choice
// per song is remembered in this browser (ct.video.<song>).
const songVersions = () => (libSongs.find((s) => s.name === currentSong)?.versions || []).filter((x) => x.exists);
const versionOf = (v) => (v && v.version ? songVersions().find((x) => x.id === v.version) : null);
const videoLabel = (v) => `${v.tag} · ${v.format}${v.kind === "edit" ? " · edit" : ""}${versionOf(v) ? ` · ${versionOf(v).label} ${versionOf(v).bpm}` : ""}`;

// Studio: the song version a lyric video's renders play (edit videos pick theirs in the Edit tab)
function renderStudioVersion() {
  const row = document.getElementById("studioVersionRow");
  const sel = document.getElementById("studioVersion");
  const v = selectedVideo();
  const list = songVersions();
  row.hidden = !v || v.kind === "edit" || !list.length;
  if (row.hidden) return;
  sel.replaceChildren(new Option("Original", ""), ...list.map((x) => new Option(`${x.label} · ${x.bpm} BPM · ${x.semitones > 0 ? "+" : ""}${x.semitones} st`, x.id)));
  sel.value = v.version || "";
  const ver = versionOf(v);
  document.getElementById("studioBakedRow").hidden = !ver;
  document.getElementById("studioBaked").checked = !!(ver && v.version_baked);
  document.getElementById("studioVersionNote").textContent = ver && ver.ratio && v.version_baked
    ? `The picture is already at ${ver.bpm} BPM, so it keeps its own speed and sound. Only the lyrics (timed on the original-speed vocals) are sped up by x${ver.ratio.toFixed(3)}. Align the lyrics from the vocals or master, not from this video. The live stage still shows the unwarped lyric timing; check a preview.`
    : ver && ver.ratio
    ? `Renders and previews play at ${ver.bpm} BPM (x${ver.ratio.toFixed(3)}) with this version's sound; the frame slider, line editor and effect frames still show the original timing.`
    : "Renders play the original master.";
}
document.getElementById("studioBaked").addEventListener("change", (e) => patchStudioVersion({ version_baked: e.target.checked }));
document.getElementById("studioVersion").addEventListener("change", (e) => patchStudioVersion({ version: e.target.value || null }));
async function patchStudioVersion(body) {
  const v = selectedVideo();
  if (!v) return;
  try {
    const r = await fetch(`/api/library/songs/${encodeURIComponent(currentSong)}/videos/${encodeURIComponent(v.id)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
  } catch (err) { alert(err.message); }
  await window.reloadSongs(currentSong, v.id);
}

async function fetchLibrary() {
  const res = await fetch("/api/library");
  return (await res.json()).songs || [];
}

async function loadSongs() {
  try {
    libSongs = await fetchLibrary();
    songSelect.innerHTML = '<option value="">-- Choose Song --</option>';
    libSongs.forEach((s) => {
      const opt = document.createElement("option");
      opt.value = s.name;
      opt.textContent = s.name + (s.videos.length ? "" : " (no videos yet)");
      songSelect.appendChild(opt);
    });

    // keep the current song when the library still has it, otherwise the saved one or the first
    let saved = "";
    try { saved = localStorage.getItem("ct.song") || ""; } catch (_) { /* ignore */ }
    const pick = libSongs.find((s) => s.name === currentSong)
      || libSongs.find((s) => s.name === saved)
      || libSongs.find((s) => s.videos.some((v) => v.source))
      || libSongs[0];
    if (pick) {
      songSelect.value = pick.name;
      selectSong(pick.name);
    } else {
      currentSong = null;
      currentVideo = null;
      videoList = [];
      fillVideoSelect();
      mainVideo.removeAttribute("src");
      mainVideo.load();
      hideStageFx();
      document.dispatchEvent(new CustomEvent("ct:song", { detail: null }));
    }
    knownSignature = librarySignatureOf(libSongs);
    document.dispatchEvent(new CustomEvent("ct:songs", { detail: libSongs }));
  } catch (err) {
    console.error("Failed to load songs:", err);
  }
}

const librarySignatureOf = (songs) =>
  songs.map((s) => `${s.name}:${s.videos.map((v) => `${v.id}${v.source ? "+" : "-"}${v.rendered ? "r" : ""}`).join(",")}`).join("|");

function fillVideoSelect() {
  videoSelect.innerHTML = "";
  if (!videoList.length) videoSelect.append(new Option("(no videos)", ""));
  videoList.forEach((v) => videoSelect.append(new Option(videoLabel(v) + (v.source ? "" : " (no source)"), v.id)));
  videoSelect.value = currentVideo || "";
  videoBadge.hidden = !videoList.length;
}

// Songs tab: re-read the library, optionally selecting a (new) song / video
window.reloadSongs = async (name, video) => {
  if (name) currentSong = name;
  if (video) {
    try { localStorage.setItem(`ct.video.${name || currentSong}`, video); } catch (_) { /* ignore */ }
    currentVideo = null; // forces selectSong to take the requested one
  }
  await loadSongs();
};
window.pickVideo = (id) => {
  if (!videoList.some((v) => v.id === id) || id === currentVideo) return;
  videoSelect.value = id;
  selectVideo(id);
};

// Studio media is only fetched while the Studio tab is showing; switching song elsewhere is cheap.
let studioStale = null;

async function selectSong(songName) {
  if (!songName) return;
  // Persist pending line edits for the song we're leaving.
  if (currentSong && songName !== currentSong && !(await flushTimings())) {
    if (!confirm("Your last lyric edits could not be saved. Switch song and discard them?")) {
      songSelect.value = currentSong;
      return;
    }
    dirtySong = null;
  }
  const changedSong = songName !== currentSong;
  currentSong = songName;
  try { localStorage.setItem("ct.song", songName); } catch (_) { /* ignore */ }
  const entry = libSongs.find((s) => s.name === songName);
  videoList = entry ? entry.videos : [];
  let want = changedSong ? "" : currentVideo || "";
  if (!want) { try { want = localStorage.getItem(`ct.video.${songName}`) || ""; } catch (_) { /* ignore */ } }
  const pick = videoList.find((v) => v.id === want)
    || videoList.find((v) => v.kind === "lyric" && v.format === "mobile")
    || videoList.find((v) => v.kind === "lyric") || videoList[0] || null;
  currentVideo = null;
  await selectVideo(pick ? pick.id : null, { announce: true });
}

// A video decides the format, the look and what the Studio loads; every tab follows it (ct:video).
async function selectVideo(id, { announce = false } = {}) {
  await flushLookSave();
  hideStageFx(); // the old video's frame has another shape: never show it stretched over the new one
  currentVideo = id || null;
  fillVideoSelect();
  renderStudioVersion();
  const v = selectedVideo();
  if (currentSong && id) { try { localStorage.setItem(`ct.video.${currentSong}`, id); } catch (_) { /* ignore */ } }
  if (v) setFormat(v.format);
  document.getElementById("offsetDetectRow").hidden = !v || v.reference || v.kind === "edit";
  document.getElementById("offsetDetectStatus").hidden = true;
  placeStage(window.ctActiveTab === "look" ? "look" : "studio");
  await loadVideoLook();
  document.dispatchEvent(new CustomEvent("ct:song", { detail: currentSong }));
  document.dispatchEvent(new CustomEvent("ct:video", { detail: { song: currentSong, video: currentVideo, announce } }));
  if (window.ctActiveTab && window.ctActiveTab !== "studio" && window.ctActiveTab !== "look") {
    studioStale = currentSong;
    return;
  }
  loadStudioSong(currentSong);
}

// Files can change while another tab is showing (a version assigned or uploaded in Songs, a join in
// Stitch, a file copied in by hand), so the Studio checks the library whenever it is opened instead
// of waiting for a format switch.
let libraryDirty = false;
// the Edit tab changed the crop of the selected edit video: the stage needs a fresh framed copy
document.addEventListener("ct:edit-saved", () => {
  if (selectedVideo()?.kind === "edit") studioStale = currentSong;
});
document.addEventListener("ct:library", () => { libraryDirty = true; });

async function librarySignature() {
  try {
    return librarySignatureOf(await fetchLibrary());
  } catch (_) {
    return null;
  }
}
let knownSignature = null;

document.addEventListener("ct:tab", async (e) => {
  if (e.detail !== "studio" && e.detail !== "look") return;
  placeStage(e.detail);
  const sig = await librarySignature();
  const changed = libraryDirty || (sig !== null && knownSignature !== null && sig !== knownSignature);
  libraryDirty = false;
  if (sig !== null) knownSignature = sig;
  if (changed) {
    studioStale = null;
    await loadSongs(); // refreshes the pickers and reloads the current video
    return;
  }
  if (studioStale && studioStale === currentSong) {
    const name = studioStale;
    studioStale = null;
    loadStudioSong(name);
  }
  if (e.detail === "look") lookTabShown();
});

// Make the framed copy of an edit video (a server job, cached by the crop settings) and wait for it.
async function prepareEditVideo(v) {
  const post = async () => {
    const res = await fetch("/api/video-prepare", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ song: currentSong, video: v.id }),
    });
    const d = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(d.detail || `HTTP ${res.status}`);
    return d;
  };
  const prep = await post();
  if (prep.ready) return prep;
  for (let i = 0; i < 600; i++) {
    await new Promise((r) => setTimeout(r, 700));
    if (v.id !== currentVideo) return prep;
    const job = await (await fetch(`/api/jobs/${prep.job_id}`)).json();
    songStatusBadge.textContent = job.message || "Framing the clip...";
    if (job.status === "completed") return prep;
    if (job.status === "failed" || job.status === "cancelled") throw new Error(job.message || "Could not frame the clip.");
  }
  throw new Error("Framing the clip took too long.");
}

async function loadStudioSong(songName) {
  restoreSongOffset(songName); // async; applies the saved offset when it arrives
  setSaveStatus("");
  songStatusBadge.textContent = "Loading...";
  songStatusBadge.className = "status-badge";

  const v = selectedVideo();
  if (!v || !v.source) {
    mainVideo.removeAttribute("src");
    mainVideo.load();
    hideStageFx();
    timings = [];
    lineCount.textContent = "0 lines";
    songStatusBadge.textContent = !v ? "No video" : "No source video";
    songStatusBadge.className = "status-badge warning";
    linesList.innerHTML = '<div class="placeholder-msg">This video has no source file yet. Add one in the Songs tab (New video, or set a footage file as its source).</div>';
    return;
  }
  let extra = "";
  if (v.kind === "edit") {
    // an edit video is a recording: the stage plays its framed copy (trim + crop, no effects/lyrics)
    // and the song's lyric lines are laid on it by the offset the master match gives
    songStatusBadge.textContent = "Framing the clip...";
    let prep;
    framingEdit = true;
    try {
      prep = await prepareEditVideo(v);
      framingEdit = false;
    } catch (e) {
      framingEdit = false;
      songStatusBadge.textContent = "Could not frame the clip";
      songStatusBadge.className = "status-badge warning";
      linesList.innerHTML = `<div class="placeholder-msg">${e.message}</div>`;
      return;
    }
    if (v.id !== currentVideo) return; // the user moved on while it was made
    extra = `&k=${encodeURIComponent(prep.key)}`;
    setTimeOffset(prep.offset ?? 0, { persist: false });
    scheduleFxFrame();
    songStatusBadge.title = prep.offset === null ? prep.offset_note : "";
  }
  mainVideo.src = `/api/video/source/${encodeURIComponent(songName)}?${fmtQuery()}${extra}`;
  mainVideo.load();

  try {
    const res = await fetch(`/api/timings/${encodeURIComponent(songName)}`);
    if (res.ok) {
      const data = await res.json();
      timings = data.timings || [];
      songStatusBadge.textContent = "Timings loaded";
      songStatusBadge.className = "status-badge ready";
      renderLineList();
    } else {
      timings = [];
      lineCount.textContent = "0 lines";
      songStatusBadge.textContent = "No timings (Align needed)";
      songStatusBadge.className = "status-badge warning";
      linesList.innerHTML = '<div class="placeholder-msg">Click "Re-align" to sync the lyrics with Whisper (or to let it write them if the song has none).</div>';
    }
  } catch (err) {
    timings = [];
    lineCount.textContent = "0 lines";
    songStatusBadge.textContent = "Ready to align";
  }
}
