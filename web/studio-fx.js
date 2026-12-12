// Studio: Lo-Fi effect knobs generated from /api/aesthetics.
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// ---------------------------------------------------------------------------
// FX knobs: controls are generated from /api/aesthetics
// ---------------------------------------------------------------------------
const fxFieldEls = {}; // field name -> { input, valueEl }
const fxToggleEls = {}; // toggle field name -> checkbox
let fxFrameTimer = null;
let framingEdit = false; // an edit video's framed copy is being made: there is nothing to render yet
let fxFrameReq = 0;
let fxFrameUrl = null;
let fxFrameAbort = null;

async function initAesthetics() {
  try {
    const res = await fetch("/api/aesthetics");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    fxSchema = await res.json();
  } catch (err) {
    console.warn("Failed to load FX schema:", err);
    fxControls.innerHTML = '<div class="placeholder-msg">Could not load effect settings.</div>';
    return;
  }
  aestheticState = { ...fxSchema.defaults };
  buildFxControls();
  syncFxControls();
}

function fxDecimals(step) {
  const str = String(step);
  return str.includes(".") ? str.split(".")[1].length : 0;
}

function fxFormat(name, value) {
  return Number(value).toFixed(fxDecimals(fxSchema.fields[name].step));
}

function buildFxControls() {
  fxControls.innerHTML = "";
  fxSchema.groups.forEach((group) => {
    const names = Object.keys(fxSchema.fields).filter(
      (n) => fxSchema.fields[n].group === group.id && fxSchema.fields[n].ui
    );
    const card = document.createElement("section");
    card.className = "fx-card";
    card.innerHTML = `
      <header class="fx-card-head">
        ${group.toggle ? '<input type="checkbox" class="fx-toggle" aria-label="Enable">' : ""}
        <button type="button" class="fx-expand" aria-expanded="false">
          <span class="fx-title"></span><span class="fx-hint"></span>
        </button>
        <button type="button" class="mini fx-reset" title="Reset this effect to its defaults">↺</button>
      </header>
      <div class="fx-card-body" hidden></div>`;
    card.querySelector(".fx-title").textContent = group.label;
    card.querySelector(".fx-hint").textContent = group.hint || "";
    const body = card.querySelector(".fx-card-body");

    if (group.toggle) {
      const box = card.querySelector(".fx-toggle");
      fxToggleEls[group.toggle] = box;
      box.addEventListener("change", () => {
        aestheticState[group.toggle] = box.checked;
        scheduleFxFrame();
      });
    }
    const expand = card.querySelector(".fx-expand");
    expand.addEventListener("click", () => {
      body.hidden = !body.hidden;
      expand.setAttribute("aria-expanded", String(!body.hidden));
      card.classList.toggle("open", !body.hidden);
    });
    card.querySelector(".fx-reset").addEventListener("click", () => {
      if (group.toggle) aestheticState[group.toggle] = fxSchema.defaults[group.toggle];
      names.forEach((n) => (aestheticState[n] = fxSchema.defaults[n]));
      syncFxControls();
      scheduleFxFrame();
    });

    names.forEach((name) => {
      const spec = fxSchema.fields[name];
      const row = document.createElement("div");
      row.className = "fx-row";
      if (spec.hint) row.title = spec.hint;
      row.innerHTML = '<label><span class="fx-label"></span> <span class="fx-val"></span></label>' +
        '<input type="range">';
      row.querySelector(".fx-label").textContent = spec.label;
      const input = row.querySelector("input");
      input.min = spec.min;
      input.max = spec.max;
      input.step = spec.step;
      const valueEl = row.querySelector(".fx-val");
      fxFieldEls[name] = { input, valueEl };
      input.addEventListener("input", () => {
        const v = spec.kind === "int" ? Math.round(Number(input.value)) : Number(input.value);
        aestheticState[name] = v;
        valueEl.textContent = fxFormat(name, v);
      });
      input.addEventListener("change", scheduleFxFrame); // on release, not while dragging
      body.appendChild(row);
    });
    fxControls.appendChild(card);
  });
}

// Push aestheticState into every control.
function syncFxControls() {
  lofiMasterToggle.checked = !!aestheticState.enabled;
  Object.entries(fxToggleEls).forEach(([name, box]) => (box.checked = !!aestheticState[name]));
  Object.entries(fxFieldEls).forEach(([name, { input, valueEl }]) => {
    const v = aestheticState[name];
    input.value = v;
    valueEl.textContent = fxFormat(name, v);
  });
}

function applyAesthetics(fx) {
  aestheticState = { ...(fxSchema ? fxSchema.defaults : {}), ...fx };
  syncFxControls();
  scheduleFxFrame();
}

function scheduleFxFrame() {
  if (!currentSong || framingEdit) return;
  // With the safe area on the stage must always show the shrunk picture (the caption overlay is
  // placed on it), even when FX auto-refresh is off.
  if (!fxAutoRefresh.checked && !safeState.enabled) return;
  clearTimeout(fxFrameTimer);
  fxFrameTimer = setTimeout(() => (fxAutoRefresh.checked ? renderFxFrame() : renderSafeFrame()), 350);
}

function renderSafeFrame() {
  const t = stageTime();
  return showStageFx("/api/fx-frame", { time_sec: t, apply_fx: false }, `frame at ${t.toFixed(1)}s (safe area)`);
}

// The frame to show: the scrubbed time, or just inside the first line when nothing is chosen yet.
function stageTime() {
  return mainVideo.currentTime > 0.05 ? mainVideo.currentTime : (timings[0]?.start ?? 0) + 1;
}

// Run an FX request and lay the result (a JPEG frame or a GIF clip) over the video.
async function showStageFx(url, body, label) {
  if (!currentSong) return alert("Select a song first.");
  const mine = ++fxFrameReq;
  if (fxFrameAbort) fxFrameAbort.abort(); // a newer request makes the in-flight one pointless
  fxFrameAbort = new AbortController();
  fxFrameStatus.textContent = "rendering...";
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        song_name: currentSong,
        format: FORMAT.id,
        video: currentVideo || undefined,
        aesthetics: aestheticState,
        safe_area: safePayload(),
        apply_fx: aestheticState.enabled,
        ...body,
      }),
      signal: fxFrameAbort.signal,
    });
    if (mine !== fxFrameReq) return;
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `HTTP ${res.status}`);
    }
    const blob = await res.blob();
    if (mine !== fxFrameReq) return;
    if (fxFrameUrl) URL.revokeObjectURL(fxFrameUrl);
    fxFrameUrl = URL.createObjectURL(blob);
    stageFx.src = fxFrameUrl;
    stageFx.hidden = false;
    stageSafe = safeState.enabled ? { ...safeState } : null;
    fxFrameStatus.textContent = label;
    updateOverlay();
  } catch (err) {
    if (err.name === "AbortError") return; // superseded on purpose
    if (mine === fxFrameReq) fxFrameStatus.textContent = `failed: ${err.message}`;
  }
}

function renderFxFrame() {
  const t = stageTime();
  return showStageFx("/api/fx-frame", { time_sec: t }, `frame at ${t.toFixed(1)}s`);
}

function renderFxClip() {
  const t = stageTime();
  return showStageFx("/api/fx-clip", { time_sec: t, duration: 1.0 }, `clip from ${t.toFixed(1)}s`);
}
