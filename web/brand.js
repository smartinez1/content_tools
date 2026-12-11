// Producer tag & logo card (Songs tab): one tag for every song, repitched to each song's key.
// Also exposes window.CtBrand.info(song) for the Edit tab.
(() => {
  const $ = (id) => document.getElementById(id);
  const els = {
    logo: $("brandLogo"), drop: $("brandDrop"), pick: $("btnBrandPick"), file: $("brandFile"),
    tag: $("brandTag"), name: $("brandTagName"), player: $("brandPlayer"), songNote: $("brandSongNote"), note2: $("brandNote2"),
    original: $("btnBrandOriginal"), forSong: $("btnBrandSong"), remove: $("btnBrandRemove"),
    repitch: $("brandRepitch"), closest: $("brandClosest"), tagNote: $("brandNote"), auto: $("brandAuto"),
    level: $("brandLevel"), levelVal: $("brandLevelVal"), levelLabel: $("brandLevelLabel"),
    reverb: $("brandReverb"), reverbVal: $("brandReverbVal"), tone: $("brandTone"),
    fade: $("brandFade"), fadeVal: $("brandFadeVal"), place: $("brandPlace"),
  };
  const song = () => (typeof currentSong !== "undefined" ? currentSong : null);
  const q = encodeURIComponent;
  let data = null;
  let saveTimer = null;

  async function info(name) {
    const r = await fetch(`/api/brand${name ? `?song=${q(name)}` : ""}`);
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `HTTP ${r.status}`);
    return r.json();
  }
  window.CtBrand = { info };

  const keyText = (d) => {
    const s = d.song;
    if (!s) return "";
    if (!s.key) return "This song has no master yet, so the tag is used as it is.";
    const move = s.shift ? `up ${s.shift} semitone${s.shift === 1 ? "" : "s"}` : "unchanged";
    return `${s.key} → the tag sounds on ${s.target} (${move}).`;
  };

  function render() {
    const d = data;
    els.logo.textContent = d.logo ? `Logo card: ${d.logo} (the same picture as the Snippets end card).` : "No logo picture found, so no logo card is added.";
    els.tag.hidden = !d.tag;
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
    const hz = String(Math.round(s.tone_hz));
    if (![...els.tone.options].some((o) => o.value === hz)) els.tone.add(new Option(`${hz} Hz`, hz));
    els.tone.value = hz;
    els.fade.value = s.fade_out;
    els.fadeVal.textContent = Number(s.fade_out).toFixed(1);
    els.place.value = s.placement;
    els.forSong.disabled = !song();
    els.songNote.textContent = keyText(d);
    els.note2.textContent = "Every edit gets the logo at the start and end and this tag, unless you switch them off in the Edit tab.";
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
      repitch: els.repitch.checked, closest: els.closest.checked, tag_note: els.tagNote.value,
      auto_level: els.auto.checked, level_db: Number(els.level.value), reverb: Number(els.reverb.value),
      tone_hz: Number(els.tone.value), fade_out: Number(els.fade.value), placement: els.place.value,
    };
  }
  function saveSoon() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      const r = await fetch("/api/brand/settings", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ settings: settings(), song: song() }),
      });
      if (r.ok) { data = await r.json(); render(); }
    }, 400);
  }

  async function upload(file) {
    if (!file) return;
    els.note2.textContent = `Uploading ${file.name}...`;
    const r = await fetch(`/api/brand/tag?filename=${q(file.name)}`, { method: "PUT", body: file });
    if (!r.ok) { els.note2.textContent = (await r.json().catch(() => ({}))).detail || `Upload failed (${r.status})`; return; }
    data = await info(song());
    render();
    document.dispatchEvent(new CustomEvent("ct:brand"));
  }

  function play(url) {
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
    els.original.addEventListener("click", () => play("/api/brand/tag-audio"));
    els.forSong.addEventListener("click", () => song() && play(`/api/brand/tag-audio?song=${q(song())}&processed=true`));
    els.remove.addEventListener("click", async () => {
      if (!confirm("Remove the producer tag? (It goes to the trash.)")) return;
      await fetch("/api/brand/tag", { method: "DELETE" });
      await load();
      document.dispatchEvent(new CustomEvent("ct:brand"));
    });
    [els.repitch, els.closest, els.tagNote, els.auto, els.tone, els.place].forEach((c) => c.addEventListener("change", saveSoon));
    [els.level, els.reverb, els.fade].forEach((c) => c.addEventListener("input", () => {
      els.levelVal.textContent = Number(els.level.value).toFixed(1);
      els.reverbVal.textContent = els.reverb.value;
      els.fadeVal.textContent = Number(els.fade.value).toFixed(1);
    }));
    [els.level, els.reverb, els.fade].forEach((c) => c.addEventListener("change", saveSoon));
    document.addEventListener("ct:tab", (e) => { if (e.detail === "songs") load(); else els.player.pause(); });
    document.addEventListener("ct:song", () => { if (window.ctActiveTab === "songs") load(); });
    if (window.ctActiveTab === "songs") load();
  }
  document.addEventListener("DOMContentLoaded", setup);
})();
