// Songs tab, "Fades around the logo cards (this song)": the reverse swell the song comes in on and the low-pass
// sweep it leaves through. Values live in song.json ("sound") and start from the song's tempo (routes_brand.py).
(() => {
  const { $, api } = Ct;
  const els = {
    sec: $("songsSecSound"), note: $("fxNote"),
    swell: $("fxSwell"), swellSrc: $("fxSwellSrc"), swellRev: $("fxSwellRev"), swellDel: $("fxSwellDel"), swellLvl: $("fxSwellLvl"),
    sweep: $("fxSweep"), outSec: $("fxOutSec"), from: $("fxFrom"), to: $("fxTo"), outRev: $("fxOutRev"), outDel: $("fxOutDel"),
    song: $("btnFxSong"), defaults: $("btnFxDefaults"),
  };
  if (!els.sec) return;
  // slider -> [setting key, label element, decimals]
  const SLIDERS = [
    [els.swell, "swell_seconds", "fxSwellVal", 1], [els.swellSrc, "swell_source", "fxSwellSrcVal", 1],
    [els.swellRev, "swell_reverb", "fxSwellRevVal", 0], [els.swellDel, "swell_delay", "fxSwellDelVal", 0],
    [els.swellLvl, "swell_level_db", "fxSwellLvlVal", 0], [els.outSec, "outro_seconds", "fxOutSecVal", 1],
    [els.outRev, "outro_reverb", "fxOutRevVal", 0], [els.outDel, "outro_delay", "fxOutDelVal", 0],
  ];
  const q = encodeURIComponent;
  const name = () => (typeof currentSong !== "undefined" ? currentSong : null);
  let timer = null;
  let loadedFor = null;

  const label = (id, v, d) => { $(id).textContent = Number(v).toFixed(d); };
  const setSelect = (select, value) => {
    const v = String(Math.round(Number(value)));
    if (![...select.options].some((o) => o.value === v)) select.add(new Option(`${v} Hz`, v));
    select.value = v;
  };

  function show(state) {
    const v = state.values;
    SLIDERS.forEach(([input, key, id, d]) => { input.value = v[key]; label(id, v[key], d); });
    els.sweep.checked = v.outro_sweep;
    setSelect(els.from, v.outro_from_hz);
    setSelect(els.to, v.outro_to_hz);
    const own = Object.keys(state.own || {}).length;
    els.note.textContent = (state.bpm ? `Song tempo ${state.bpm} BPM: the swell (3.6 s, rounded to whole beats) and the end card (six beats) start from it. ` : "")
      + (own ? "These are this song's own values." : "No values of its own yet: the project defaults apply.");
  }

  function collect() {
    const values = { outro_sweep: els.sweep.checked, outro_from_hz: Number(els.from.value), outro_to_hz: Number(els.to.value) };
    SLIDERS.forEach(([input, key]) => { values[key] = Number(input.value); });
    return values;
  }

  async function load() {
    const song = name();
    els.sec.hidden = !song;
    if (!song) return;
    loadedFor = song;
    try {
      const state = await api(`/api/library/songs/${q(song)}/sound`);
      if (loadedFor === song) show(state);
    } catch (e) {
      els.note.textContent = `Could not read this song's fades: ${e.message}`;
    }
  }

  async function save() {
    const song = name();
    if (!song) return;
    try {
      show(await api(`/api/library/songs/${q(song)}/sound`, { method: "PUT", body: { values: collect() } }));
    } catch (e) {
      els.note.textContent = e.message;
    }
  }
  const saveSoon = () => { clearTimeout(timer); timer = setTimeout(save, 400); };

  async function reset(mode) {
    const song = name();
    if (!song) return;
    clearTimeout(timer);
    show(await api(`/api/library/songs/${q(song)}/sound/reset`, { method: "POST", body: { mode } }));
  }

  SLIDERS.forEach(([input, , id, d]) => {
    input.addEventListener("input", () => label(id, input.value, d));
    input.addEventListener("change", saveSoon);
  });
  [els.sweep, els.from, els.to].forEach((c) => c.addEventListener("change", saveSoon));
  els.song.addEventListener("click", () => reset("song"));
  els.defaults.addEventListener("click", () => reset("defaults"));
  document.addEventListener("ct:tab", (e) => { if (e.detail === "songs") load(); });
  document.addEventListener("ct:song", () => { if (window.ctActiveTab === "songs") load(); });
  document.addEventListener("ct:analysis", () => { if (window.ctActiveTab === "songs") load(); });
  if (window.ctActiveTab === "songs") load();
})();
