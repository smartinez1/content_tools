// Studio: the live caption overlay renderer and drag-to-reposition.
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// Live Subtitle Overlay Renderer
// ---------------------------------------------------------------------------
// Keep words whole (mirror of plan_line_fit in lyrics_sync.py, in reference script pixels).
// A word is only cut when it is wider than the text column. Order of preference: widen the column
// for that line, then shrink the font, and only as a last resort split the word with a trailing "-".
// ---------------------------------------------------------------------------
const FIT = { minScale: 0.6, minSide: 30, safety: 1.03 };
const fitCtx = document.createElement("canvas").getContext("2d");

function measureScript(text, size) {
  fitCtx.font = `${styleState.italic ? "italic " : ""}${styleState.bold ? "bold " : ""}${size}px ` +
    `"${styleState.font_name}", Helvetica, Arial, sans-serif`;
  return fitCtx.measureText(text).width + (styleState.letter_spacing || 0) * text.length;
}

function splitWord(word, size, maxWidth) {
  const chunks = [];
  let rest = word;
  while (rest.length > 2 && measureScript(rest, size) > maxWidth) {
    let n = rest.length - 1;
    while (n > 1 && measureScript(rest.slice(0, n) + "-", size) > maxWidth) n--;
    chunks.push(rest.slice(0, n) + "-");
    rest = rest.slice(n);
  }
  chunks.push(rest);
  return chunks;
}

function baseMargins() {
  if (styleState.box_width) {
    const side = Math.max(10, Math.floor((RW - Number(styleState.box_width)) / 2));
    return [side, side];
  }
  return [styleState.margin_l ?? 70, styleState.margin_r ?? 70];
}

function planLineFit(words) {
  const [ml, mr] = baseMargins();
  const plan = { margins: [ml, mr], fontSize: styleState.font_size, chunks: {} };
  const widths = words.map((w) => measureScript(w, styleState.font_size) * FIT.safety);
  const widest = Math.max(0, ...widths);
  if (widest <= RW - ml - mr) return plan;

  const maxAvail = RW - 2 * FIT.minSide;
  if (widest <= maxAvail) {
    const side = Math.max(FIT.minSide, Math.floor((RW - widest) / 2));
    plan.margins = [Math.min(ml, side), Math.min(mr, side)];
    return plan;
  }
  plan.margins = [FIT.minSide, FIT.minSide];
  const scale = maxAvail / widest;
  if (scale >= FIT.minScale) {
    plan.fontSize = Math.max(1, Math.floor(styleState.font_size * scale * 0.98));
    return plan;
  }
  words.forEach((w, i) => {
    if (widths[i] > maxAvail) plan.chunks[i] = splitWord(w, styleState.font_size, maxAvail / FIT.safety);
  });
  return plan;
}

