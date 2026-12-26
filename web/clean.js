// Songs tab, "Clear cache" card: shows what is unused and moves it to the system Trash (routes_library.py /api/cleanup).
(() => {
  const { $, api } = Ct;
  const list = $("cleanList"), meta = $("cleanMeta"), msg = $("cleanMsg"), run = $("btnCleanRun");
  if (!run) return;
  const size = (b) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${(b / 1e6).toFixed(1)} MB`);

  async function refresh() {
    try {
      const s = await api("/api/cleanup");
      meta.textContent = size(s.total_bytes);
      list.replaceChildren(...s.items.map((i) => {
        const li = document.createElement("li");
        li.textContent = `${i.label}: ${i.files} file(s), ${size(i.bytes)}`;
        return li;
      }));
      run.disabled = s.busy || s.total_bytes === 0;
      if (s.busy) msg.textContent = "A job is running; wait for it to finish.";
    } catch (e) {
      msg.textContent = `Could not read the cache: ${e.message}`;
    }
  }

  run.addEventListener("click", async () => {
    if (!confirm("Move these files to the Trash?")) return;
    run.disabled = true;
    try {
      const r = await api("/api/cleanup", { method: "POST", body: {} });
      msg.textContent = `Moved ${size(r.moved_bytes)} (${r.files} files) to the Trash. Empty it to free the space.`;
    } catch (e) {
      msg.textContent = e.message;
    }
    refresh();
  });

  refresh();
  document.querySelectorAll('[data-tab="songs"]').forEach((t) => t.addEventListener("click", refresh));
})();
