// Shared time-range controls: the clickable strip with a draggable selection (move it, trim its
// edges), m:ss time parsing, and "play the selection (loop)". Used by the Snippets and Edit tabs.
(() => {
  // times are shown as m:ss.cc; typing "70", "1:10" or "1:10.5" all work
  function fmt(sec) {
    const t = Math.max(0, Number(sec) || 0);
    let m = Math.floor(t / 60);
    let s = (t - m * 60).toFixed(2);
    if (Number(s) >= 60) { m += 1; s = "0.00"; }
    return `${m}:${s.padStart(5, "0")}`;
  }
  function parseTime(text) {
    const parts = String(text).trim().replace(",", ".").split(":");
    if (!parts.length || parts.length > 3) return NaN;
    return parts.reduce((acc, p) => acc * 60 + (p === "" ? 0 : Number(p)), 0);
  }

  /**
   * Wire a strip. Options:
   *   strip, sel, head       elements (the selection holds .snip-handle[data-edge=start|end])
   *   video                  the <video> whose time the strip shows
   *   duration()             total length in seconds
   *   range()                -> [start, end]
   *   setRange(s, e)         called while dragging (update inputs, redraw)
   *   onDragStart()          optional
   *   minLen                 shortest selection (default 0.1 s)
   * Returns { draw() } which positions the selection and the playhead.
   */
  function create(o) {
    const MIN_LEN = o.minLen ?? 0.1;
    function draw() {
      const d = o.duration();
      if (!(d > 0)) return;
      const [s, e] = o.range();
      o.sel.style.left = `${(s / d) * 100}%`;
      o.sel.style.width = `${(Math.max(0, e - s) / d) * 100}%`;
      o.head.style.left = `${(o.video.currentTime / d) * 100}%`;
    }

    o.strip.addEventListener("click", (e) => {
      const d = o.duration();
      if (!d) return;
      const r = o.strip.getBoundingClientRect();
      o.video.currentTime = ((e.clientX - r.left) / r.width) * d;
    });

    // Drag the selection to move it, or its edges to trim it.
    o.sel.addEventListener("click", (e) => e.stopPropagation());
    o.sel.addEventListener("pointerdown", (e) => {
      const d = o.duration();
      if (!d || e.button !== 0) return;
      e.preventDefault();
      e.stopPropagation();
      const mode = e.target.dataset?.edge || "move";
      const x0 = e.clientX;
      const [s0, e0] = o.range();
      const perPx = d / o.strip.getBoundingClientRect().width;
      o.sel.setPointerCapture(e.pointerId);
      o.sel.classList.add("dragging");
      o.onDragStart?.();
      const onMove = (ev) => {
        const dt = (ev.clientX - x0) * perPx;
        let s = s0;
        let en = e0;
        if (mode === "start") s = Math.max(0, Math.min(e0 - MIN_LEN, s0 + dt));
        else if (mode === "end") en = Math.min(d, Math.max(s0 + MIN_LEN, e0 + dt));
        else {
          const shift = Math.max(-s0, Math.min(d - e0, dt));
          s = s0 + shift;
          en = e0 + shift;
        }
        o.setRange(s, en);
        // scrub the picture along the edge being moved
        o.video.currentTime = mode === "end" ? en : s;
      };
      const onUp = () => {
        o.sel.classList.remove("dragging");
        o.sel.removeEventListener("pointermove", onMove);
        o.sel.removeEventListener("pointerup", onUp);
        o.sel.removeEventListener("pointercancel", onUp);
      };
      o.sel.addEventListener("pointermove", onMove);
      o.sel.addEventListener("pointerup", onUp);
      o.sel.addEventListener("pointercancel", onUp);
    });
    return { draw };
  }

  /**
   * "Play selection" with optional looping. Options: video, range() -> [s, e], loop() -> bool,
   * button (label is updated). Watched every frame: timeupdate is too coarse, and right after a seek
   * it can still report the old position and stop playback by mistake.
   */
  function player(o) {
    let playing = false;
    const sync = () => { o.button.textContent = playing && !o.video.paused ? "⏸ Pause" : "▶ Play selection"; };
    const stop = () => { playing = false; o.video.pause(); sync(); };
    const watch = () => {
      if (playing && !o.video.paused && !o.video.seeking) {
        const [s, e] = o.range();
        if (o.video.currentTime >= e - 0.02) {
          if (o.loop()) o.video.currentTime = s;
          else stop();
        }
      }
      requestAnimationFrame(watch);
    };
    requestAnimationFrame(watch);
    o.button.addEventListener("click", () => {
      if (playing && !o.video.paused) { stop(); return; }
      const [s, e] = o.range();
      const t = o.video.currentTime;
      // resume from the playhead when it is inside the selection, otherwise start at the start
      if (!(t >= s && t < e - 0.05)) o.video.currentTime = s;
      playing = true;
      o.video.play().catch(() => {});
    });
    o.video.addEventListener("play", sync);
    o.video.addEventListener("pause", sync);
    o.video.addEventListener("ended", () => {
      if (playing && o.loop()) {
        o.video.currentTime = o.range()[0];
        o.video.play().catch(() => {});
      } else {
        playing = false;
        sync();
      }
    });
    return { stop, sync, isPlaying: () => playing };
  }

  // The beat marks of a timeline: a tall one per bar, a short one per beat (bars only when they would crowd).
  function beats(canvas, times, duration) {
    const w = canvas.clientWidth, h = canvas.clientHeight;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(w * dpr));
    canvas.height = Math.max(1, Math.round(h * dpr));
    const g = canvas.getContext("2d");
    g.clearRect(0, 0, canvas.width, canvas.height);
    if (!(duration > 0) || times.length < 2 || !w) return;
    const dense = (w / times.length) < 3;
    g.fillStyle = "rgba(255,255,255,0.28)";
    times.forEach((b, i) => {
      const bar = i % 4 === 0;
      if (dense && !bar) return;
      const x = Math.round((b / duration) * w * dpr);
      g.fillRect(x, bar ? 0 : canvas.height * 0.55, Math.max(1, dpr), bar ? canvas.height : canvas.height * 0.45);
    });
  }

  // Beat marks fetched from the server: load(url) (null clears); redrawn when the timeline changes size or shows.
  function beatLayer(canvas, duration) {
    let times = [];
    let wanted = null;
    const draw = () => beats(canvas, times, duration());
    new ResizeObserver(draw).observe(canvas);
    async function load(url) {
      wanted = url;
      times = [];
      draw();
      if (!url) return;
      try {
        const found = (await Ct.api(url)).beats || [];
        if (wanted !== url) return;
        times = found;
        draw();
      } catch (_) { /* no beat found: a plain timeline */ }
    }
    return { load, draw };
  }

  window.RangeStrip = { fmt, parseTime, create, player, beats, beatLayer };
})();