function updateOverlay() {
  if (!mainVideo.videoWidth) return;
  // videoWidth is the intrinsic size; the element can still be displayed at 0x0 (e.g. while the
  // layout is being squeezed). Hide rather than compute coordinates from a zero-size box.
  if (!mainVideo.clientWidth || !mainVideo.clientHeight) {
    subOverlay.style.display = "none";
    return;
  }

  // Lay the FX image exactly over the (hidden-behind) source frame.
  stageFx.style.left = `${mainVideo.offsetLeft}px`;
  stageFx.style.top = `${mainVideo.offsetTop}px`;
  stageFx.style.width = `${mainVideo.clientWidth}px`;
  stageFx.style.height = `${mainVideo.clientHeight}px`;
  reelsOverlay.style.left = stageFx.style.left;
  reelsOverlay.style.top = stageFx.style.top;
  reelsOverlay.style.width = stageFx.style.width;
  reelsOverlay.style.height = stageFx.style.height;

  // This is a still frame used to place the caption, so show the closest line even in a gap.
  const t = mainVideo.currentTime - lyricOffset(); // lyric time
  const distance = (l) => (t < l.start ? l.start - t : t > l.end ? t - l.end : 0);
  const currentLine = timings.reduce((best, l) => (!best || distance(l) < distance(best) ? l : best), null);

  if (!currentLine) {
    subOverlay.style.display = "none";
    return;
  }

  subOverlay.style.display = "block";

  const fmt = (str) => styleState.lowercase ? (str || "").toLowerCase() : (str || "");
  const useKaraoke = styleState.karaoke && currentLine.words && currentLine.words.length;
  const tokens = useKaraoke ? currentLine.words.map((w) => fmt(w.text)) : fmt(currentLine.text).split(/\s+/).filter(Boolean);
  const plan = planLineFit(tokens);

  // Typography
  subOverlay.style.fontFamily = `"${styleState.font_name}", Helvetica, Arial, sans-serif`;
  subOverlay.style.fontWeight = styleState.bold ? "bold" : "normal";
  subOverlay.style.fontStyle = styleState.italic ? "italic" : "normal";
  subOverlay.style.letterSpacing = `${styleState.letter_spacing}px`;
  subOverlay.style.opacity = styleState.text_opacity !== undefined ? styleState.text_opacity : 0.88;

  // Scale font relative to the displayed height vs the format's reference height
  const vidHeight = mainVideo.clientHeight || videoContainer.clientHeight;
  const scaleRatio = vidHeight / RH;
  const computedFontSize = Math.max(3, plan.fontSize * scaleRatio);
  subOverlay.style.fontSize = `${computedFontSize}px`;

  // Scale subtitle box width to force blocky line wrapping
  const vidWidth = mainVideo.clientWidth || videoContainer.clientWidth;
  const scaleRatioW = vidWidth / RW;
  subOverlay.style.maxWidth = `${Math.max(40, (RW - plan.margins[0] - plan.margins[1]) * scaleRatioW)}px`;

  // Outline, Shadow & Chromatic simulation
  const strokePx = Math.max(0.4, styleState.outline * scaleRatio * 1.5);
  const shadowPx = styleState.shadow * scaleRatio * 2;
  subOverlay.style.webkitTextStroke = `${strokePx}px ${styleState.outline_color}`;

  let shadowStr = `${shadowPx}px ${shadowPx}px 0px ${styleState.outline_color}`;
  if (aestheticState.enabled && aestheticState.chromatic_aberration && (aestheticState.ca_shift_px ?? 3) > 0) {
    const off = ((aestheticState.ca_shift_px ?? 3) * 2) / 3; // 3px in the render ~ 2px in the player
    shadowStr += `, -${off}px 0 rgba(255, 30, 80, 0.65), ${off}px 0 rgba(0, 150, 255, 0.65)`;
  }
  subOverlay.style.textShadow = shadowStr;

  // Blur
  const filters = [];
  if (styleState.blur > 0) {
    filters.push(`blur(${styleState.blur}px)`);
  }
  subOverlay.style.filter = filters.length ? filters.join(" ") : "none";

  // Positioning
  const vidRect = mainVideo.getBoundingClientRect();
  const contRect = videoContainer.getBoundingClientRect();

  const offsetX = vidRect.left - contRect.left;
  const offsetY = vidRect.top - contRect.top;

  let pos = effectivePos();
  if (stageSafe) {
    // The picture on the stage is shrunk into the safe area, and the render moves the captions
    // with it (size unchanged), so show them at the mapped spot.
    const g = safeGeometry(stageSafe);
    pos = { x: g.x0 + pos.x * g.s, y: g.y0 + pos.y * g.s };
  }
  const xPct = (pos.x / RW) * 100;
  const yPct = (pos.y / RH) * 100;

  subOverlay.style.left = `${offsetX + (vidWidth * xPct) / 100}px`;
  subOverlay.style.top = `${offsetY + (vidHeight * yPct) / 100}px`;
  subOverlay.style.transform = "translate(-50%, -50%)";

  // Karaoke and lowercase rendering. Words are separated by real spaces so the browser wraps
  // between words (like the renderer) instead of inside them.
  const pieces = (i, text) => (plan.chunks[i] || [text]).map(escapeHtml).join("<br>");

  if (useKaraoke) {
    subText.innerHTML = currentLine.words.map((w, i) => {
      const col = t >= w.start ? styleState.primary_color : styleState.secondary_color;
      return `<span style="color: ${col};">${pieces(i, tokens[i])}</span>`;
    }).join(" ");
  } else {
    subText.innerHTML = tokens.map((tok, i) => pieces(i, tok)).join(" ");
    subText.style.color = styleState.secondary_color;
  }

  // Highlight line in line list
  const activeIdx = timings.indexOf(currentLine);
  document.querySelectorAll(".line-item").forEach((el, idx) => {
    if (idx === activeIdx) {
      const becameActive = !el.classList.contains("active");
      el.classList.add("active");
      // Only follow playback; don't yank the list while the user is editing in it.
      if (becameActive && !linesList.contains(document.activeElement)) {
        el.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    } else {
      el.classList.remove("active");
    }
  });
}

// Drag overlay to reposition in video
function setupDragReposition() {
  let isDragging = false;

  subOverlay.addEventListener("mousedown", (e) => {
    isDragging = true;
    subOverlay.classList.add("active-drag");
    e.preventDefault();
  });

  window.addEventListener("mousemove", (e) => {
    if (!isDragging) return;
    const vidRect = mainVideo.getBoundingClientRect();
    if (!vidRect.width || !vidRect.height) return;

    const relX = Math.max(0, Math.min(vidRect.width, e.clientX - vidRect.left));
    const relY = Math.max(0, Math.min(vidRect.height, e.clientY - vidRect.top));

    // Convert to the reference canvas
    let refX = (relX / vidRect.width) * RW;
    let refY = (relY / vidRect.height) * RH;
    if (stageSafe) {
      // Pointer is on the shrunk picture: convert back to the full-frame coordinates the style uses.
      const g = safeGeometry(stageSafe);
      refX = (refX - g.x0) / g.s;
      refY = (refY - g.y0) / g.s;
    }
    refX = Math.round(Math.max(0, Math.min(RW, refX)));
    refY = Math.round(Math.max(0, Math.min(RH, refY)));

    styleState.pos_x = refX;
    styleState.pos_y = refY;
    syncPositionControls();

    updateOverlay();
  });

  window.addEventListener("mouseup", () => {
    if (isDragging) {
      isDragging = false;
      subOverlay.classList.remove("active-drag");
    }
  });
}

function setupEventListeners() {
  songSelect.addEventListener("change", (e) => selectSong(e.target.value));

  mainVideo.addEventListener("timeupdate", () => {
    if (!mainVideo.duration) return;
    timeDisplay.textContent = `${formatTime(mainVideo.currentTime)} / ${formatTime(mainVideo.duration)}`;
    timelineSlider.value = (mainVideo.currentTime / mainVideo.duration) * 100;
    updateOverlay();
  });

  timelineSlider.addEventListener("input", (e) => {
    if (mainVideo.duration) {
      mainVideo.currentTime = (e.target.value / 100) * mainVideo.duration;
      updateOverlay();
    }
  });
  // A new frame makes the FX picture stale: drop it, and re-render it when auto-refresh is on.
  mainVideo.addEventListener("loadeddata", scheduleFxFrame);
  mainVideo.addEventListener("seeked", () => {
    hideStageFx();
    scheduleFxFrame();
  });

  // Typography inputs
  fontInput.addEventListener("input", (e) => {
    styleState.font_name = e.target.value || "Helvetica";
    updateOverlay();
  });

  fontSize.addEventListener("input", (e) => {
    styleState.font_size = parseInt(e.target.value, 10);
    fontSizeVal.textContent = e.target.value;
    updateOverlay();
  });

  boxWidth.addEventListener("input", (e) => {
    styleState.box_width = parseInt(e.target.value, 10);
    boxWidthVal.textContent = e.target.value;
    updateOverlay();
  });

  fontBold.addEventListener("change", (e) => {
    styleState.bold = e.target.checked;
    updateOverlay();
  });

  fontItalic.addEventListener("change", (e) => {
    styleState.italic = e.target.checked;
    updateOverlay();
  });

  fontLowercase.addEventListener("change", (e) => {
    styleState.lowercase = e.target.checked;
    updateOverlay(); // the line editor shows raw text, so it needs no re-render (that stole the caret)
  });

  letterSpacing.addEventListener("input", (e) => {
    styleState.letter_spacing = parseInt(e.target.value, 10) || 0;
    updateOverlay();
  });

  // Colors & Opacity
  primaryColor.addEventListener("input", (e) => {
    styleState.primary_color = e.target.value;
    updateOverlay();
  });

  secondaryColor.addEventListener("input", (e) => {
    styleState.secondary_color = e.target.value;
    updateOverlay();
  });

  outlineColor.addEventListener("input", (e) => {
    styleState.outline_color = e.target.value;
    updateOverlay();
  });

  textOpacity.addEventListener("input", (e) => {
    styleState.text_opacity = parseInt(e.target.value, 10) / 100.0;
    textOpacityVal.textContent = e.target.value;
    updateOverlay();
  });

  outlineWidth.addEventListener("input", (e) => {
    styleState.outline = parseFloat(e.target.value);
    outlineVal.textContent = e.target.value;
    updateOverlay();
  });

  shadowDepth.addEventListener("input", (e) => {
    styleState.shadow = parseFloat(e.target.value);
    shadowVal.textContent = e.target.value;
    updateOverlay();
  });

  blurAmount.addEventListener("input", (e) => {
    styleState.blur = parseFloat(e.target.value);
    blurVal.textContent = e.target.value;
    updateOverlay();
  });

  // Alignment buttons
  document.querySelectorAll(".btn-align").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".btn-align").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      styleState.alignment = parseInt(btn.dataset.align, 10);
      styleState.pos_x = null;
      styleState.pos_y = null;
      syncPositionControls();
      updateOverlay();
    });
  });

  marginV.addEventListener("input", (e) => {
    styleState.margin_v = parseInt(e.target.value, 10);
    styleState.pos_x = null;
    styleState.pos_y = null;
    syncPositionControls();
    updateOverlay();
  });

  posX.addEventListener("input", (e) => {
    seedCustomPosition();
    styleState.pos_x = parseInt(e.target.value, 10);
    syncPositionControls();
    updateOverlay();
  });

  posY.addEventListener("input", (e) => {
    seedCustomPosition();
    styleState.pos_y = parseInt(e.target.value, 10);
    syncPositionControls();
    updateOverlay();
  });

  // Global subtitle offset
  timeOffset.addEventListener("input", (e) => setTimeOffset(e.target.value));
  offsetMinus.addEventListener("click", () => setTimeOffset(lyricOffset() - 0.1));
  offsetPlus.addEventListener("click", () => setTimeOffset(lyricOffset() + 0.1));
  offsetReset.addEventListener("click", () => setTimeOffset(0));

  // Motion
  fadeIn.addEventListener("input", (e) => {
    styleState.fade_in_ms = parseInt(e.target.value, 10);
    fadeInVal.textContent = e.target.value;
  });

  fadeOut.addEventListener("input", (e) => {
    styleState.fade_out_ms = parseInt(e.target.value, 10);
    fadeOutVal.textContent = e.target.value;
  });

  opacityTrailing.addEventListener("change", (e) => {
    styleState.opacity_trailing = e.target.checked;
  });

  karaokeToggle.addEventListener("change", (e) => {
    styleState.karaoke = e.target.checked;
    updateOverlay();
  });

  karaokeTag.addEventListener("change", (e) => {
    styleState.karaoke_tag = e.target.value;
  });

  // Aesthetic Toggles
  lofiMasterToggle.addEventListener("change", (e) => {
    aestheticState.enabled = e.target.checked;
    scheduleFxFrame();
  });

  btnFxFrame.addEventListener("click", renderFxFrame);
  btnFxClip.addEventListener("click", renderFxClip);
  btnFxOriginal.addEventListener("click", hideStageFx);
  btnFxResetAll.addEventListener("click", () => {
    if (!fxSchema) return;
    const enabled = aestheticState.enabled;
    aestheticState = { ...fxSchema.defaults, enabled };
    syncFxControls();
    scheduleFxFrame();
  });

  // Presets load/save
  presetSelect.addEventListener("change", (e) => {
    const p = presets[e.target.value];
    updatePresetButtons();
    if (!p) return;
    if (p.format && p.format !== FORMAT.id && p.style) {
      const label = (formats.find((f) => f.id === p.format) || { label: p.format }).label;
      if (!confirm(`This preset's caption layout was made for ${label}, but you are editing ${FORMAT.label}. Apply it anyway?`)) return;
    }
    // A preset holds a caption style, FX settings, or both; apply whichever it has.
    if (p.style) applyStyle(p.style);
    if (p.aesthetics) applyAesthetics(p.aesthetics);
  });

  btnSavePreset.addEventListener("click", async () => {
    const current = presets[presetSelect.value];
    // Defaulting to the selected user preset's name makes "Save As" double as "update this preset".
    const suggestion = current && !current.builtin ? presetSelect.value : "My Custom Style";
    const name = (prompt("Name this preset (saves caption style + FX settings):", suggestion) || "").trim();
    if (!name) return;
    if (presets[name]?.builtin) {
      return alert(`"${name}" is a built-in preset and can't be changed. Pick another name.`);
    }
    if (presets[name] && !confirm(`A preset named "${name}" already exists. Replace it with the current settings?`)) {
      return;
    }
    const ok = await presetRequest(`/api/presets/${encodeURIComponent(name)}`, "POST", {
      style: Object.fromEntries(Object.entries(styleState).filter(([k]) => k !== "time_offset")),
      aesthetics: aestheticState,
      format: FORMAT.id,
    });
    if (ok) await loadPresets(name);
  });

  btnRenamePreset.addEventListener("click", async () => {
    const old = presetSelect.value;
    if (!presets[old] || presets[old].builtin) return;
    const name = (prompt(`Rename "${old}" to:`, old) || "").trim();
    if (!name || name === old) return;
    if (await presetRequest(`/api/presets/${encodeURIComponent(old)}/rename`, "POST", { new_name: name })) {
      await loadPresets(name);
    }
  });

  btnDeletePreset.addEventListener("click", async () => {
    const name = presetSelect.value;
    if (!presets[name] || presets[name].builtin) return;
    if (!confirm(`Delete the preset "${name}"? This can't be undone.`)) return;
    if (await presetRequest(`/api/presets/${encodeURIComponent(name)}`, "DELETE")) {
      await loadPresets(Object.keys(presets).find((n) => n !== name));
    }
  });

  // Job Triggers
  btnRealign.addEventListener("click", async () => {
    if (!currentSong) return alert("Select a song first.");
    if (
      !confirm(
        `Run Whisper for "${currentSong}"?\n\n` +
          "With lyrics it aligns them to the sound; without lyrics it listens and writes them. " +
          "This replaces the current line timings, including any manual edits " +
          "(the original alignment is kept once as a .bak file next to the lyrics .json)."
      )
    ) {
      return;
    }
    dirtySong = null; // discard unsaved edits; they would be overwritten anyway
    clearTimeout(saveTimer);
    startJob("/api/align", { song_name: currentSong, format: FORMAT.id, video: currentVideo || undefined,
      language: document.getElementById("alignLanguage")?.value || "es" }, "Whisper Alignment", (job) => {
      if (job.song_name === currentSong) selectSong(currentSong);
    });
  });

  btnPreview10s.addEventListener("click", async () => {
    if (!currentSong) return alert("Select a song first.");
    if (!(await flushTimings())) return alert("Lyric edits could not be saved; fix the error first.");
    const startSec = pickPreviewStart();
    if (
      timings.length &&
      !windowHasLyrics(startSec, PREVIEW_SECONDS) &&
      !confirm(
        `No lyric lines between ${formatTime(startSec)} and ${formatTime(startSec + PREVIEW_SECONDS)}, ` +
          "so the preview will have no captions. Render anyway?"
      )
    ) {
      return;
    }
    startJob(
      "/api/preview",
      {
        song_name: currentSong,
        format: FORMAT.id,
        video: currentVideo || undefined,
        style: styleState,
        aesthetics: aestheticState,
        apply_lofi: aestheticState.enabled,
        safe_area: safePayload(),
        start_sec: startSec,
        duration_sec: PREVIEW_SECONDS,
      },
      "10-Second Lo-Fi Preview",
      (job) => {
        if (job.output_url && job.song_name === currentSong) {
          // Show the result in its own player; mainVideo stays on the source so the
          // timeline, line list and the next preview's start time remain song-relative.
          previewVideo.src = job.output_url;
          previewPanel.hidden = false;
          previewVideo.play().catch(() => {});
        }
      }
    );
  });


  btnRenderFull.addEventListener("click", async () => {
    if (!currentSong) return alert("Select a song first.");
    if (!confirm(`Render full Lo-Fi video for "${currentSong}" with audio-reactive effects?`)) return;
    if (!(await flushTimings())) return alert("Lyric edits could not be saved; fix the error first.");
    startJob(
      "/api/render",
      {
        song_name: currentSong,
        format: FORMAT.id,
        video: currentVideo || undefined,
        style: styleState,
        aesthetics: aestheticState,
        lofi_mode: true,
        safe_area: safePayload(),
      },
      "Full Lo-Fi Emo-Trap Render",
      null
    );
  });

  btnRenderClean.addEventListener("click", async () => {
    if (!currentSong) return alert("Select a song first.");
    if (!confirm(`Render clean (fast) video for "${currentSong}"?`)) return;
    if (!(await flushTimings())) return alert("Lyric edits could not be saved; fix the error first.");
    startJob(
      "/api/render",
      {
        song_name: currentSong,
        format: FORMAT.id,
        video: currentVideo || undefined,
        style: styleState,
        lofi_mode: false,
        safe_area: safePayload(),
      },
      "Full Clean Video Render",
      null
    );
  });

}

