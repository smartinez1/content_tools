// The intro that opens an Edit export or a snippet: one panel, used by both tabs (the work is brand.py / intro.py).
// The style and the hook's line belong to the clip being made; the hook's knobs are project-wide (brand settings),
// so the two tabs always show the same values.
(() => {
  const { $, api } = Ct;
  const RANGES = [
    ["hook_seconds", "Length", 1, 4, 0.1, (v) => `${v.toFixed(1)} s (on whole beats)`],
    ["hook_shots", "Cuts", 1, 8, 1, (v) => `${v} shot${v === 1 ? "" : "s"}`],
    ["hook_punch", "Glitch on cuts", 0, 100, 5, (v) => `${v} %`],
  ];
  const CHECKS = [
    ["hook_teaser", "Flash what's coming"], ["hook_countdown", "Beat dots"],
    ["hook_progress", "Progress line"], ["hook_logo", "Logo over it"],
  ];
  const el = (tag, props = {}, ...kids) => {
    const n = Object.assign(document.createElement(tag), props);
    n.append(...kids);
    return n;
  };
  const panels = [];

  function create(root, { styles, onChange }) {
    const id = root.id;
    const style = el("select", { id: `${id}Style`, className: "full-select" },
      ...styles.map(([value, label]) => el("option", { value }, label)));
    const text = el("input", { id: `${id}Text`, className: "text-input", type: "text", maxLength: 60,
      placeholder: "The line on screen (empty = the song's name), e.g. wait for the drop" });
    const knobs = {};
    const hook = el("div");
    hook.append(el("div", { className: "control-group" }, el("label", { htmlFor: text.id }, "Hook line"), text));
    RANGES.forEach(([key, label, min, max, step, show]) => {
      const input = el("input", { type: "range", id: `${id}-${key}`, min, max, step });
      const value = el("span", { className: "fx-val" });
      knobs[key] = { input, show: () => { value.textContent = show(Number(input.value)); }, read: () => Number(input.value),
        write: (v) => { input.value = v; } };
      input.addEventListener("input", () => knobs[key].show());
      input.addEventListener("change", () => save(key));
      hook.append(el("div", { className: "control-group" }, el("label", { htmlFor: input.id }, `${label} `, value), input));
    });
    const row = el("div", { className: "edit-toggles" });
    CHECKS.forEach(([key, label]) => {
      const input = el("input", { type: "checkbox" });
      knobs[key] = { input, show: () => {}, read: () => input.checked, write: (v) => { input.checked = !!v; } };
      input.addEventListener("change", () => save(key));
      row.append(el("label", {}, input, ` ${label}`));
    });
    hook.append(row, el("p", { className: "fx-note" }, "These knobs are shared by the Edit and Snippets tabs."));
    root.append(el("div", { className: "control-group" }, style), hook);

    const sync = () => { hook.hidden = style.value !== "hook"; };
    style.addEventListener("change", () => { sync(); onChange(); });
    text.addEventListener("change", () => onChange());

    async function save(key) {
      try {
        await api("/api/brand/settings", { method: "PUT", body: { settings: { [key]: knobs[key].read() } } });
        await load();
      } catch (_) { /* the next load shows what was kept */ }
      onChange();
    }
    const panel = {
      get style() { return style.value; },
      set style(v) { style.value = [...style.options].some((o) => o.value === v) ? v : style.options[0].value; sync(); },
      get text() { return text.value; },
      set text(v) { text.value = v || ""; },
      fill(settings) { Object.entries(knobs).forEach(([key, k]) => { k.write(settings[key]); k.show(); }); },
    };
    panels.push(panel);
    sync();
    load();
    return panel;
  }

  async function load() {
    try {
      const b = await api("/api/brand");
      panels.forEach((p) => p.fill(b.settings));
    } catch (_) { /* ignore */ }
  }

  window.CtIntro = { create, load };
  document.addEventListener("ct:tab", (e) => { if (e.detail === "edit" || e.detail === "snippets") load(); });
})();
