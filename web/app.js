// content_tools Studio - Frontend Application with Lo-Fi Emo-Trap Engine

let currentSong = null;
let currentVideo = null; // id of the selected video of the song ("mobile-main", "youtube-4k", ...)
let videoList = []; // the selected song's videos (from /api/library)
let libSongs = []; // every song of the library with its videos
let timings = [];
let presets = {};
let activeJobPollInterval = null;

// Style state
let styleState = {
  font_name: "Helvetica",
  font_size: 48,
  box_width: 680,
  lowercase: true,
  primary_color: "#FFFF00",
  secondary_color: "#FFFFFF",
  outline_color: "#000000",
  back_color: "#80000000",
  text_opacity: 0.88,
  bold: true,
  italic: false,
  outline: 4.0,
  shadow: 2.0,
  alignment: 2,
  margin_l: 70,
  margin_r: 70,
  margin_v: 760,
  pos_x: null,
  pos_y: null,
  fade_in_ms: 150,
  fade_out_ms: 250,
  opacity_trailing: true,
  karaoke: true,
  karaoke_tag: "kf",
  blur: 0.0,
  pop_scale: 0.0,
  letter_spacing: 0,
  time_offset: 0,
};

// Lo-Fi Emo-Trap Aesthetic State. Defaults and knob ranges come from GET /api/aesthetics
// (single source of truth in video_fx.py); this minimal object is only the pre-load fallback.
let aestheticState = {
  enabled: true,
  color_wash: true,
  color_grade: false,
  framerate_decimate: true,
  iso_noise: true,
  chromatic_aberration: true,
  fogged_glass_vignette: true,
  crt_scanlines: true,
  sidechain_pump: true,
  fuzzed_glitch: true,
  ca_shift_px: 3,
};
let fxSchema = null;

// DOM elements
const songSelect = document.getElementById("songSelect");
const videoSelect = document.getElementById("videoSelect");
const videoBadge = document.getElementById("videoBadge");
const songStatusBadge = document.getElementById("songStatusBadge");
const btnRealign = document.getElementById("btnRealign");
const mainVideo = document.getElementById("mainVideo");
const subOverlay = document.getElementById("subOverlay");
const subText = document.getElementById("subText");
const videoContainer = document.getElementById("videoContainer");
const stageFx = document.getElementById("stageFx");

const timeDisplay = document.getElementById("timeDisplay");
const timelineSlider = document.getElementById("timelineSlider");
const linesList = document.getElementById("linesList");
const lineCount = document.getElementById("lineCount");

// Typography & Layout elements
const presetSelect = document.getElementById("presetSelect");
const btnSavePreset = document.getElementById("btnSavePreset");
const btnRenamePreset = document.getElementById("btnRenamePreset");
const btnDeletePreset = document.getElementById("btnDeletePreset");
const fontInput = document.getElementById("fontInput");
const fontsList = document.getElementById("fontsList");
const fontSize = document.getElementById("fontSize");
const fontSizeVal = document.getElementById("fontSizeVal");
const boxWidth = document.getElementById("boxWidth");
const boxWidthVal = document.getElementById("boxWidthVal");
const fontBold = document.getElementById("fontBold");
const fontItalic = document.getElementById("fontItalic");
const fontLowercase = document.getElementById("fontLowercase");
const letterSpacing = document.getElementById("letterSpacing");

// Colors & Appearance
const primaryColor = document.getElementById("primaryColor");
const secondaryColor = document.getElementById("secondaryColor");
const outlineColor = document.getElementById("outlineColor");
const textOpacity = document.getElementById("textOpacity");
const textOpacityVal = document.getElementById("textOpacityVal");
const outlineWidth = document.getElementById("outlineWidth");
const outlineVal = document.getElementById("outlineVal");
const shadowDepth = document.getElementById("shadowDepth");
const shadowVal = document.getElementById("shadowVal");
const blurAmount = document.getElementById("blurAmount");
const blurVal = document.getElementById("blurVal");

// Position elements
const marginV = document.getElementById("marginV");
const marginVVal = document.getElementById("marginVVal");
const posX = document.getElementById("posX");
const posXVal = document.getElementById("posXVal");
const posY = document.getElementById("posY");
const posYVal = document.getElementById("posYVal");