function applyStyle(st) {
  // The offset belongs to the song, not to a look: presets must not overwrite it.
  const { time_offset: _ignored, ...look } = st || {};
  Object.assign(styleState, look);
  fontInput.value = styleState.font_name || "Helvetica";
  fontSize.value = styleState.font_size;
  fontSizeVal.textContent = styleState.font_size;
  boxWidth.value = styleState.box_width || 680;
  boxWidthVal.textContent = styleState.box_width || 680;
  fontBold.checked = styleState.bold;
  fontItalic.checked = styleState.italic;
  fontLowercase.checked = styleState.lowercase !== false;
  letterSpacing.value = styleState.letter_spacing || 0;
  primaryColor.value = styleState.primary_color;
  secondaryColor.value = styleState.secondary_color;
  outlineColor.value = styleState.outline_color;
  textOpacity.value = Math.round((styleState.text_opacity !== undefined ? styleState.text_opacity : 0.88) * 100);
  textOpacityVal.textContent = textOpacity.value;
  outlineWidth.value = styleState.outline;
  outlineVal.textContent = styleState.outline;
  shadowDepth.value = styleState.shadow;
  shadowVal.textContent = styleState.shadow;
  marginV.value = styleState.margin_v;
  marginVVal.textContent = styleState.margin_v;
  fadeIn.value = styleState.fade_in_ms;
  fadeInVal.textContent = styleState.fade_in_ms;
  fadeOut.value = styleState.fade_out_ms;
  fadeOutVal.textContent = styleState.fade_out_ms;
  opacityTrailing.checked = styleState.opacity_trailing !== false;
  blurAmount.value = styleState.blur || 0;
  blurVal.textContent = styleState.blur || 0;
  karaokeToggle.checked = styleState.karaoke;
  karaokeTag.value = styleState.karaoke_tag || "kf";
  setTimeOffset(styleState.time_offset, { persist: false });
  syncPositionControls();
  updateOverlay();
}

