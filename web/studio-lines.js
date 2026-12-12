// Studio: the lyric line editor (auto-saved to PUT /api/timings/{song}).
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// ---------------------------------------------------------------------------
// Lyric line editor (text / start / end), auto-saved to PUT /api/timings/{song}
// ---------------------------------------------------------------------------
const NUDGE_SECONDS = 0.05;
const saveStatusEl = document.getElementById("saveStatus");
let saveTimer = null;
let saveInFlight = null;
let dirtySong = null; // song whose edits are not yet confirmed by the server
let editCounter = 0; // bumped on every edit; lets a late save response detect newer edits
let pendingRender = false; // a re-render was deferred because an input had focus
let focusAfterRender = null;

const round2 = (n) => Math.round(n * 100) / 100;

function setSaveStatus(text, cls = "") {
  if (!saveStatusEl) return;
  saveStatusEl.textContent = text;
  saveStatusEl.className = `save-status ${cls}`.trim();
}

function markDirty() {
  dirtySong = currentSong;
  editCounter += 1;
  setSaveStatus("Unsaved changes…", "pending");
  clearTimeout(saveTimer);
  saveTimer = setTimeout(saveTimings, 600);
}

// Resolves true when every edit has been persisted (or there was nothing to save).
async function saveTimings() {
  clearTimeout(saveTimer);
  saveTimer = null;
  while (saveInFlight) await saveInFlight; // serialise saves
  if (!dirtySong) return true;

  const song = dirtySong;
  const sentAt = editCounter;
  dirtySong = null;
  setSaveStatus("Saving…", "pending");
  saveInFlight = (async () => {
    try {
      const res = await fetch(`/api/timings/${encodeURIComponent(song)}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ timings }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
      // Adopt the server's normalised lines only if nothing was edited meanwhile.
      if (song === currentSong && editCounter === sentAt && !dirtySong) {
        applyServerTimings(data.timings);
      }
      if (!dirtySong) setSaveStatus("Saved", "ok");
    } catch (err) {
      dirtySong = song; // keep it dirty so the next edit / action retries
      setSaveStatus(`Save failed: ${err.message}`, "error");
    }
  })();
  try {
    await saveInFlight;
  } finally {
    saveInFlight = null;
  }
  return !dirtySong;
}

// Make sure the server has our edits before something reads them from disk.
async function flushTimings() {
  if (!dirtySong && !saveInFlight) return true;
  return saveTimings();
}

function applyServerTimings(serverTimings) {
  timings = serverTimings;
  if (linesList.contains(document.activeElement)) {
    if (linesList.querySelectorAll(".line-item").length === timings.length) syncRowValues();
    else pendingRender = true;
  } else {
    renderLineList();
  }
  updateOverlay();
}

function syncRowValues() {
  linesList.querySelectorAll(".line-item").forEach((row, i) => {
    const line = timings[i];
    if (!line) return;
    const set = (sel, value, keepIfFocused) => {
      const el = row.querySelector(sel);
      if (el && !(keepIfFocused && el === document.activeElement)) el.value = value;
    };
    // Never rewrite the text box being typed in; time fields have already committed
    // (on change), so show the server's clamped values even if still focused.
    set(".line-text-input", line.text, true);
    set(".line-start", line.start.toFixed(2), false);
    set(".line-end", line.end.toFixed(2), false);
  });
}

function buildLineRow(line, index) {
  const item = document.createElement("div");
  item.className = "line-item";
  item.dataset.index = index;
  item.innerHTML = `
    <div class="line-row-top">
      <button class="mini" data-action="play" title="Play from this line">▶</button>
      <input class="line-text-input" type="text" spellcheck="false" aria-label="Line text">
    </div>
    <div class="line-row-times">
      <span class="time-group" title="Start (seconds)">
        <button class="mini" data-action="start-" title="Start -${NUDGE_SECONDS}s">−</button>
        <input class="line-start" type="number" step="0.01" min="0" aria-label="Start seconds">
        <button class="mini" data-action="start+" title="Start +${NUDGE_SECONDS}s">+</button>
        <button class="mini" data-action="start-now" title="Set start to playhead">⌖</button>
      </span>
      <span class="time-group" title="End (seconds)">
        <button class="mini" data-action="end-" title="End -${NUDGE_SECONDS}s">−</button>
        <input class="line-end" type="number" step="0.01" min="0" aria-label="End seconds">
        <button class="mini" data-action="end+" title="End +${NUDGE_SECONDS}s">+</button>
        <button class="mini" data-action="end-now" title="Set end to playhead">⌖</button>
      </span>
      <span class="time-group row-actions">
        <button class="mini" data-action="add" title="Add a line after this one">＋</button>
        <button class="mini danger" data-action="delete" title="Delete this line">🗑</button>
      </span>
    </div>`;
  item.querySelector(".line-text-input").value = line.text;
  item.querySelector(".line-start").value = line.start.toFixed(2);
  item.querySelector(".line-end").value = line.end.toFixed(2);
  return item;
}

function renderLineList() {
  pendingRender = false;
  linesList.innerHTML = "";
  lineCount.textContent = `${timings.length} lines`;
  timings.forEach((line, index) => linesList.appendChild(buildLineRow(line, index)));
  if (focusAfterRender !== null) {
    const input = linesList.querySelector(`.line-item[data-index="${focusAfterRender}"] .line-text-input`);
    focusAfterRender = null;
    if (input) {
      input.focus();
      input.select();
    }
  }
}

function setLineTime(index, field, value) {
  const line = timings[index];
  if (!line || !Number.isFinite(value)) return;
  line[field] = Math.max(0, round2(value));
  const row = linesList.querySelector(`.line-item[data-index="${index}"]`);
  const input = row && row.querySelector(field === "start" ? ".line-start" : ".line-end");
  if (input) input.value = line[field].toFixed(2);
  markDirty();
  updateOverlay();
}

function setupLineEditor() {
  linesList.addEventListener("input", (e) => {
    if (!e.target.classList.contains("line-text-input")) return;
    const index = Number(e.target.closest(".line-item").dataset.index);
    timings[index].text = e.target.value;
    markDirty();
  });

  linesList.addEventListener("change", (e) => {
    const index = Number(e.target.closest(".line-item")?.dataset.index);
    if (e.target.classList.contains("line-start")) {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) setLineTime(index, "start", v);
      else e.target.value = timings[index].start.toFixed(2);
    } else if (e.target.classList.contains("line-end")) {
      const v = parseFloat(e.target.value);
      if (Number.isFinite(v)) setLineTime(index, "end", v);
      else e.target.value = timings[index].end.toFixed(2);
    }
  });

  linesList.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-action]");
    if (!btn) return;
    const index = Number(btn.closest(".line-item").dataset.index);
    const line = timings[index];
    const now = mainVideo.currentTime || 0;
    switch (btn.dataset.action) {
      case "play": // show this line: jump to its middle and refresh the frame
        mainVideo.currentTime = Math.max(0, (line.start + line.end) / 2 + lyricOffset());
        break;
      case "start-": setLineTime(index, "start", line.start - NUDGE_SECONDS); break;
      case "start+": setLineTime(index, "start", line.start + NUDGE_SECONDS); break;
      case "end-": setLineTime(index, "end", line.end - NUDGE_SECONDS); break;
      case "end+": setLineTime(index, "end", line.end + NUDGE_SECONDS); break;
      case "start-now": setLineTime(index, "start", now - lyricOffset()); break;
      case "end-now": setLineTime(index, "end", now - lyricOffset()); break;
      case "add": {
        const next = timings[index + 1];
        const gap = next ? next.start - line.end : 2;
        const MIN_NEW = 0.5;
        let start = round2(line.end);
        let length = Math.min(2, Math.max(gap, MIN_NEW));
        if (gap < MIN_NEW) {
          // Back-to-back lines: take the room from the end of this line so neighbouring
          // lines don't get pushed around by the server's overlap resolution.
          const room = Math.min(MIN_NEW, Math.max(0, (line.end - line.start) / 2));
          line.end = round2(line.end - room);
          start = line.end;
          length = Math.max(room, 0.1);
        }
        timings.splice(index + 1, 0, {
          text: "new line",
          start,
          end: round2(start + length),
          words: [],
        });
        focusAfterRender = index + 1;
        renderLineList();
        markDirty();
        break;
      }
      case "delete":
        if (!confirm(`Delete this line?\n\n"${line.text}"`)) return;
        timings.splice(index, 1);
        renderLineList();
        markDirty();
        break;
    }
  });

  // Re-render deferred while typing once focus leaves the list.
  linesList.addEventListener("focusout", () => {
    setTimeout(() => {
      if (pendingRender && !linesList.contains(document.activeElement)) renderLineList();
    }, 0);
  });

  window.addEventListener("beforeunload", (e) => {
    if (dirtySong || saveInFlight) e.preventDefault();
  });
}

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

// Where the caption sits, in the format's reference render space: the explicit drag/slider position when set,
// otherwise the alignment grid + bottom margin (same rules the overlay has always used).
function effectivePos() {
  if (styleState.pos_x !== null && styleState.pos_y !== null) {
    return { x: styleState.pos_x, y: styleState.pos_y };
  }
  const al = styleState.alignment;
  let x = RW / 2;
  if ([7, 4, 1].includes(al)) x = 0.15 * RW;
  else if ([9, 6, 3].includes(al)) x = 0.85 * RW;
  let y;
  if ([7, 8, 9].includes(al)) y = 0.15 * RH;
  else if ([4, 5, 6].includes(al)) y = 0.5 * RH;
  else y = RH - styleState.margin_v;
  return { x: Math.round(x), y: Math.round(y) };
}

// The renderer only honours pos_x/pos_y when BOTH are set, so moving one slider must seed the other
// from where the caption currently is (otherwise the first slider does nothing).
function seedCustomPosition() {
  if (styleState.pos_x !== null && styleState.pos_y !== null) return;
  const cur = effectivePos();
  if (styleState.pos_x === null) styleState.pos_x = cur.x;
  if (styleState.pos_y === null) styleState.pos_y = cur.y;
}

// Write the position-related controls from styleState (sliders, labels, alignment buttons).
function syncPositionControls() {
  const custom = styleState.pos_x !== null && styleState.pos_y !== null;
  const pos = effectivePos();
  posX.value = pos.x;
  posY.value = pos.y;
  const al = styleState.alignment;
  const gridX = [7, 4, 1].includes(al) ? "Left" : [9, 6, 3].includes(al) ? "Right" : "Center";
  posXVal.textContent = custom ? `${pos.x}px` : gridX;
  const gridY = [7, 8, 9].includes(al) ? "Top" : [4, 5, 6].includes(al) ? "Middle" : "Bottom";
  posYVal.textContent = custom ? `${pos.y}px` : gridY;
  marginV.value = styleState.margin_v;
  marginVVal.textContent = styleState.margin_v;
  document.querySelectorAll(".btn-align").forEach((b) => {
    b.classList.toggle("active", parseInt(b.dataset.align, 10) === styleState.alignment);
  });
}