// Motion elements
const fadeIn = document.getElementById("fadeIn");
const fadeInVal = document.getElementById("fadeInVal");
const timeOffset = document.getElementById("timeOffset");
const timeOffsetVal = document.getElementById("timeOffsetVal");
const offsetMinus = document.getElementById("offsetMinus");
const offsetPlus = document.getElementById("offsetPlus");
const offsetReset = document.getElementById("offsetReset");
const fadeOut = document.getElementById("fadeOut");
const fadeOutVal = document.getElementById("fadeOutVal");
const opacityTrailing = document.getElementById("opacityTrailing");
const karaokeToggle = document.getElementById("karaokeToggle");
const karaokeTag = document.getElementById("karaokeTag");

// Aesthetic toggles
const lofiMasterToggle = document.getElementById("lofiMasterToggle");
const safeAreaToggle = document.getElementById("safeAreaToggle");
const safeTop = document.getElementById("safeTop");
const safeBottom = document.getElementById("safeBottom");
const safeSides = document.getElementById("safeSides");
const safeReadout = document.getElementById("safeReadout");
const reelsToggle = document.getElementById("reelsToggle");
const safeGuidesToggle = document.getElementById("safeGuidesToggle");
const reelsOverlay = document.getElementById("reelsOverlay");

// Output formats (/api/formats). Everything the UI computes in "script pixels" (caption position,
// safe area, line fitting) uses the format's reference canvas RW x RH: 1080x1920 for mobile,
// 1920x1080 for YouTube (libass scales it to the real file, even a 4K one).
const BUILTIN_FORMATS = [
  { id: "mobile", label: "Mobile 9:16", ref_w: 1080, ref_h: 1920, subdir: "",
    safe_area: { top: 130, bottom: 260, sides: 50 }, safe_limits: { top: 500, bottom: 500, sides: 250 },
    safe_default_on: true },
  { id: "youtube", label: "YouTube 16:9", ref_w: 1920, ref_h: 1080, subdir: "youtube",
    safe_area: { top: 54, bottom: 54, sides: 96 }, safe_limits: { top: 300, bottom: 300, sides: 500 },
    safe_default_on: false },
];
let formats = BUILTIN_FORMATS;
let FORMAT = formats[0];
let RW = FORMAT.ref_w;
let RH = FORMAT.ref_h;
// Every media/settings request names the selected video; without one the format's default is meant.
const fmtQuery = () => (currentVideo ? `video=${encodeURIComponent(currentVideo)}` : `format=${encodeURIComponent(FORMAT.id)}`);
const selectedVideo = () => videoList.find((v) => v.id === currentVideo) || null;

// Social safe area: margins (px of the reference frame) the whole picture is shrunk to fit inside.
// Mirrors lyrics_sync.parse_safe_area / safe_area_style so the preview matches the render.
let safeDefaults = { ...FORMAT.safe_area };
let safeState = { enabled: FORMAT.safe_default_on, ...safeDefaults };
let stageSafe = null; // the safe area the picture currently on the stage was rendered with

// One saved setting per format (the mobile one used to live under the plain "safeAreaCfg" key).
const safeKey = (id) => (id === "mobile" ? "safeAreaCfg" : `safeAreaCfg.${id}`);
function loadSafeState() {
  safeDefaults = { ...FORMAT.safe_area };
  safeState = { enabled: FORMAT.safe_default_on, ...safeDefaults };
  try {
    const saved = JSON.parse(localStorage.getItem(safeKey(FORMAT.id)) || "null");
    if (saved && typeof saved === "object") {
      for (const k of ["top", "bottom", "sides"]) {
        if (Number.isFinite(saved[k])) safeState[k] = saved[k];
      }
      if (typeof saved.enabled === "boolean") safeState.enabled = saved.enabled;
    }
  } catch (_) {}
}
loadSafeState();

function safePayload() {
  return safeState.enabled
    ? { top: safeState.top, bottom: safeState.bottom, sides: safeState.sides }
    : false;
}

// Where the shrunk picture sits, in reference-frame pixels (same maths as _safe_area_origin).
function safeGeometry(sa) {
  const boxW = (RW - 2 * sa.sides) / RW;
  const boxH = (RH - sa.top - sa.bottom) / RH;
  const s = Math.min(boxW, boxH);
  return { s, x0: sa.sides + (boxW * RW - s * RW) / 2, y0: sa.top + (boxH * RH - s * RH) / 2, boxW, boxH };
}