// Every render / preview / alignment gets its own row in the job list with its own progress and Cancel, so several
// can run at once (the server runs two) and none disappears when another starts or the song changes.
const JOB_LABEL = { align: "Whisper alignment", preview: "10-second preview", render: "Render" };
const trackedJobs = new Map(); // job id -> { row, timer, key }

function addJobRow(jobId, title) {
  const row = document.createElement("div");
  row.className = "job-card";
  row.innerHTML =
    '<div class="job-card-header"><span class="job-title"></span><span>' +
    '<button class="btn-tiny btn-danger" type="button">Cancel</button></span></div>' +
    '<div class="progress-bar-container"><div class="progress-bar-fill" style="width: 5%;"></div></div>' +
    '<p class="job-message">Queued...</p><div class="job-links"></div>';
  row.querySelector(".job-title").textContent = title;
  const cancel = row.querySelector("button");
  cancel.addEventListener("click", () => fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }).catch(() => {}));
  jobCard.append(row);
  jobCard.style.display = "block";
  return {
    row,
    cancel,
    bar: row.querySelector(".progress-bar-fill"),
    msg: row.querySelector(".job-message"),
    links: row.querySelector(".job-links"),
  };
}

function finishJobRow(ui, text, bad) {
  ui.msg.textContent = text;
  ui.msg.style.color = bad ? "var(--accent-danger)" : "";
  ui.cancel.textContent = "✕";
  ui.cancel.title = "Remove this line";
  ui.cancel.replaceWith(ui.cancel.cloneNode(true)); // drop the cancel handler
  ui.row.querySelector("button").addEventListener("click", () => {
    ui.row.remove();
    if (!jobCard.children.length) jobCard.style.display = "none";
  });
}

