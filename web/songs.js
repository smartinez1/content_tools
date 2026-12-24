// Songs tab: the library (songs/<name>/): create songs, add the master, lyrics and footage, assign
// the inbox, set the phone / YouTube versions. Talks to /api/library/*; the header's song picker
// (app.js) decides which song is selected and fires "ct:song".
(() => {
  const { $ } = Ct;
  const els = {
    newName: $("songsNewName"), newRelease: $("songsNewRelease"), btnCreate: $("btnSongsCreate"), createNote: $("songsCreateNote"),
    inboxDrop: $("inboxDrop"), inboxPick: $("btnInboxPick"), inboxFile: $("inboxFile"), inboxUploads: $("inboxUploads"),
    grid: $("songsGrid"), count: $("songsCount"), inbox: $("songsInbox"), inboxMeta: $("songsInboxMeta"),
    title: $("songsTitle"), empty: $("songsEmpty"), detail: $("songsDetail"), release: $("songsRelease"),
    drop: $("songsDrop"), dropRole: $("songsDropRole"), btnPick: $("btnSongsPick"), file: $("songsFile"),
    uploads: $("songsUploads"), player: $("songsPlayer"),
    secMaster: $("songsSecMaster"), master: $("songsMaster"),
    secVersions: $("songsSecVersions"), versions: $("songsVersions"), verLabel: $("verLabel"), verBpm: $("verBpm"),
    verSemis: $("verSemis"), btnVerPick: $("btnVerPick"), verFile: $("verFile"), verDrop: $("verDrop"), verNote: $("verNote"), nvVersion: $("nvVersion"),
    vocals: $("songsVocals"), btnVocals: $("btnSongsVocals"), vocalsFile: $("songsVocalsFile"), vocalsUploads: $("songsVocalsUploads"),
    secLyrics: $("songsSecLyrics"), lyrics: $("songsLyrics"), btnLyrics: $("btnSongsSaveLyrics"), lyricsNote: $("songsLyricsNote"),
    language: $("songsLanguage"), btnLyricsFile: $("btnSongsLyricsFile"), lyricsFile: $("songsLyricsFile"),
    secVideos: $("songsSecVideos"), videos: $("songsVideos"),
    nvFormat: $("nvFormat"), nvKind: $("nvKind"), nvTag: $("nvTag"), nvSource: $("nvSource"), nvLook: $("nvLook"),
    btnNewVideo: $("btnNewVideo"), nvNote: $("nvNote"),
    secFootage: $("songsSecFootage"), footage: $("songsFootage"),
    secOto: $("songsSecOto"), oto: $("songsOto"),
    secExports: $("songsSecExports"), exports: $("songsExports"),
    secDanger: $("songsSecDanger"), btnTrash: $("btnSongsTrash"),
  };
  const FORMAT_LABEL = { mobile: "Mobile", youtube: "YouTube" };
  let presetNames = [];
  let lib = null; // /api/library
  let detail = null; // /api/library/songs/<id>
  let started = false;

  // tell the Studio (and the picker's "no video" labels) that files were added, replaced or assigned
  const libraryChanged = () => window.reloadSongs?.(); // re-reads the header's song / video pickers
  const song = () => (typeof currentSong !== "undefined" ? currentSong : null);
  window.currentVideoId = () => (typeof currentVideo !== "undefined" ? currentVideo : null);
  const q = encodeURIComponent;

  // tempo, key and length of the master: computed once, and editable (the detection is a guess)
  const KEYS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"].flatMap((n) => [`${n} major`, `${n} minor`]);
  async function showAnalysis(detail) {
    const box = el("div", { className: "analysis-box" });
    const note = el("div", { className: "lines-meta", textContent: "analysing the master..." });
    box.append(note);
    els.master.append(box);
    let a;
    try {
      a = detail.analysis || (await api(`/api/library/songs/${q(detail.id)}/analysis`));
    } catch (_) { note.textContent = ""; return; }
    const save = async (body) => {
      try {
        a = await api(`/api/library/songs/${q(detail.id)}/analysis`, { method: "PUT", body });
        draw();
        document.dispatchEvent(new CustomEvent("ct:analysis"));
      } catch (e) { note.textContent = e.message; }
    };
    function draw() {
      const bpm = el("input", { type: "number", className: "text-input analysis-bpm", min: 30, max: 300, step: 0.1, value: a.bpm ?? "" });
      bpm.addEventListener("change", () => save({ bpm: bpm.value === "" ? null : Number(bpm.value) }));
      const half = btn("½", "Half the tempo (the detection is often double or half)", () => a.bpm && save({ bpm: Math.round(a.bpm / 2 * 10) / 10 }));
      const twice = btn("×2", "Double the tempo", () => a.bpm && save({ bpm: Math.round(a.bpm * 2 * 10) / 10 }));
      const key = el("select", { className: "text-input" });
      key.append(new Option("(unknown)", ""));
      KEYS.forEach((k) => key.append(new Option(k, k)));
      key.value = a.key || "";
      key.addEventListener("change", () => save({ key: key.value || null }));
      const detected = [
        a.override?.bpm ? `detected ${a.bpm_detected ?? "?"} BPM` : null,
        a.override?.key ? `detected ${a.key_detected ?? "?"}` : null,
        !a.override?.key && a.key_confidence != null && a.key_confidence < 0.7 ? "key is a rough guess" : null,
      ].filter(Boolean).join(" · ");
      const reset = btn("Use the detected values", "Forget the hand-set tempo and key", () => save({ bpm: null, key: null }));
      reset.hidden = !(a.override?.bpm || a.override?.key);
      box.replaceChildren(
        el("div", { className: "analysis-row" }, el("span", { textContent: "Tempo" }), bpm, el("span", { textContent: "BPM" }), half, twice,
          el("span", { textContent: "Key" }), key,
          el("span", { className: "lines-meta", textContent: [a.duration ? Ct.dur(a.duration) : null, a.lufs != null ? `${a.lufs.toFixed(1)} LUFS` : null].filter(Boolean).join(" · ") })),
        el("div", { className: "lines-meta", textContent: detected ? `Edited by hand (${detected}).` : "Detected from the master; correct it if it is wrong. The producer tag and the Edit tab use these values." }),
        reset
      );
    }
    draw();
  }

  const { el, api } = Ct;
  const btn = (label, title, fn, cls = "btn-tiny") => {
    const b = el("button", { className: cls, textContent: label, title, type: "button" });
    b.addEventListener("click", fn);
    return b;
  };
  const fmtDur = Ct.dur;

  // ---------------- library ----------------
  async function loadLibrary() {
    try {
      lib = await api("/api/library");
    } catch (e) {
      els.grid.replaceChildren(el("div", { className: "placeholder-msg", textContent: `Could not load: ${e.message}` }));
      return;
    }
    renderGrid();
    renderInbox();
    fillInbox();
    await loadDetail();
  }

  // the list comes back at once; ffmpeg reads the size and length of new videos in the background
  let inboxFilling = false;
  async function fillInbox() {
    if (inboxFilling || !lib.inbox.some((r) => r.pending)) return;
    inboxFilling = true;
    try {
      const res = await api("/api/library/inbox");
      lib.inbox = res.inbox;
      renderInbox();
    } catch (_) { /* the rows stay without sizes; the next refresh tries again */ } finally { inboxFilling = false; }
  }

  function chip(text, ok) {
    return el("span", { className: `song-chip ${ok === undefined ? "" : ok ? "ok" : "miss"}`, textContent: text });
  }

  function renderGrid() {
    els.count.textContent = `${lib.songs.length} song(s)`;
    if (!lib.songs.length) {
      els.grid.replaceChildren(el("div", { className: "placeholder-msg", textContent: "No songs yet. Create one above, or run migrate_library.py to import the old folders." }));
      return;
    }
    els.grid.replaceChildren(
      ...lib.songs.map((s) => {
        const card = el(
          "div",
          { className: "song-card" + (s.name === song() ? " active" : "") },
          el("h4", { textContent: s.name, title: s.name }),
          el(
            "div",
            { className: "song-chips" },
            chip("master", s.master),
            chip("lyrics", s.lyrics),
            chip("timings", s.timings),
            ...(s.videos.length
              ? s.videos.map((v) => chip(`${v.tag} · ${v.format}${v.rendered ? " ✓" : ""}`, !!v.source))
              : [chip("no videos", false)]),
            ...(s.snippets ? [chip(`${s.snippets} snippet(s)`)] : []),
            ...(s.edits ? [chip(`${s.edits} edit(s)`)] : []),
            ...(s.oto_pieces ? [chip(`${s.oto_pieces} Oto piece(s)`)] : []),
            ...(s.untracked ? [chip(`${s.untracked} unlisted video(s)`, false)] : [])
          )
        );
        card.addEventListener("click", () => pick(s.name));
        return card;
      })
    );
  }

  // the header picker is the single source of truth
  function pick(name) {
    const sel = $("songSelect");
    if (sel && [...sel.options].some((o) => o.value === name)) {
      sel.value = name;
      sel.dispatchEvent(new Event("change"));
    }
  }

  async function loadDetail() {
    const name = song();
    const known = lib?.songs.find((s) => s.name === name);
    if (!name || !known) {
      detail = null;
      renderDetail();
      return;
    }
    try {
      detail = await api(`/api/library/songs/${q(known.id)}`);
    } catch (e) {
      detail = null;
    }
    renderDetail();
  }

  // ---------------- inbox ----------------
  function renderInbox() {
    const rows = lib.inbox;
    els.inboxMeta.textContent = rows.length ? `${rows.length} file(s)` : "";
    if (!rows.length) {
      els.inbox.replaceChildren(el("div", { className: "placeholder-msg", textContent: "The inbox is empty." }));
      return;
    }
    els.inbox.replaceChildren(
      ...rows.map((r) => {
        const meta = [r.folder, r.width ? `${r.width}×${r.height}` : "", r.duration ? fmtDur(r.duration) : "", `${r.size_mb} MB`]
          .filter(Boolean)
          .join(" · ");
        const guess = r.guess ? ` (looks like: ${r.guess})` : "";
        const buttons = el("span", { className: "btns" });
        if (/\.(wav|mp3|flac|m4a)$/i.test(r.name)) {
          buttons.append(btn("→ master", "Use as this song's master", () => assign(r, "master")));
          buttons.append(btn("→ version", "Add as a sped-up / slowed / transposed version of the master", () => inboxVersion(r)));
        }
        else {
          buttons.append(btn("▶", "Play", () => play(`/api/library/inbox-media?path=${q(r.path)}`)));
          buttons.append(btn("→ footage", "Add to this song's footage", () => assign(r, "footage")));
          buttons.append(btn("→ Oto piece", "Add as an Oto piece (for Stitch)", () => assign(r, "oto")));
        }
        return el("div", { className: "songs-row" }, el("div", {}, el("div", { className: "nm", textContent: r.name, title: r.name }), el("div", { className: "meta", textContent: meta + guess })), buttons);
      })
    );
  }

  // move an inbox file into the song; when it is already there, offer to replace it (the old one goes to the trash)
  async function importRow(row, role) {
    const body = { path: row.path, role };
    try {
      return await api(`/api/library/songs/${q(detail.id)}/import`, { method: "POST", body });
    } catch (e) {
      if (!/already exists/.test(e.message) || !confirm(`${e.message}\nReplace it? (the old one goes to the trash)`)) throw e;
      return api(`/api/library/songs/${q(detail.id)}/import`, { method: "POST", body: { ...body, overwrite: true } });
    }
  }

  async function assign(row, role) {
    if (!detail) return alert("Pick a song first (header).");
    if (role === "master" && detail.master && !confirm("Replace the current master? The old one goes to the trash.")) return;
    try {
      if (role === "master" && detail.master) {
        await api(`/api/library/songs/${q(detail.id)}/files?path=${q(detail.master_file.path)}`, { method: "DELETE" });
      }
      await importRow(row, role);
    } catch (e) {
      return alert(e.message);
    }
    await libraryChanged();
    await loadLibrary();
  }

  // ---------------- detail ----------------
  function play(url) {
    els.player.hidden = false;
    els.player.src = url;
    els.player.play().catch(() => {});
  }
  const mediaUrl = (path) => `/api/library/media?song=${q(detail.id)}&path=${q(path)}`;

  function row(name, meta, ...buttons) {
    return el(
      "div",
      { className: "songs-row" },
      el("div", {}, el("div", { className: "nm", textContent: name, title: name }), el("div", { className: "meta", textContent: meta })),
      el("span", { className: "btns" }, ...buttons)
    );
  }

  function renderDetail() {
    const has = !!detail;
    els.empty.hidden = has;
    els.detail.hidden = !has;
    [els.secMaster, els.secVersions, els.secLyrics, els.secVideos, els.secFootage, els.secExports, els.secDanger].forEach((n) => { n.hidden = !has; });
    els.secOto.hidden = !has;
    els.title.textContent = has ? detail.name : "Song";
    if (!has) {
      els.empty.textContent = song() ? "Loading..." : "Pick a song in the header, or create one.";
      return;
    }
    els.release.value = detail.release_text || "";
    renderGrid();

    // master
    els.master.replaceChildren(
      detail.master_file
        ? row(detail.master_file.name, `${detail.master_file.size_mb} MB`,
            btn("▶", "Play the master", () => play(mediaUrl(detail.master_file.path))))
        : el("div", { className: "placeholder-msg", textContent: "No master yet: drop a .wav above (or pick one from the inbox)." })
    );

    if (detail.master_file) showAnalysis(detail);
    renderVersions();

    // lyrics
    if (document.activeElement !== els.lyrics) els.lyrics.value = detail.lyrics_text || "";
    renderVocals();
    els.language.value = detail.language || "es";

    // videos
    renderVideos();

    // footage
    els.footage.replaceChildren(
      ...(detail.footage.length ? detail.footage : [null]).map((f) => {
        if (!f) return el("div", { className: "placeholder-msg", textContent: "No footage yet." });
        const owner = (f.role || "").startsWith("video:") ? detail.videos.find((v) => v.id === f.role.slice(6)) : null;
        const meta = [f.width ? `${f.width}×${f.height}` : "", f.fps ? `${+f.fps.toFixed(2)} fps` : "", f.duration ? fmtDur(f.duration) : "", `${f.size_mb} MB`,
          owner ? `source of ${owner.tag} · ${owner.format}` : f.role === "clip" ? "clip" : "not used by a video"].filter(Boolean).join(" · ");
        const buttons = [btn("▶", "Play", () => play(mediaUrl(f.path)))];
        buttons.push(btn("Use as…", "Make this the source of a video (or start a new one)", (e) => chooseVideo(e.currentTarget, f)));
        if (f.role === "untracked") buttons.push(btn("+ clip", "Remember it as a clip", () => addClip(f.path)));
        buttons.push(btn("Edit", "Open in the Edit tab", () => openEdit(f.path)));
        if (f.role === "clip") buttons.push(btn("→ inbox", "Unlink: move it back to the inbox", () => unlink(f.clip.id)));
        buttons.push(btn("🗑", "Move to the trash", () => trash(f.path)));
        return row(f.name, meta, ...buttons);
      })
    );

    // oto
    els.oto.replaceChildren(
      ...(detail.oto.length ? detail.oto : [null]).map((f) =>
        f
          ? row(f.name, `${f.width}×${f.height} · ${fmtDur(f.duration)} · ${f.size_mb} MB`,
              btn("▶", "Play", () => play(mediaUrl(f.path))), btn("🗑", "Move to the trash", () => trash(f.path)))
          : el("div", { className: "placeholder-msg", textContent: "No Oto pieces. Drop them above with the role 'Oto pieces'." })
      )
    );

    // exports
    const rows = [];
    for (const fmt of Object.keys(FORMAT_LABEL)) {
      for (const f of detail.exports[fmt] || []) {
        rows.push(row(f.name, `${FORMAT_LABEL[fmt]} · ${f.kind} · ${f.size_mb} MB`,
          btn("▶", "Play", () => play(mediaUrl(f.path))),
          el("a", { className: "btn-tiny", href: mediaUrl(f.path), download: f.name, textContent: "⬇" }),
          btn("🗑", "Move to the trash", () => trash(f.path))));
      }
    }
    els.exports.replaceChildren(...(rows.length ? rows : [el("div", { className: "placeholder-msg", textContent: "Nothing exported yet." })]));
  }

  // ---------------- song versions (the master sped up / slowed down / transposed) ----------------
  const semisLabel = (n) => (n > 0 ? `+${n}` : `${n}`);
  function renderVersions() {
    if (!els.verSemis.options.length) {
      for (let n = -12; n <= 12; n++) els.verSemis.append(new Option(`${semisLabel(n)} semitones`, String(n)));
      els.verSemis.value = "0";
    }
    if (!els.verBpm.value && detail.analysis?.bpm) els.verBpm.placeholder = `BPM (original ${detail.analysis.bpm})`;
    const list = detail.versions || [];
    els.versions.replaceChildren(...(list.length ? list : [null]).map((v) => {
      if (!v) return el("div", { className: "placeholder-msg", textContent: "No versions: videos play the original master." });
      const meta = [`${v.bpm} BPM${v.ratio ? ` (×${v.ratio.toFixed(3)})` : ""}`, `${semisLabel(v.semitones)} st${v.key ? ` → ${v.key}` : ""}`,
        v.duration ? Ct.dur(v.duration) : null, v.exists ? null : "file missing",
        v.length_ok === false ? `length ${v.duration}s differs from the expected ${v.expected_duration}s: ${lengthHint(v)}` : null,
        v.ratio && Math.abs(v.ratio - 1) < 0.001 && !v.semitones ? "same tempo and key as the original: the picture is not sped up (use Edit to set its BPM)" : null]
        .filter(Boolean).join(" · ");
      const r = row(v.label, meta,
        btn("▶", "Play the version", () => play(mediaUrl(v.file))),
        btn("Edit", "Change label, BPM or semitones", () => editVersion(v)),
        btn("🗑", "Move to the trash (videos using it go back to the original)", () => dropVersion(v)));
      if (!v.exists || v.length_ok === false) r.classList.add("missing");
      return r;
    }));
  }
  // a version is the master warped from 0:00, so its length tells the real tempo: BPM = original BPM x master length / its length
  const lengthHint = (v) => {
    const guess = v.duration && v.expected_duration ? Math.round(v.bpm * (v.expected_duration / v.duration) * 10) / 10 : null;
    return guess ? `if it is the master warped from 0:00, its BPM is about ${guess} (use Edit).` : "is it the master warped from 0:00?";
  };
  const audioSeconds = (file) => new Promise((resolve) => {
    const a = new Audio(URL.createObjectURL(file));
    a.onloadedmetadata = () => { URL.revokeObjectURL(a.src); resolve(a.duration || 0); };
    a.onerror = () => resolve(0);
  });
  const verApi = (path, opts) => api(`/api/library/songs/${q(detail.id)}/versions/${q(path)}`, opts);
  const editVersion = (v) => {
    const label = prompt("Label", v.label);
    if (label === null) return;
    const bpm = prompt("BPM of this version", v.bpm);
    if (bpm === null) return;
    const semis = prompt("Semitones transposed (-12 to +12)", v.semitones);
    if (semis === null) return;
    mutate(() => verApi(v.id, { method: "PATCH", body: { label, bpm: Number(bpm), semitones: Number(semis) } }));
  };
  const dropVersion = (v) => {
    if (confirm(`Move the version "${v.label}" to the trash? Videos that use it go back to the original.`)) mutate(() => verApi(v.id, { method: "DELETE" }));
  };
  async function uploadVersion(file) {
    if (!detail || !file) return;
    if (!/\.(wav|mp3|flac|m4a)$/i.test(file.name)) { els.verNote.textContent = `${file.name} is not an audio file (.wav, .mp3, .flac or .m4a).`; return; }
    const label = els.verLabel.value.trim() || file.name.replace(/\.[^.]+$/, "").slice(0, 40);
    let bpm = els.verBpm.value;
    let semis = els.verSemis.value;
    if (!bpm) { // never assume the original tempo: ask, with a guess from the file's length
      const orig = detail.analysis?.bpm;
      const secs = await audioSeconds(file);
      const guess = orig && secs && detail.analysis?.duration ? Math.round(orig * (detail.analysis.duration / secs) * 10) / 10 : orig || "";
      bpm = prompt(`BPM of "${label}"${orig ? ` (the original is ${orig})` : ""}`, guess);
      if (!bpm) { els.verNote.textContent = "Upload cancelled: the version needs its BPM."; return; }
      const s = prompt("Semitones transposed (-12 to +12)", semis);
      if (s === null) { els.verNote.textContent = "Upload cancelled."; return; }
      semis = s;
      els.verBpm.value = bpm;
      els.verSemis.value = String(Number(s));
    }
    els.verNote.textContent = `Uploading ${file.name}...`;
    const params = `role=version&filename=${q(file.name)}&label=${q(label)}&bpm=${q(bpm)}&semitones=${q(semis)}`;
    try {
      const res = await fetch(`/api/library/songs/${q(detail.id)}/upload?${params}`, { method: "PUT", body: file });
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `error ${res.status}`);
      els.verLabel.value = "";
      els.verBpm.value = ""; // the next file asks again instead of reusing this tempo
      els.verSemis.value = "0";
      els.verNote.textContent = "Version added.";
    } catch (e) {
      els.verNote.textContent = e.message;
    }
    els.verFile.value = "";
    await libraryChanged();
    await loadLibrary();
  }
  // an inbox file as a version
  function inboxVersion(r) {
    const label = prompt("Label of this version (e.g. sped up)");
    if (!label) return;
    const bpm = prompt("BPM of this version", detail.analysis?.bpm || "");
    if (!bpm) return;
    const semis = prompt("Semitones transposed (-12 to +12)", "0");
    if (semis === null) return;
    mutate(() => api(`/api/library/songs/${q(detail.id)}/import`, { method: "POST", body: { path: r.path, role: "version", label, bpm: Number(bpm), semitones: Number(semis) } }));
  }

  function renderVideos() {
    const rows = detail.videos.map((v) => {
      const bits = [`${FORMAT_LABEL[v.format] || v.format}`, v.kind === "edit" ? "edit of a recording" : "lyric video",
        v.source ? v.source.replace(/^footage\//, "") : "no source yet", v.has_look ? `look: ${v.look.preset || "custom"}` : "default look",
        v.export ? `exported (${v.export.size_mb} MB)` : "not exported"];
      const buttons = [btn("Select", "Work on this video in every tab", () => selectVideo(v.id))];
      if (v.export) buttons.push(btn("▶", "Play the export", () => play(mediaUrl(v.export.path))));
      const pick = el("select", { className: "songs-role", title: "Which version of the song this video plays" });
      pick.append(new Option("original", ""), ...(detail.versions || []).map((x) => new Option(`${x.label} · ${x.bpm} BPM`, x.id)));
      pick.value = v.version || "";
      pick.addEventListener("change", () => mutate(() => videoApi(`/${q(v.id)}`, { method: "PATCH", body: { version: pick.value || null } })));
      buttons.push(pick);
      buttons.push(btn("Tag…", "Rename the tag (only before it has an export)", () => renameTag(v)));
      buttons.push(btn("✕", "Forget this video (its files stay)", () => removeVideo(v)));
      const r = row(`${v.label}${v.id === window.currentVideoId?.() ? "  ◀ selected" : ""}`, bits.join(" · "), ...buttons);
      if (!v.source_ok) r.classList.add("missing");
      return r;
    });
    els.videos.replaceChildren(...(rows.length ? rows : [el("div", { className: "placeholder-msg", textContent: "No videos yet: create one below from a footage file." })]));
    // the form: sources are this song's footage, looks can start from a preset or another video
    const keep = els.nvSource.value;
    els.nvSource.replaceChildren(new Option("Source: none yet", ""),
      ...detail.footage.map((f) => new Option(f.name, f.path)));
    if ([...els.nvSource.options].some((o) => o.value === keep)) els.nvSource.value = keep;
    const keepVer = els.nvVersion.value;
    els.nvVersion.replaceChildren(new Option("Song version: original", ""),
      ...(detail.versions || []).map((x) => new Option(`Song version: ${x.label} · ${x.bpm} BPM`, x.id)));
    if ([...els.nvVersion.options].some((o) => o.value === keepVer)) els.nvVersion.value = keepVer;
    const keepLook = els.nvLook.value;
    els.nvLook.replaceChildren(new Option("Start from the format's default look", "default"),
      ...detail.videos.map((v) => new Option(`Copy the look of ${v.tag} · ${v.format}`, `video:${v.id}`)),
      ...presetNames.map((n) => new Option(`Preset: ${n}`, `preset:${n}`)));
    if ([...els.nvLook.options].some((o) => o.value === keepLook)) els.nvLook.value = keepLook;
  }

  const selectVideo = (id) => window.reloadSongs?.(detail.name, id);
  const videoApi = (path = "", opts = {}) => api(`/api/library/songs/${q(detail.id)}/videos${path}`, opts);

  async function newVideo() {
    els.nvNote.textContent = "";
    const source = els.nvSource.value;
    const kind = els.nvKind.value;
    const tag = els.nvTag.value.trim() || (kind === "edit" && source ? source.split("/").pop().replace(/\.[^.]+$/, "") : "main");
    try {
      const d = await videoApi("", { method: "POST", body: { format: els.nvFormat.value, kind, tag, source: source || null, look_from: els.nvLook.value, version: els.nvVersion.value || null } });
      els.nvTag.value = "";
      els.nvNote.textContent = `Created ${d.video.label}.`;
      await window.reloadSongs?.(detail.name, d.video.id);
      await loadLibrary();
    } catch (e) {
      els.nvNote.textContent = e.message;
    }
  }

  const renameTag = (v) => {
    const tag = prompt(`New tag for ${v.label}`, v.tag);
    if (!tag || tag === v.tag) return;
    mutate(() => videoApi(`/${q(v.id)}`, { method: "PATCH", body: { tag } }));
  };
  const removeVideo = (v) => {
    if (!confirm(`Forget the video "${v.label}"? Its files stay on disk.`)) return;
    mutate(() => videoApi(`/${q(v.id)}`, { method: "DELETE" }));
  };

  // "Use as…" on a footage row: pick which video this file becomes the source of
  function chooseVideo(anchor, f) {
    const sel = el("select", { className: "full-select" });
    sel.append(new Option("Use as the source of...", ""));
    detail.videos.forEach((v) => sel.append(new Option(`${v.tag} · ${v.format}${v.kind === "edit" ? " (edit)" : ""}`, v.id)));
    sel.append(new Option("+ a new Mobile video", "+mobile"), new Option("+ a new YouTube video", "+youtube"));
    sel.addEventListener("change", () => {
      const v = sel.value;
      if (!v) return;
      if (v.startsWith("+")) {
        const fmt = v.slice(1);
        const suggested = f.name.replace(/\.[^.]+$/, "").replace(new RegExp(`^${detail.name}\\s*-?\\s*`, "i"), "") || "main";
        const tag = prompt(`Tag for the new ${FORMAT_LABEL[fmt]} video`, suggested.length < 30 ? suggested : "main");
        if (!tag) return;
        mutate(() => videoApi("", { method: "POST", body: { format: fmt, tag, source: f.path, look_from: "default" } }));
      } else {
        mutate(() => videoApi(`/${q(v)}`, { method: "PATCH", body: { source: f.path } }));
      }
    });
    anchor.replaceWith(sel);
    sel.focus();
  }

  async function mutate(fn) {
    try {
      await fn();
    } catch (e) {
      alert(e.message);
    }
    await libraryChanged();
    await loadLibrary();
  }
  const addClip = (path) => mutate(() => api(`/api/library/songs/${q(detail.id)}/clips`, { method: "POST", body: { file: path, kind: "recording" } }));
  const unlink = (clipId) => mutate(() => api(`/api/library/songs/${q(detail.id)}/clips/${clipId}`, { method: "DELETE" }));
  const trash = (path) => {
    if (!confirm(`Move ${path} to the trash?`)) return;
    mutate(() => api(`/api/library/songs/${q(detail.id)}/files?path=${q(path)}`, { method: "DELETE" }));
  };
  // optional vocals-only file: Whisper listens to it instead of the full mix
  function renderVocals() {
    const v = detail.vocals_file;
    if (!v) {
      els.vocals.replaceChildren(el("div", { className: "placeholder-msg", textContent: "No vocals: Whisper listens to the video's sound (the full mix)." }));
      return;
    }
    const r = row(v.name, `${v.size_mb} MB · Whisper listens to these`,
      btn("▶", "Play the vocals", () => play(mediaUrl(v.path))),
      btn("✕", "Move to the trash (Whisper goes back to the full mix)", () => trash(v.path)));
    els.vocals.replaceChildren(r, ...(detail.vocals_note
      ? [el("p", { className: "fx-note", textContent: detail.vocals_note, style: "color: var(--accent-danger)" })] : []));
  }

  async function uploadVocals(file) {
    if (!detail) return alert("Pick a song first.");
    const url = (ow) => `/api/library/songs/${q(detail.id)}/upload?role=vocals&filename=${q(file.name)}${ow ? "&overwrite=true" : ""}`;
    url.target = els.vocalsUploads;
    await sendFile(file, url, "already exists. Replace it?", !!detail.vocals_file);
    await loadLibrary();
    setTimeout(() => els.vocalsUploads.replaceChildren(), 4000);
  }

  function openEdit(path) {
    try { localStorage.setItem(`ct.edit.source.${detail.name}`, path); } catch (_) { /* ignore */ }
    document.querySelector('.tab-btn[data-tab="edit"]')?.click();
  }

  // ---------------- uploads ----------------
  // asked inside the upload line (a pop-up dialog is easy to miss or get blocked): resolves true to replace
  function askReplace(line, name, text) {
    return new Promise((resolve) => {
      const answer = (yes) => { line.replaceChildren(`${name}: ${yes ? "replacing…" : "skipped"}`); resolve(yes); };
      line.replaceChildren(`${name}: ${text} `, btn("Replace", "The old one goes to the trash", () => answer(true)), " ",
        btn("Skip", "Keep the old one", () => answer(false)));
    });
  }

  // one PUT of the raw file with a progress line; on a 409 the line asks whether to replace and tries again
  function sendFile(file, urlFor, existsText, overwrite = false, line = null) {
    if (!line) {
      line = el("div", { textContent: `${file.name}: 0%` });
      (urlFor.target || els.uploads).append(line);
    }
    return new Promise((resolve) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", urlFor(overwrite));
      xhr.upload.onprogress = (e) => { if (e.lengthComputable) line.textContent = `${file.name}: ${Math.round((e.loaded / e.total) * 100)}%`; };
      xhr.onload = async () => {
        if (xhr.status === 409 && !overwrite) {
          if (await askReplace(line, file.name, existsText)) return sendFile(file, urlFor, existsText, true, line).then(resolve);
          return resolve();
        }
        let msg = "done";
        if (xhr.status >= 300) { try { msg = JSON.parse(xhr.responseText).detail; } catch (_) { msg = `error ${xhr.status}`; } line.style.color = "var(--accent-danger)"; }
        line.textContent = `${file.name}: ${msg}`;
        resolve();
      };
      xhr.onerror = () => { line.textContent = `${file.name}: network error`; line.style.color = "var(--accent-danger)"; resolve(); };
      xhr.send(file);
    });
  }

  function upload(file, role, overwrite = false) {
    const url = (ow) => `/api/library/songs/${q(detail.id)}/upload?role=${role}&filename=${q(file.name)}${ow ? "&overwrite=true" : ""}`;
    return sendFile(file, url, "already exists. Replace it?", overwrite);
  }

  // files dropped on the Inbox card: they land in inbox/ and are assigned to a song afterwards
  function uploadToInbox(file) {
    const url = (ow) => `/api/library/inbox/upload?filename=${q(file.name)}${ow ? "&overwrite=true" : ""}`;
    url.target = els.inboxUploads;
    // a name already in the inbox is asked about before the file is sent, so a big video isn't sent twice
    const known = (lib?.inbox || []).some((r) => r.path === file.name);
    if (!known) return sendFile(file, url, "is already in the inbox. Replace it?");
    const line = el("div", {});
    els.inboxUploads.append(line);
    return askReplace(line, file.name, "is already in the inbox. Replace it?")
      .then((yes) => (yes ? sendFile(file, url, "", true, line) : undefined));
  }

  // a few at a time: one big file doesn't make the others wait
  async function inboxUploadAll(files) {
    const queue = [...files];
    const worker = async () => { while (queue.length) await uploadToInbox(queue.shift()); };
    await Promise.all(Array.from({ length: Math.min(3, queue.length) }, worker));
    await loadLibrary();
    setTimeout(() => els.inboxUploads.replaceChildren(), 4000);
  }

  async function uploadAll(files) {
    if (!detail) return alert("Pick a song first.");
    for (const f of files) {
      const isAudio = /\.(wav|mp3|flac|m4a)$/i.test(f.name);
      if (isAudio && detail.master && !confirm("This song already has a master. Replace it? (the old one goes to the trash)")) continue;
      await upload(f, isAudio ? "master" : els.dropRole.value, isAudio && !!detail.master);
    }
    await libraryChanged();
    await loadLibrary();
    setTimeout(() => els.uploads.replaceChildren(), 4000);
  }

  // ---------------- wiring ----------------
  async function create() {
    els.createNote.textContent = "";
    try {
      const d = await api("/api/library/songs", { method: "POST", body: { name: els.newName.value, release_text: els.newRelease.value } });
      els.newName.value = "";
      els.newRelease.value = "";
      els.createNote.textContent = `Created "${d.name}". Drop its master and footage on the right.`;
      await window.reloadSongs?.(d.name);
      await loadLibrary();
    } catch (e) {
      els.createNote.textContent = e.message;
    }
  }

  function setup() {
    els.btnCreate.addEventListener("click", create);
    els.btnNewVideo.addEventListener("click", newVideo);
    fetch("/api/presets").then((r) => r.json()).then((p) => { presetNames = Object.keys(p); }).catch(() => {});
    els.newName.addEventListener("keydown", (e) => { if (e.key === "Enter") create(); });
    els.btnPick.addEventListener("click", () => els.file.click());
    els.btnVerPick.addEventListener("click", () => els.verFile.click());
    els.verFile.addEventListener("change", () => uploadVersion(els.verFile.files[0]));
    ["dragenter", "dragover"].forEach((ev) => els.verDrop.addEventListener(ev, (e) => { e.preventDefault(); els.verDrop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => els.verDrop.addEventListener(ev, (e) => { e.preventDefault(); els.verDrop.classList.remove("over"); }));
    els.verDrop.addEventListener("drop", (e) => {
      const files = [...e.dataTransfer.files];
      if (files.length > 1) els.verNote.textContent = "One version at a time: using the first file.";
      uploadVersion(files[0]);
    });
    els.file.addEventListener("change", () => { uploadAll([...els.file.files]); els.file.value = ""; });
    ["dragenter", "dragover"].forEach((ev) => els.drop.addEventListener(ev, (e) => { e.preventDefault(); els.drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => els.drop.addEventListener(ev, (e) => { e.preventDefault(); els.drop.classList.remove("over"); }));
    els.drop.addEventListener("drop", (e) => uploadAll([...e.dataTransfer.files]));
    els.inboxPick.addEventListener("click", () => els.inboxFile.click());
    els.inboxFile.addEventListener("change", () => { inboxUploadAll([...els.inboxFile.files]); els.inboxFile.value = ""; });
    ["dragenter", "dragover"].forEach((ev) => els.inboxDrop.addEventListener(ev, (e) => { e.preventDefault(); els.inboxDrop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => els.inboxDrop.addEventListener(ev, (e) => { e.preventDefault(); els.inboxDrop.classList.remove("over"); }));
    els.inboxDrop.addEventListener("drop", (e) => inboxUploadAll([...e.dataTransfer.files]));
    els.release.addEventListener("change", () => detail && mutate(() => api(`/api/library/songs/${q(detail.id)}`, { method: "PATCH", body: { release_text: els.release.value } })));
    els.language.addEventListener("change", () => detail && mutate(() => api(`/api/library/songs/${q(detail.id)}`, { method: "PATCH", body: { language: els.language.value } })));
    els.btnLyricsFile.addEventListener("click", () => els.lyricsFile.click());
    els.lyricsFile.addEventListener("change", async () => {
      const file = els.lyricsFile.files[0];
      els.lyricsFile.value = "";
      if (!file || !detail) return;
      els.lyrics.value = await file.text();
      els.btnLyrics.click(); // saves it, so the file is what Whisper aligns next
    });
    els.btnVocals.addEventListener("click", () => {
      if (detail?.vocals_file && !confirm("Replace the current vocals? The old file goes to the trash.")) return;
      els.vocalsFile.click();
    });
    els.vocalsFile.addEventListener("change", () => { const f = els.vocalsFile.files[0]; els.vocalsFile.value = ""; if (f) uploadVocals(f); });
    els.btnLyrics.addEventListener("click", async () => {
      if (!detail) return;
      try {
        const r = await api(`/api/library/songs/${q(detail.id)}/lyrics`, { method: "PUT", body: { text: els.lyrics.value } });
        els.lyricsNote.textContent = r.warning || `Saved: ${r.lines} lyric lines. Run Re-align in the Studio so the timings follow the new text.`;
        await loadLibrary();
      } catch (e) {
        els.lyricsNote.textContent = e.message;
      }
    });
    els.btnTrash.addEventListener("click", async () => {
      if (!detail || !confirm(`Move the whole song "${detail.name}" to the trash?`)) return;
      try {
        await api(`/api/library/songs/${q(detail.id)}`, { method: "DELETE" });
        await window.reloadSongs?.();
      } catch (e) {
        alert(e.message);
      }
      await loadLibrary();
    });
    document.addEventListener("ct:tab", (e) => {
      if (e.detail === "songs") { started = true; loadLibrary(); } else els.player.pause();
    });
    document.addEventListener("ct:song", () => { if (window.ctActiveTab === "songs") loadLibrary(); });
    document.addEventListener("ct:video", () => { if (started && window.ctActiveTab === "songs" && detail) renderVideos(); });
  }

  // snippets.js restores the last tab before this file's listener exists
  document.addEventListener("DOMContentLoaded", () => {
    let last = "";
    try { last = localStorage.getItem("ct.activeTab") || ""; } catch (_) { /* ignore */ }
    if (last === "songs" && !started) { started = true; loadLibrary(); }
  });
  document.addEventListener("DOMContentLoaded", setup);
})();