function syncSafeControls() {
  safeAreaToggle.checked = safeState.enabled;
  safeTop.value = safeState.top;
  safeBottom.value = safeState.bottom;
  safeSides.value = safeState.sides;
  document.getElementById("safeTopVal").textContent = safeState.top;
  document.getElementById("safeBottomVal").textContent = safeState.bottom;
  document.getElementById("safeSidesVal").textContent = safeState.sides;
  [safeTop, safeBottom, safeSides].forEach((el) => (el.disabled = !safeState.enabled));
  if (safeState.enabled) {
    const g = safeGeometry(safeState);
    safeReadout.textContent =
      `Picture shrinks to ${Math.round(g.s * 100)}% (${Math.round(g.s * RW)}\u00d7${Math.round(g.s * RH)} px).`;
  } else {
    safeReadout.textContent = "Off: the full frame is exported.";
  }
}

function saveSafeState() {
  try {
    localStorage.setItem(safeKey(FORMAT.id), JSON.stringify(safeState));
  } catch (_) {}
}
const fxControls = document.getElementById("fxControls");
const btnFxFrame = document.getElementById("btnFxFrame");
const btnFxClip = document.getElementById("btnFxClip");
const btnFxOriginal = document.getElementById("btnFxOriginal");
const btnFxResetAll = document.getElementById("btnFxResetAll");
const fxAutoRefresh = document.getElementById("fxAutoRefresh");
const fxFrameStatus = document.getElementById("fxFrameStatus");

// Action Buttons
const btnPreview10s = document.getElementById("btnPreview10s");
const btnRenderFull = document.getElementById("btnRenderFull");
const btnRenderClean = document.getElementById("btnRenderClean");
const jobCard = document.getElementById("jobCard");
const jobTitle = document.getElementById("jobTitle");
const jobProgressBar = document.getElementById("jobProgressBar");
const jobMessage = document.getElementById("jobMessage");
const jobOutputLinks = document.getElementById("jobOutputLinks");
const btnCancelJob = document.getElementById("btnCancelJob");
const previewPanel = document.getElementById("previewPanel");
const previewVideo = document.getElementById("previewVideo");
const btnClosePreview = document.getElementById("btnClosePreview");

let activeJobId = null;
const PREVIEW_SECONDS = 10;

// Buttons that start a long job; disabled while one is running.
const jobButtons = () => [btnRealign, btnPreview10s, btnRenderFull, btnRenderClean];
function setJobButtonsDisabled(disabled) {
  jobButtons().forEach((b) => b && (b.disabled = disabled));
}

// Where the 10s preview should start, always in *source* song time (mainVideo is never
// swapped for the preview, so its currentTime is the song position).
function pickPreviewStart() {
  const t = mainVideo.currentTime;
  if (Number.isFinite(t) && t > 0.05) return t;
  // Playhead untouched: begin at the first lyric line so the preview has captions.
  const first = timings.length ? timings[0].start + lyricOffset() : 0;
  return Math.max(0, first - 0.5);
}

function windowHasLyrics(start, duration) {
  const end = start + duration;
  const off = lyricOffset();
  return timings.some((l) => l.end + off > start && l.start + off < end);
}

// ---------------------------------------------------------------------------
// Global subtitle offset: shifts every caption (player + renders) without touching the line times.
// Lyric time = video time - offset.
// ---------------------------------------------------------------------------
const lyricOffset = () => Number(styleState.time_offset) || 0;
const offsetKey = (song) => `ct.offset:${song}`;

let offsetSaveTimer = null;

