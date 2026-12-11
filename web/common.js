// Helpers every tab script shares (loaded before them): DOM shortcuts, JSON fetch with readable errors,
// m:ss, the toggle-chip rows (Snippets transitions, logo card effects) and the song tempo/key line.
window.Ct = (() => {
  const $ = (id) => document.getElementById(id);

  function el(tag, props = {}, ...kids) {
    const node = Object.assign(document.createElement(tag), props);
    kids.forEach((k) => node.append(k));
    return node;
  }

  // fetch + JSON; objects are sent as JSON and a failure throws the server's `detail` message
  async function api(url, opts = {}) {
    const raw = opts.body instanceof File || typeof opts.body === "string" || opts.body === undefined;
    const res = await fetch(url, {
      ...opts,
      headers: !raw ? { "Content-Type": "application/json", ...(opts.headers || {}) } : opts.headers,
      body: !raw ? JSON.stringify(opts.body) : opts.body,
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(body.detail || `HTTP ${res.status}`);
    return body;
  }

  // 193 -> "3:13" (whole seconds)
  const dur = (sec) => {
    const t = Math.round(Number(sec) || 0);
    return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`;
  };

  let transitionList = null;
  // the Snippets transitions (static, glitch, CRT off, fade) as [{id, label}], fetched once
  const transitions = () => (transitionList ||= api("/api/transitions").then((d) => d.transitions));

  /**
   * A row of toggle chips inside `container`. `items` = [{id, label}], `selected` is a Set that is
   * updated in place; `onChange(id, on)` runs after each click.
   */
  function chips(container, items, selected, onChange = () => {}) {
    container.replaceChildren(...items.map((t) => {
      const chip = el("button", { type: "button", className: "chip" + (selected.has(t.id) ? " on" : ""), textContent: t.label });
      chip.dataset.id = t.id;
      chip.addEventListener("click", () => {
        if (selected.has(t.id)) selected.delete(t.id); else selected.add(t.id);
        chip.classList.toggle("on", selected.has(t.id));
        onChange(t.id, selected.has(t.id));
      });
      return chip;
    }));
  }

  // "Song 108 BPM · D minor (edited) · 2:16" from /api/library/songs/<id>/analysis
  function analysisLine(a) {
    return [
      a.bpm ? `Song ${a.bpm} BPM` : "Song tempo unclear",
      a.key ? `${a.key}${a.override?.key ? " (edited)" : ""}` : "key unknown",
      a.duration ? dur(a.duration) : null,
    ].filter(Boolean).join(" · ");
  }

  return { $, el, api, dur, transitions, chips, analysisLine };
})();
