// Look: caption style, effects and safe area saved on the selected video.
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// ---------------------------------------------------------------------------
// Look: caption style + effects + safe area are saved on the selected video (song.json), never only
// in this page. The Look tab edits them; Studio, Edit and Snippets read the saved look.
// ---------------------------------------------------------------------------
const STYLE_DEFAULTS = (() => { const { time_offset: _o, ...rest } = styleState; return rest; })();
const lookCaptionsEl = document.getElementById("lookCaptions");
const lookSaveStatus = document.getElementById("lookSaveStatus");
let lookSig = "";
let lookLoading = false;
let lookPreset = null;
let lookSaving = Promise.resolve();

function currentLook() {
  const { time_offset: _ignored, ...style } = styleState;
  return { style, aesthetics: aestheticState, safe_area: safePayload(), captions: lookCaptionsEl.checked, preset: lookPreset };
}
const lookSignature = () => JSON.stringify(currentLook());

function describeLook() {
  const bits = [lookPreset ? `preset "${lookPreset}"` : "custom"];
  bits.push(aestheticState.enabled ? "Lo-Fi effects on" : "effects off");
  bits.push(safeState.enabled ? "safe area on" : "full frame");
  return bits.join(" · ");
}

function applyVideoLook(look) {
  lookLoading = true;
  try {
    const caption = (FORMAT && FORMAT.caption_defaults) || {};
    applyStyle({ ...STYLE_DEFAULTS, ...caption, ...(look.style || {}) });
    applyAesthetics(look.aesthetics || {});
    const sa = look.safe_area;
    safeDefaults = { ...FORMAT.safe_area };
    safeState = { enabled: !!sa, ...safeDefaults, ...(sa && typeof sa === "object" ? sa : {}) };
    lookCaptionsEl.checked = look.captions !== false;
    lookPreset = look.preset || null;
    if (lookPreset && presets[lookPreset]) presetSelect.value = lookPreset;
    syncSafeControls();
    renderReelsOverlay();
    updatePresetButtons();
    document.getElementById("studioLookText").textContent = describeLook();
    document.getElementById("lookVideoTitle").textContent = selectedVideo() ? `Look · ${currentSong} · ${videoLabel(selectedVideo())}` : "Look";
  } finally {
    lookLoading = false;
  }
  lookSig = lookSignature();
}

async function loadVideoLook() {
  const v = selectedVideo();
  const entry = libSongs.find((s) => s.name === currentSong);
  if (!v || !entry) {
    applyVideoLook({});
    return;
  }
  let look = {};
  let saved = false;
  try {
    const res = await fetch(`/api/library/songs/${encodeURIComponent(entry.id)}/videos/${encodeURIComponent(v.id)}/look`);
    if (res.ok) {
      const d = await res.json();
      look = d.look || {};
      saved = !!d.saved;
    }
  } catch (_) { /* defaults */ }
  let migrated = false;
  // First run after the upgrade: a main video without a look takes the caption style and the safe
  // area this browser kept for its format, so nothing you tuned is lost.
  if (!saved && v.kind === "lyric") {
    const old = readStyleStore()[v.format];
    if (old && typeof old === "object") { look = { ...look, style: old }; migrated = true; }
    try {
      const sa = JSON.parse(localStorage.getItem(safeKey(v.format)) || "null");
      if (sa && typeof sa === "object") {
        look = { ...look, safe_area: sa.enabled === false ? false : { top: sa.top, bottom: sa.bottom, sides: sa.sides } };
        migrated = true;
      }
    } catch (_) { /* ignore */ }
  }
  applyVideoLook(look);
  if (migrated) lookSig = ""; // differs from the current state: the next poll saves it
}

async function saveLook() {
  const entry = libSongs.find((s) => s.name === currentSong);
  if (!entry || !currentVideo || lookLoading) return;
  const sig = lookSignature();
  const body = currentLook();
  const url = `/api/library/songs/${encodeURIComponent(entry.id)}/videos/${encodeURIComponent(currentVideo)}/look`;
  lookSaveStatus.textContent = "Saving...";
  lookSaving = lookSaving.then(async () => {
    try {
      const res = await fetch(url, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
      if (url.includes(encodeURIComponent(currentVideo || ""))) lookSig = sig;
      const v = videoList.find((x) => url.endsWith(`/videos/${encodeURIComponent(x.id)}/look`));
      if (v) v.has_look = true;
      lookSaveStatus.textContent = "Saved";
      document.getElementById("studioLookText").textContent = describeLook();
    } catch (e) {
      lookSaveStatus.textContent = `Not saved: ${e.message}`;
    }
  });
  return lookSaving;
}
const flushLookSave = async () => { if (currentVideo && !lookLoading && lookSignature() !== lookSig) await saveLook(); else await lookSaving; };
setInterval(() => { if (currentVideo && !lookLoading && lookSignature() !== lookSig) saveLook(); }, 700);

// The stage (video, caption overlay, effects frame) is one element that lives in the Studio or in the
// Look tab, whichever is showing, so there is a single copy of the overlay maths.
function placeStage(tab) {
  const pos = document.getElementById("positionSection");
  const posSlot = document.getElementById(tab === "look" ? "lookPositionSlot" : "studioPositionSlot");
  if (pos && posSlot && pos.parentElement !== posSlot) posSlot.append(pos);
  const block = document.getElementById("stageBlock");
  const slot = document.getElementById(tab === "look" ? "lookStageSlot" : "studioStageSlot");
  if (block && slot && block.parentElement !== slot) slot.append(block);
  const v = selectedVideo();
  document.body.classList.toggle("is-edit-video", !!(v && v.kind === "edit")); // hides render / align / timing
  updateOverlay();
}

async function lookTabShown() {
  if (!lookLoading && lookSignature() === lookSig) await loadVideoLook(); // pick up toggles made in other tabs
  fillLookCopy();
}

function fillLookCopy() {
  const sel = document.getElementById("lookCopyFrom");
  sel.innerHTML = '<option value="">Copy the look from...</option>';
  libSongs.forEach((s) => s.videos.forEach((v) => {
    if (s.name === currentSong && v.id === currentVideo) return;
    sel.append(new Option(`${s.name} · ${videoLabel(v)}`, `${s.id}|${v.id}`));
  }));
}

function setupLookTab() {
  document.getElementById("btnOpenLook").addEventListener("click", () => document.querySelector('.tab-btn[data-tab="look"]').click());
  videoSelect.addEventListener("change", () => selectVideo(videoSelect.value || null));
  document.getElementById("btnLookCopy").addEventListener("click", async () => {
    const [sid, vid] = (document.getElementById("lookCopyFrom").value || "").split("|");
    if (!sid) return;
    const res = await fetch(`/api/library/songs/${encodeURIComponent(sid)}/videos/${encodeURIComponent(vid)}/look`);
    if (!res.ok) return alert("Could not read that look.");
    applyVideoLook((await res.json()).look);
    lookSig = ""; // differs from the saved look: saved by the next poll
    lookSaveStatus.textContent = "Copied: saving...";
  });
}