function setTimeOffset(value, { persist = true } = {}) {
  const v = Math.max(-5, Math.min(5, Math.round((Number(value) || 0) * 100) / 100));
  styleState.time_offset = v;
  timeOffset.value = v;
  timeOffsetVal.textContent = (v > 0 ? "+" : "") + v.toFixed(2);
  if (persist && currentSong) {
    // Saved on the server (.lyrics_sync/song_settings.json), debounced while the slider drags.
    const song = currentSong;
    const fmtId = FORMAT.id;
    const vid = currentVideo;
    clearTimeout(offsetSaveTimer);
    offsetSaveTimer = setTimeout(() => {
      fetch(`/api/song-settings/${encodeURIComponent(song)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ time_offset: v, format: fmtId, video: vid || undefined }),
      }).catch(() => { /* offline: the value still applies for this session */ });
    }, 300);
  }
  updateOverlay();
}

async function restoreSongOffset(song) {
  setTimeOffset(0, { persist: false });
  if (selectedVideo()?.kind === "edit") return; // its offset comes from the master match (loadStudioSong)
  let saved = 0;
  try {
    const res = await fetch(`/api/song-settings/${encodeURIComponent(song)}?${fmtQuery()}`);
    if (res.ok) saved = Number((await res.json()).time_offset) || 0;
  } catch (_) { /* ignore */ }
  // One-time move of offsets that older versions kept in this browser.
  if (!saved && FORMAT.id === "mobile" && !currentVideo) {
    try {
      const legacy = Number(localStorage.getItem(offsetKey(song))) || 0;
      if (legacy) {
        saved = legacy;
        localStorage.removeItem(offsetKey(song));
        if (song === currentSong) setTimeOffset(legacy); // persists it to the server
        return;
      }
    } catch (_) { /* ignore */ }
  }
  if (song === currentSong) setTimeOffset(saved, { persist: false });
  // First time this song is opened in a non-mobile format: measure the offset to the mobile video.
  if (!saved && !isReferenceVideo() && song === currentSong && !detectedBefore(song)) {
    detectOffset({ auto: true });
  }
}

const detectedKey = (song) => `ct.offsetDetected:${song}:${currentVideo || FORMAT.id}`;
// the video the lyric timings were measured on needs no offset detection
const isReferenceVideo = () => !!selectedVideo()?.reference || !selectedVideo() || selectedVideo().kind === "edit";
function detectedBefore(song) {
  try { return localStorage.getItem(detectedKey(song)) === "1"; } catch (_) { return false; }
}

// Compare this format's soundtrack with the mobile video the lyrics were aligned on.
async function detectOffset({ auto = false } = {}) {
  const song = currentSong;
  const fmtId = FORMAT.id;
  const status = document.getElementById("offsetDetectStatus");
  const btn = document.getElementById("btnDetectOffset");
  if (!song || isReferenceVideo()) return;
  status.hidden = false;
  status.textContent = "Measuring the offset to the mobile video...";
  btn.disabled = true;
  try {
    const res = await fetch(`/api/song-settings/${encodeURIComponent(song)}/detect-offset`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ format: fmtId, video: currentVideo || undefined }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
    if (song !== currentSong || fmtId !== FORMAT.id) return; // the user moved on
    try { localStorage.setItem(detectedKey(song), "1"); } catch (_) { /* ignore */ }
    const sign = body.offset > 0 ? "+" : "";
    const conf = `confidence ${Math.round(body.confidence * 100)}%`;
    if (body.reliable) {
      setTimeOffset(body.offset);
      status.textContent = `Detected ${sign}${body.offset.toFixed(2)} s (${conf}) and applied.`;
    } else {
      status.textContent = `Could not match the sound reliably (${sign}${body.offset.toFixed(2)} s, ${conf}); offset left unchanged, adjust it by ear.`;
    }
  } catch (err) {
    if (auto) status.hidden = true; // e.g. there is no mobile video to compare with: stay quiet
    else status.textContent = `Detect failed: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

// Initialize app
document.addEventListener("DOMContentLoaded", async () => {
  await loadFonts();
  await initAesthetics();
  await loadPresets();
  await initFormats();
  await loadSongs();
  setupEventListeners();
  setupLineEditor();
  setupDragReposition();
  setupOverlayTracking();
  setupPanels();
  setupSafeArea();
  setupLookTab();
});

// The caption overlay is positioned in pixels from the video's on-screen box, so it must be
// recomputed whenever that box changes - not only on playback ticks.
function setupOverlayTracking() {
  let queued = false;
  const refresh = () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => {
      queued = false;
      updateOverlay();
    });
  };
  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(refresh);
    ro.observe(mainVideo);
    ro.observe(videoContainer);
  }
  window.addEventListener("resize", refresh);
  ["loadedmetadata", "loadeddata", "seeked", "emptied"].forEach((ev) =>
    mainVideo.addEventListener(ev, refresh)
  );
}

function closePreviewModal() {
  previewVideo.pause();
  previewVideo.removeAttribute("src");
  previewVideo.load();
  previewPanel.hidden = true;
}

// Back to the plain source frame (also drops any in-flight FX render, whose result would be stale).
function hideStageFx() {
  fxFrameReq += 1;
  if (fxFrameAbort) fxFrameAbort.abort();
  clearTimeout(fxFrameTimer);
  stageFx.hidden = true;
  stageSafe = null;
  fxFrameStatus.textContent = "";
  updateOverlay();
}
