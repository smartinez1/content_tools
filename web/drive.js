// Songs tab, "Google Drive" card: sign in, compare, push and pull the media (routes_drive.py -> drive_sync.py / rclone).
(() => {
  const { $, api } = Ct;
  const els = {
    meta: $("driveMeta"), note: $("driveNote"), signin: $("btnDriveSignin"), status: $("btnDriveStatus"),
    push: $("btnDrivePush"), pull: $("btnDrivePull"), dry: $("driveDry"), card: $("driveJobCard"),
    title: $("driveJobTitle"), bar: $("driveJobBar"), msg: $("driveJobMessage"), cancel: $("btnDriveCancel"),
  };
  if (!els.card) return;
  let jobId = null;
  let timer = null;
  const buttons = [els.signin, els.status, els.push, els.pull];

  const setBusy = (busy) => buttons.forEach((b) => { b.disabled = busy; });

  async function refresh() {
    try {
      const s = await api("/api/drive");
      els.meta.textContent = s.signed_in ? s.remote : "";
      els.signin.hidden = s.signed_in || !s.rclone;
      [els.status, els.push, els.pull].forEach((b) => { b.hidden = !s.signed_in; });
      els.dry.parentElement.hidden = !s.signed_in;
      els.note.textContent = !s.rclone ? `rclone is not installed. Install it with: ${s.install}`
        : !s.signed_in ? "Sign in once; your browser opens and the token stays on this computer."
        : `Project folder ${s.root} <-> Drive folder ${s.remote}. Push on one device, then pull on the other.`;
      if (s.busy && !jobId) els.note.textContent += " A Drive job is already running.";
    } catch (e) {
      els.note.textContent = `Could not read the Drive state: ${e.message}`;
    }
  }

  function finish(job, title) {
    clearInterval(timer);
    jobId = null;
    setBusy(false);
    els.cancel.hidden = true;
    const ok = job?.status === "completed";
    els.bar.style.width = ok ? "100%" : els.bar.style.width;
    els.msg.style.color = job?.status === "failed" ? "var(--accent-danger)" : "";
    els.msg.textContent = job ? (job.error ? `${title}: ${job.error}` : job.message) : "Lost contact with the job.";
    refresh();
    if (ok && /Pull/.test(title) && !els.dry.checked) window.reloadSongs?.();
  }

  async function start(url, body, title) {
    setBusy(true);
    els.card.style.display = "block";
    els.cancel.hidden = false;
    els.title.textContent = title;
    els.bar.style.width = "3%";
    els.msg.style.color = "";
    els.msg.textContent = "Starting...";
    try {
      jobId = (await api(url, { method: "POST", body })).job_id;
    } catch (e) {
      setBusy(false);
      els.msg.style.color = "var(--accent-danger)";
      els.msg.textContent = e.message;
      return;
    }
    const mine = jobId;
    let failures = 0;
    timer = setInterval(async () => {
      try {
        const job = await api(`/api/jobs/${mine}`);
        failures = 0;
        els.bar.style.width = `${Math.max(3, Math.min(100, job.progress))}%`;
        els.msg.textContent = job.message;
        if (["completed", "failed", "cancelled"].includes(job.status)) finish(job, title);
      } catch (e) {
        if (++failures >= 5) finish(null, title);
      }
    }, 1000);
  }

  els.signin.addEventListener("click", () => start("/api/drive/signin", {}, "Sign in to Google"));
  els.status.addEventListener("click", () => start("/api/drive/status", {}, "Compare with Drive"));
  els.push.addEventListener("click", () => start("/api/drive/push", { dry_run: els.dry.checked }, "Push to Drive"));
  els.pull.addEventListener("click", () => {
    if (els.dry.checked || confirm("Pull from Drive? Files that are newer on Drive replace the local ones (the old copies go to the trash folder).")) {
      start("/api/drive/pull", { dry_run: els.dry.checked }, "Pull from Drive");
    }
  });
  els.cancel.addEventListener("click", () => { if (jobId) fetch(`/api/jobs/${jobId}/cancel`, { method: "POST" }); });

  document.addEventListener("ct:tab", (e) => { if (e.detail?.tab === "songs" || e.detail === "songs") refresh(); });
  refresh();
})();
