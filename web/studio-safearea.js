// Studio: social safe area controls and the Instagram Reels overlay.
// Classic script: shares app.js's top-level names (loaded right after it, before the other tabs).
// ---------------------------------------------------------------------------
// Social safe area controls + Instagram Reels overlay
function reelsSvg() {
  const w = "#fff";
  const icon = (x, y, scale, paths) =>
    `<g transform="translate(${x - 12 * scale} ${y - 12 * scale}) scale(${scale})" fill="none" stroke="${w}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">${paths}</g>`;
  const count = (x, y, t) =>
    `<text x="${x}" y="${y}" fill="${w}" font-size="30" font-weight="600" text-anchor="middle">${t}</text>`;
  const nav = [108, 324, 540, 756, 972]
    .map((x, i) =>
      i === 2
        ? `<rect x="${x - 34}" y="1822" width="68" height="68" rx="16" fill="none" stroke="${w}" stroke-width="4"/><path d="M${x - 8} 1840l22 12-22 12z" fill="${w}"/>`
        : i === 4
          ? `<circle cx="${x}" cy="1856" r="30" fill="#777" stroke="${w}" stroke-width="3"/>`
          : `<circle cx="${x}" cy="1856" r="26" fill="none" stroke="${w}" stroke-width="4"/>`
    )
    .join("");
  return `
    <defs>
      <linearGradient id="rlTop" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#000" stop-opacity=".5"/><stop offset="1" stop-color="#000" stop-opacity="0"/></linearGradient>
      <linearGradient id="rlBot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".7"/></linearGradient>
    </defs>
    <rect x="0" y="0" width="1080" height="300" fill="url(#rlTop)"/>
    <rect x="0" y="1380" width="1080" height="540" fill="url(#rlBot)"/>
    <g font-family="Helvetica, Arial, sans-serif">
      <text x="70" y="76" fill="${w}" font-size="38" font-weight="700">9:41</text>
      <rect x="930" y="48" width="68" height="32" rx="9" fill="none" stroke="${w}" stroke-width="3"/>
      <rect x="936" y="54" width="48" height="20" rx="5" fill="${w}"/>
      <text x="48" y="190" fill="${w}" font-size="62" font-weight="700">Reels</text>
      ${icon(1010, 160, 4.2, '<rect x="3" y="7" width="18" height="13" rx="3"/><circle cx="12" cy="13.5" r="3.4"/><path d="M8 7l1.4-2.5h5.2L16 7"/>')}
      ${icon(985, 1090, 4.6, '<path d="M12 21s-7-4.5-9.5-9C.8 8.3 3 4.5 6.7 4.5c2 0 3.6 1 5.3 3 1.7-2 3.3-3 5.3-3 3.7 0 5.9 3.8 4.2 7.5C19 16.5 12 21 12 21z"/>')}
      ${count(985, 1170, "12.4K")}
      ${icon(985, 1262, 4.6, '<path d="M21 11.5a8.5 8.5 0 0 1-12.4 7.5L3 20.5l1.6-5A8.5 8.5 0 1 1 21 11.5z"/>')}
      ${count(985, 1342, "318")}
      ${icon(985, 1432, 4.6, '<path d="M22 3L2 10.5l7.5 3L12.5 21 22 3zM9.500 13.5L22 3"/>')}
      ${count(985, 1512, "2.1K")}
      ${icon(985, 1600, 4.6, '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>')}
      <rect x="945" y="1655" width="80" height="80" rx="18" fill="#444" stroke="${w}" stroke-width="5"/>
      <circle cx="96" cy="1540" r="50" fill="#555" stroke="${w}" stroke-width="4"/>
      <text x="170" y="1552" fill="${w}" font-size="42" font-weight="700">oto</text>
      <rect x="290" y="1512" width="160" height="60" rx="16" fill="none" stroke="${w}" stroke-width="3"/>
      <text x="370" y="1554" fill="${w}" font-size="32" font-weight="600" text-anchor="middle">Follow</text>
      <text x="48" y="1642" fill="${w}" font-size="38">new snippet out 20.11 &#127925; stream it everywhere</text>
      <text x="48" y="1692" fill="${w}" font-size="38" opacity=".75">... more</text>
      <rect x="48" y="1722" width="420" height="58" rx="29" fill="#fff" fill-opacity=".22"/>
      <text x="76" y="1762" fill="${w}" font-size="32">&#9835; Original audio</text>
      <rect x="0" y="1790" width="1080" height="130" fill="#000" fill-opacity=".92"/>
      ${nav}
    </g>`;
}