function trackJob(jobId, title, onComplete, key) {
  if (trackedJobs.has(jobId)) return;
  const ui = addJobRow(jobId, title);
  const entry = { ui, key };
  trackedJobs.set(jobId, entry);
  let failedPolls = 0;
  let polling = false;
  const stop = () => { clearInterval(entry.timer); trackedJobs.delete(jobId); };
  entry.timer = setInterval(async () => {
    if (polling) return; // don't overlap requests
    polling = true;
    try {
      const res = await fetch(`/api/jobs/${jobId}`);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      failedPolls = 0;
      const job = await res.json();
      ui.bar.style.width = `${Math.min(100, Math.max(5, job.progress))}%`;
      ui.msg.textContent = job.message;
      if (job.status === "completed") {
        stop();
        document.dispatchEvent(new CustomEvent("ct:exports")); // a new render: Snippets can cut from it
        finishJobRow(ui, "Done!");
        ui.bar.style.width = "100%";
        if (job.output_url) {
          const link = document.createElement("a");
          link.href = job.output_url;
          link.target = "_blank";
          link.textContent = job.type === "preview" ? "Play" : "Download video";
          ui.links.append(link);
        }
        if (onComplete) onComplete(job);
      } else if (job.status === "failed" || job.status === "cancelled") {
        stop();
        finishJobRow(ui, job.error || "Job stopped.", true);
      }
    } catch (err) {
      // Server restarted / job id lost: give up instead of polling forever.
      if (++failedPolls >= 5) {
        stop();
        finishJobRow(ui, `Lost contact with the job (${err.message}).`, true);
      }
    } finally {
      polling = false;
    }
  }, 800);
}

async function startJob(url, payload, title, onComplete) {
  const key = `${url}|${payload.song_name}|${payload.video || ""}|${payload.lofi_mode}`;
  if ([...trackedJobs.values()].some((e) => e.key === key)) {
    return alert("That is already running; its progress is in the list on the right.");
  }
  try {
    const res = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Failed to start job");
    trackJob(data.job_id, `${title} · ${payload.song_name}${payload.video ? ` (${payload.video})` : ""}`, onComplete, key);
  } catch (err) {
    alert(`Error: ${err.message}`);
  }
}

// a reloaded page picks the jobs the server is still running back up
async function restoreJobs() {
  try {
    const { jobs } = await (await fetch("/api/jobs")).json();
    jobs.forEach((j) => trackJob(j.id, `${JOB_LABEL[j.type] || j.type} · ${j.song_name}`, null, null));
  } catch (_) { /* nothing to restore */ }
}
restoreJobs();

function formatTime(seconds) {
  if (isNaN(seconds) || seconds === null) return "00:00";
  const m = Math.floor(seconds / 60);
  const s = Math.floor(seconds % 60);
  return `${m < 10 ? "0" : ""}${m}:${s < 10 ? "0" : ""}${s}`;
}

function escapeHtml(str) {
  return (str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}
