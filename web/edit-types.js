// The Edit tab holds one editor per type of video. A new type = one entry here (its id, its label and the view
// snippets.js showTab shows for it: the layout of that name plus the "ct:tab" event its script listens to).
(() => {
  const TYPES = [
    { id: "oto", label: "Oto", view: "studio", kind: "lyric", hint: "A full-song video from Oto with synced lyrics" },
    { id: "unconstrained", label: "Unconstrained", view: "edit", kind: "edit", hint: "Any recording: trim, crop, cut" },
  ];
  const KEY = "ct.editType";
  const bar = document.getElementById("editTypes");
  const stored = () => { try { return localStorage.getItem(KEY); } catch (_) { return null; } };
  let current = TYPES.find((t) => t.id === stored()) || TYPES[0];

  TYPES.forEach((t) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "type-btn";
    b.dataset.type = t.id;
    b.textContent = t.label;
    b.title = t.hint;
    b.addEventListener("click", () => {
      window.ctShowTab(t.view);
      // the Oto editor works on a lyric video: leave a recording selected in the header behind
      if (t.kind === "lyric" && typeof selectedVideo === "function" && selectedVideo()?.kind === "edit") {
        const lyric = videoList.find((v) => v.kind === "lyric");
        if (lyric) selectVideo(lyric.id);
      }
    });
    bar.append(b);
  });

  window.CtEditTypes = {
    view: () => current.view,
    // called by showTab: remembers the type on screen and says whether ``view`` is one of the editors
    shown(view) {
      const t = TYPES.find((x) => x.view === view);
      bar.hidden = !t;
      if (!t) return false;
      current = t;
      try { localStorage.setItem(KEY, t.id); } catch (_) { /* ignore */ }
      bar.querySelectorAll(".type-btn").forEach((b) => b.classList.toggle("active", b.dataset.type === t.id));
      return true;
    },
  };

  // choosing another video in the header brings up the editor made for it
  document.getElementById("videoSelect").addEventListener("change", (e) => {
    if (!TYPES.some((t) => t.view === window.ctActiveTab)) return;
    const v = typeof videoList !== "undefined" && videoList.find((x) => x.id === e.target.value);
    const t = v && TYPES.find((x) => x.kind === v.kind);
    if (t && t.view !== window.ctActiveTab) window.ctShowTab(t.view);
  });

  // on opening the page the header may already hold a recording: show the editor made for it
  let opened = false;
  document.addEventListener("ct:video", () => {
    if (opened || typeof selectedVideo !== "function" || !selectedVideo()) return;
    opened = true;
    if (window.ctActiveTab === "studio" && selectedVideo().kind === "edit") window.ctShowTab("edit");
  });

  // the Oto editor's timeline shows the same beat marks as the other timelines (the stage moves to Look with them)
  const video = document.getElementById("mainVideo");
  const beats = RangeStrip.beatLayer(document.getElementById("studioBeats"), () => video.duration);
  video.addEventListener("loadedmetadata", () => {
    beats.load(currentSong ? `/api/video/beats?song=${encodeURIComponent(currentSong)}&${fmtQuery()}` : null);
  });
  video.addEventListener("emptied", () => beats.load(null));
})();