// YouTube player (1920x1080 reference): title bar, control bar with the progress line, branding
// watermark, and optionally the end-screen element layout (last 5-20 s of the video).
function youtubeSvg() {
  const w = "#fff";
  const end = document.getElementById("ytEndToggle")?.checked;
  const ico = (x, y, paths, sw = 3, sc = 1) =>
    `<g transform="translate(${x} ${y}) scale(${sc})" fill="none" stroke="${w}" stroke-width="${sw}" stroke-linecap="round" stroke-linejoin="round">${paths}</g>`;
  const dashed = (x, y, wd, ht, label, rx = 8) =>
    `<rect x="${x}" y="${y}" width="${wd}" height="${ht}" rx="${rx}" fill="#fff" fill-opacity=".08" stroke="${w}" stroke-width="3" stroke-dasharray="16 10"/>` +
    `<text x="${x + wd / 2}" y="${y + ht / 2 + 8}" fill="${w}" font-size="26" text-anchor="middle" opacity=".85">${label}</text>`;
  return `
    <defs>
      <linearGradient id="ytTop" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#000" stop-opacity=".65"/><stop offset="1" stop-color="#000" stop-opacity="0"/></linearGradient>
      <linearGradient id="ytBot" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".75"/></linearGradient>
    </defs>
    <rect x="0" y="0" width="1920" height="170" fill="url(#ytTop)"/>
    <rect x="0" y="880" width="1920" height="200" fill="url(#ytBot)"/>
    <g font-family="Roboto, Helvetica, Arial, sans-serif">
      <text x="56" y="82" fill="${w}" font-size="40" font-weight="500">espacio tiempo (2am)</text>
      ${ico(1700, 50, '<circle cx="12" cy="12" r="10"/><path d="M12 7v5l3 2"/>', 3)}
      ${ico(1800, 54, '<circle cx="12" cy="5" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="12" cy="19" r="1.4"/>', 4)}
      <rect x="48" y="1004" width="1824" height="6" rx="3" fill="#fff" fill-opacity=".3"/>
      <rect x="48" y="1004" width="640" height="6" rx="3" fill="#f00"/>
      <circle cx="688" cy="1007" r="13" fill="#f00"/>
      <path d="M62 1040l26 16-26 16z" fill="${w}"/>
      ${ico(122, 1038, '<path d="M3 9v6h4l5 4V5L7 9z"/><path d="M16 8a5 5 0 0 1 0 8"/>', 2.4, 1.4)}
      <text x="214" y="1068" fill="${w}" font-size="28">2:14 / 3:40</text>
      ${ico(1616, 1038, '<rect x="2" y="5" width="20" height="14" rx="3"/><path d="M6 11h4M14 11h4M6 15h8"/>', 2, 1.5)}
      ${ico(1690, 1038, '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>', 2, 1.5)}
      ${ico(1764, 1038, '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M12 12h6"/>', 2, 1.5)}
      ${ico(1830, 1038, '<path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"/>', 2, 1.5)}
      ${dashed(1748, 800, 124, 124, "logo", 62)}
      ${end ? dashed(96, 250, 640, 360, "video") + dashed(1184, 250, 640, 360, "video") + `<circle cx="960" cy="430" r="96" fill="#fff" fill-opacity=".08" stroke="${w}" stroke-width="3" stroke-dasharray="16 10"/><text x="960" y="438" fill="${w}" font-size="26" text-anchor="middle" opacity=".85">subscribe</text>` : ""}
    </g>`;
}

function renderReelsOverlay() {
  const showReels = reelsToggle.checked;
  const showBox = safeGuidesToggle.checked;
  reelsOverlay.hidden = !(showReels || showBox);
  if (reelsOverlay.hidden) return;
  let inner = showReels ? (FORMAT.id === "mobile" ? reelsSvg() : youtubeSvg()) : "";
  if (showBox) {
    const g = safeGeometry(safeState);
    inner += `<rect x="${safeState.sides}" y="${safeState.top}" width="${RW - 2 * safeState.sides}" height="${RH - safeState.top - safeState.bottom}" fill="none" stroke="#22d3ee" stroke-width="4" stroke-dasharray="22 14"/>`;
  }
  reelsOverlay.innerHTML = `<svg viewBox="0 0 ${RW} ${RH}" preserveAspectRatio="none">${inner}</svg>`;
  updateOverlay();
}
