// Producer tag & logo card (Songs tab): one tag for every song, repitched to each song's key.
// Also exposes window.CtBrand.info(song) for the Edit tab.
(() => {
  const { $ } = Ct;
  const els = {
    logo: $("brandLogo"), drop: $("brandDrop"), pick: $("btnBrandPick"), file: $("brandFile"),
    tag: $("brandTag"), name: $("brandTagName"), player: $("brandPlayer"), songNote: $("brandSongNote"), note2: $("brandNote2"),
    original: $("btnBrandOriginal"), forSong: $("btnBrandSong"), remove: $("btnBrandRemove"),
    repitch: $("brandRepitch"), closest: $("brandClosest"), tagNote: $("brandNote"), auto: $("brandAuto"),
    level: $("brandLevel"), levelVal: $("brandLevelVal"), levelLabel: $("brandLevelLabel"),
    reverb: $("brandReverb"), reverbVal: $("brandReverbVal"), tone: $("brandTone"),
    fade: $("brandFade"), fadeVal: $("brandFadeVal"), place: $("brandPlace"),
    bpm: $("brandBpm"), match: $("brandMatch"), fx: $("brandFx"), fxSec: $("brandFxSec"), fxSecVal: $("brandFxSecVal"),
    fadeIn: $("brandFadeIn"), fadeInVal: $("brandFadeInVal"), blend: $("brandBlend"), blendVal: $("brandBlendVal"),
    fx2: $("btnBrandFx"), strip: $("brandStrip"), sel: $("brandStripSel"), head: $("brandStripHead"),
    trimStart: $("brandTrimStart"), trimEnd: $("brandTrimEnd"), btnSel: $("btnBrandSel"), trimReset: $("btnBrandTrimReset"),
    delay: $("brandDelay"), delayVal: $("brandDelayVal"), swell: $("brandSwell"), swellVal: $("brandSwellVal"),
    sweep: $("brandSweep"), songRev: $("brandSongRev"), songRevVal: $("brandSongRevVal"), songDelay: $("brandSongDelay"),
    songDelayVal: $("brandSongDelayVal"),
    cardVideo: $("brandCardVideo"), cardStart: $("btnBrandCardStart"), cardEnd: $("btnBrandCardEnd"),
  };
  const CHIPS = { start_in: $("brandStartIn"), start_out: $("brandStartOut"), end_in: $("brandEndIn"), end_out: $("brandEndOut") };
  const fxChosen = { start_in: new Set(), start_out: new Set(), end_in: new Set(), end_out: new Set() };
  const song = () => (typeof currentSong !== "undefined" ? currentSong : null);
  const q = encodeURIComponent;
  let data = null;
  let saveTimer = null;
  let dirty = false;
  let trim = [0, 0]; // [start, end] kept from the recording; end = full length when the tag is not cut at the end
  let strip = null;
  let showingOriginal = false;
  const full = () => data?.tag?.seconds || 0;

  const info = (name) => Ct.api(`/api/brand${name ? `?song=${q(name)}` : ""}`);
  window.CtBrand = { info };

  const keyText = (d) => {
    const s = d.song;
    if (!s) return "";
    if (!s.key) return "This song has no master yet, so the tag is used as it is.";
    const move = s.shift ? `up ${s.shift} semitone${s.shift === 1 ? "" : "s"}` : "unchanged";
    const tempo = s.bpm && data.settings.match_tempo
      ? (Math.abs(s.speed - 1) > 0.005 ? ` Tempo: song ${s.bpm} BPM, so the tag plays ${s.speed > 1 ? "faster" : "slower"} (×${s.speed.toFixed(2)}).` : ` Tempo: song ${s.bpm} BPM, the tag already fits.`)
      : "";
    return `${s.key} → the tag sounds on ${s.target} (${move}).${tempo}`;
  };

  async function renderChips() {
    const settings = data.settings;
    els.fxSec.value = settings.fx_seconds;
    els.fxSecVal.textContent = Number(settings.fx_seconds).toFixed(1);
    const list = await Ct.transitions().catch(() => []);
    Object.entries(CHIPS).forEach(([key, row]) => {
      fxChosen[key] = new Set(settings[key] || []);
      Ct.chips(row, list, fxChosen[key], saveSoon);
    });
  }

  function render() {
    const d = data;
    els.fx.hidden = !(d.logo || d.tag);
    renderChips();
    els.logo.textContent = d.logo ? `Logo card: ${d.logo} (the same picture as the Snippets end card).` : "No logo picture found, so no logo card is added.";
    els.tag.hidden = !d.tag;
    els.cardStart.disabled = !(d.logo || d.tag);
    els.cardEnd.disabled = !(d.logo || d.tag);
    els.drop.firstChild.textContent = d.tag ? "Replace the tag: drop a file here, " : "Drop the producer tag here (audio), ";
    if (!d.tag) { els.note2.textContent = "Without a tag only the logo cards are added to an edit."; return; }
    els.name.textContent = `${d.tag.name} · ${d.tag.seconds.toFixed(1)} s`;
    const s = d.settings;
    els.repitch.checked = s.repitch;
    els.closest.checked = s.closest;
    els.tagNote.replaceChildren(...d.notes.map((n) => new Option(n, n)));
    els.tagNote.value = s.tag_note;
    els.auto.checked = s.auto_level;
    els.level.value = s.level_db;
    els.levelVal.textContent = Number(s.level_db).toFixed(1);
    els.levelLabel.textContent = s.auto_level ? "Level vs the music" : "Gain";
    els.reverb.value = s.reverb;
    els.reverbVal.textContent = Math.round(s.reverb);
    els.delay.value = s.delay;
    els.delayVal.textContent = Math.round(s.delay);
    els.swell.value = s.swell_seconds;
    els.swellVal.textContent = Number(s.swell_seconds).toFixed(1);
    els.sweep.checked = s.outro_sweep;
    els.songRev.value = s.song_reverb;
    els.songRevVal.textContent = Math.round(s.song_reverb);
    els.songDelay.value = s.song_delay;
    els.songDelayVal.textContent = Math.round(s.song_delay);
    const hz = String(Math.round(s.tone_hz));
    if (![...els.tone.options].some((o) => o.value === hz)) els.tone.add(new Option(`${hz} Hz`, hz));
    els.tone.value = hz;
    els.fade.value = s.fade_out;
    els.fadeVal.textContent = Number(s.fade_out).toFixed(1);
    els.fadeIn.value = s.fade_in;
    els.fadeInVal.textContent = Number(s.fade_in).toFixed(2);
    els.blend.value = s.blend_seconds;
    els.blendVal.textContent = Number(s.blend_seconds).toFixed(1);
    els.place.value = s.placement;
    trim = [s.trim_start || 0, s.trim_end > 0 ? s.trim_end : d.tag.seconds];
    drawTrim();
    if (!showingOriginal && !els.player.src) loadOriginal();
    els.bpm.value = s.tag_bpm;
    els.match.checked = s.match_tempo;
    els.forSong.disabled = !song();
    els.songNote.textContent = keyText(d);
    els.note2.textContent = "Every edit gets the logo at the start and end and this tag, unless you switch them off in the Edit tab.";
  }

  function drawTrim() {
    els.trimStart.value = RangeStrip.fmt(trim[0]);
    els.trimEnd.value = RangeStrip.fmt(trim[1]);
    strip?.draw();
  }
  function setTrim(s, e) {
    trim = [Math.max(0, s), Math.min(full(), e)];
    drawTrim();
    saveSoon();
  }
  function loadOriginal() {
    els.player.src = `/api/brand/tag-audio?_=${Date.now()}`;
    showingOriginal = true;
    els.head.hidden = false;
  }

  async function load() {
    try {
      data = await info(song());
      render();
    } catch (e) {
      els.logo.textContent = `Could not read the tag: ${e.message}`;
    }
  }

  function settings() {
    return {
      trim_start: trim[0] > 0.005 ? trim[0] : 0, trim_end: trim[1] < full() - 0.005 ? trim[1] : 0,
      repitch: els.repitch.checked, closest: els.closest.checked, tag_note: els.tagNote.value,
      auto_level: els.auto.checked, level_db: Number(els.level.value), reverb: Number(els.reverb.value), delay: Number(els.delay.value),
      swell_seconds: Number(els.swell.value), outro_sweep: els.sweep.checked,
      song_reverb: Number(els.songRev.value), song_delay: Number(els.songDelay.value),
      tone_hz: Number(els.tone.value), fade_out: Number(els.fade.value), fade_in: Number(els.fadeIn.value), blend_seconds: Number(els.blend.value), placement: els.place.value,
      tag_bpm: Number(els.bpm.value) || 140, match_tempo: els.match.checked, fx_seconds: Number(els.fxSec.value),
      start_in: [...fxChosen.start_in], start_out: [...fxChosen.start_out], end_in: [...fxChosen.end_in], end_out: [...fxChosen.end_out],
    };
  }
  async function saveNow() {
    clearTimeout(saveTimer);
    if (!dirty) return;
    dirty = false;
    const r = await fetch("/api/brand/settings", {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ settings: settings(), song: song() }),
    });
    if (r.ok) { data = await r.json(); render(); }
  }
  function saveSoon() {
    dirty = true;
    clearTimeout(saveTimer);
    saveTimer = setTimeout(saveNow, 400);
  }

  async function upload(file) {
    if (!file) return;
    els.note2.textContent = `Uploading ${file.name}...`;
    const r = await fetch(`/api/brand/tag?filename=${q(file.name)}`, { method: "PUT", body: file });
    if (!r.ok) { els.note2.textContent = (await r.json().catch(() => ({}))).detail || `Upload failed (${r.status})`; return; }
    els.player.removeAttribute("src"); // a new recording: forget the old one
    showingOriginal = false;
    data = await info(song());
    render();
    document.dispatchEvent(new CustomEvent("ct:brand"));
  }

  async function play(url) {
    await saveNow(); // listen to what is set now, not to what was saved a moment ago
    showingOriginal = false;
    els.head.hidden = true;
    els.player.src = `${url}${url.includes("?") ? "&" : "?"}_=${Date.now()}`;
    els.player.play().catch(() => {});
  }
  // the Edit tab plays the song's version too
  window.CtBrand.playForSong = (name) => {
    els.player.src = `/api/brand/tag-audio?song=${q(name)}&processed=true&_=${Date.now()}`;
    els.player.play().catch(() => {});
  };

  function setup() {
    if (!els.drop) return;
    els.pick.addEventListener("click", () => els.file.click());
    els.file.addEventListener("change", () => { upload(els.file.files[0]); els.file.value = ""; });
    ["dragover", "dragenter"].forEach((ev) => els.drop.addEventListener(ev, (e) => { e.preventDefault(); els.drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => els.drop.addEventListener(ev, () => els.drop.classList.remove("over")));
    els.drop.addEventListener("drop", (e) => { e.preventDefault(); upload(e.dataTransfer.files[0]); });
    els.original.addEventListener("click", () => { loadOriginal(); els.player.play().catch(() => {}); });
    els.fx2.addEventListener("click", () => play("/api/brand/tag-audio?processed=true"));
    strip = RangeStrip.create({
      strip: els.strip, sel: els.sel, head: els.head, video: els.player, duration: full, range: () => trim,
      setRange: setTrim, onDragStart: () => { if (!showingOriginal) loadOriginal(); }, minLen: 0.1,
    });
    els.player.addEventListener("timeupdate", () => strip.draw());
    RangeStrip.player({ video: els.player, range: () => trim, loop: () => false, button: els.btnSel });
    els.btnSel.addEventListener("click", () => { if (!showingOriginal) loadOriginal(); }, true);
    const typed = () => {
      const s = RangeStrip.parseTime(els.trimStart.value);
      const e = RangeStrip.parseTime(els.trimEnd.value);
      if (Number.isFinite(s) && Number.isFinite(e) && e > s + 0.05 && s >= 0 && e <= full() + 0.01) setTrim(s, e);
      else drawTrim();
    };
    els.trimStart.addEventListener("change", typed);
    els.trimEnd.addEventListener("change", typed);
    els.trimReset.addEventListener("click", () => setTrim(0, full()));
    els.forSong.addEventListener("click", () => song() && play(`/api/brand/tag-audio?song=${q(song())}&processed=true`));
    els.remove.addEventListener("click", async () => {
      if (!confirm("Remove the producer tag? (It goes to the trash.)")) return;
      await fetch("/api/brand/tag", { method: "DELETE" });
      els.player.removeAttribute("src");
      showingOriginal = false;
      await load();
      document.dispatchEvent(new CustomEvent("ct:brand"));
    });
    [els.repitch, els.closest, els.tagNote, els.auto, els.tone, els.place, els.bpm, els.match].forEach((c) => c.addEventListener("change", saveSoon));
    els.fxSec.addEventListener("input", () => { els.fxSecVal.textContent = Number(els.fxSec.value).toFixed(1); });
    els.fxSec.addEventListener("change", saveSoon);
    const showCard = async (which, button) => {
      const label = button.textContent;
      button.disabled = true;
      button.textContent = "Rendering...";
      try {
        await new Promise((r) => setTimeout(r, 450)); // let a pending settings save land first
        els.cardVideo.hidden = false;
        els.cardVideo.src = `/api/brand/card-preview?which=${which}${song() ? `&song=${q(song())}` : ""}&_=${Date.now()}`;
        await els.cardVideo.play().catch(() => {});
      } finally {
        button.disabled = false;
        button.textContent = label;
      }
    };
    els.cardStart.addEventListener("click", () => showCard("start", els.cardStart));
    els.cardEnd.addEventListener("click", () => showCard("end", els.cardEnd));
    [els.delay, els.swell, els.songRev, els.songDelay].forEach((c) => c.addEventListener("input", () => {
      els.delayVal.textContent = els.delay.value;
      els.swellVal.textContent = Number(els.swell.value).toFixed(1);
      els.songRevVal.textContent = els.songRev.value;
      els.songDelayVal.textContent = els.songDelay.value;
    }));
    [els.delay, els.swell, els.songRev, els.songDelay].forEach((c) => c.addEventListener("change", saveSoon));
    els.sweep.addEventListener("change", saveSoon);
    [els.level, els.reverb, els.fade, els.fadeIn, els.blend].forEach((c) => c.addEventListener("input", () => {
      els.fadeInVal.textContent = Number(els.fadeIn.value).toFixed(2);
      els.blendVal.textContent = Number(els.blend.value).toFixed(1);
      els.levelVal.textContent = Number(els.level.value).toFixed(1);
      els.reverbVal.textContent = els.reverb.value;
      els.fadeVal.textContent = Number(els.fade.value).toFixed(1);
    }));
    [els.level, els.reverb, els.fade, els.fadeIn, els.blend].forEach((c) => c.addEventListener("change", saveSoon));
    document.addEventListener("ct:analysis", () => { if (window.ctActiveTab === "songs") load(); });
    document.addEventListener("ct:tab", (e) => { if (e.detail === "songs") load(); else els.player.pause(); });
    document.addEventListener("ct:song", () => { if (window.ctActiveTab === "songs") load(); });
    if (window.ctActiveTab === "songs") load();
  }
  document.addEventListener("DOMContentLoaded", setup);
})();
