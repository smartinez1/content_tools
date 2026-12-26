"""The "hook" intro: a short opening cut from the clip itself, shared by Edit exports and Snippets.

It is a moving version of the covers and the end card, so it belongs to them: near-black with a violet cast, a lot
of empty room, the logo small in the top right corner, one small lowercase line low down with a glow, a colour
fringe, scanlines and grain.
  * the clip is there from the first frame, dim, as if seen from a dark room,
  * it flicks to moments from later on (an open loop), on the beat, with the VHS tear the Snippets end with,
  * the line types itself in and trails off like the captions,
  * the last shot is the clip's own first frame coming up into the light, so the hand-over is seamless.
Cuts never come faster than three a second and nothing flashes (photosensitivity).
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from snippets import _date_font, transition_glitch
from video_fx import apply_chromatic_aberration, build_scanline_mask

MIN_SHOT = 0.34  # seconds: at most three cuts a second
DIM = 0.42  # how much of the picture's light the opening keeps
TINT = np.float32([1.14, 0.90, 1.00])  # BGR: the violet of the covers


def hook_seconds(settings: dict, bpm: float | None) -> float:
    """The wanted length, rounded to whole beats (at least two) when the tempo is known."""
    wanted = float(settings["hook_seconds"])
    if not bpm or bpm <= 0:
        return wanted
    beat = 60.0 / float(bpm)
    return max(2, int(wanted / beat + 0.5)) * beat


def shot_times(seconds: float, shots: int, bpm: float | None) -> list[float]:
    """The start of every shot (the first is 0): spread evenly, moved onto half beats when the tempo is known, and never
    closer than ``MIN_SHOT``."""
    n = max(1, min(int(shots), int(seconds / MIN_SHOT)))
    step = 30.0 / float(bpm) if bpm and bpm > 0 else 0.0
    out = [0.0]
    for i in range(1, n):
        t = seconds * i / n
        if step:
            t = round(t / step) * step
        if t - out[-1] >= MIN_SHOT - 1e-6 and seconds - t >= MIN_SHOT - 1e-6:
            out.append(t)
    return out


def _fit(frame: np.ndarray, w: int, h: int) -> np.ndarray:
    """``frame`` covering ``w`` x ``h`` (centre crop)."""
    fh, fw = frame.shape[:2]
    if (fw, fh) == (w, h):
        return frame
    s = max(w / fw, h / fh)
    nw, nh = max(w, int(round(fw * s))), max(h, int(round(fh * s)))
    big = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    x, y = (nw - w) // 2, (nh - h) // 2
    return big[y:y + h, x:x + w]


def _zoom(frame: np.ndarray, z: float) -> np.ndarray:
    if z <= 1.0005:
        return frame
    h, w = frame.shape[:2]
    m = np.float32([[z, 0, (1 - z) * w / 2], [0, z, (1 - z) * h / 2]])
    return cv2.warpAffine(frame, m, (w, h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def read_shots(video: Path, t0: float, t1: float, lengths: list[float], fps: float, w: int, h: int) -> list[list[np.ndarray]]:
    """One run of moving frames per shot, taken from the busiest moments of ``video`` between ``t0`` and ``t1`` and
    returned in the order they happen."""
    cap = cv2.VideoCapture(str(video))
    try:
        span = max(0.0, t1 - t0)
        candidates = []
        for i in range(max(8, 3 * len(lengths))):
            t = t0 + span * (0.12 + 0.8 * (i + 0.5) / max(8, 3 * len(lengths)))
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
            ok, frame = cap.read()
            if ok:
                small = cv2.resize(frame, (64, 64))
                candidates.append((float(small.std()), t))
        picked = sorted(t for _score, t in sorted(candidates, reverse=True)[:len(lengths)])
        shots = []
        for i, length in enumerate(lengths):
            run: list[np.ndarray] = []
            if picked:
                start = picked[i % len(picked)]
                cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
                src_fps = cap.get(cv2.CAP_PROP_FPS) or fps
                got, last = -1, None
                for k in range(max(1, int(round(length * fps)))):
                    want = int(k / fps * src_fps)
                    while got < want:
                        ok, frame = cap.read()
                        got += 1
                        if not ok:
                            got = want
                            break
                        last = frame
                    if last is not None:
                        run.append(_fit(last, w, h))
            shots.append(run or [np.zeros((h, w, 3), np.uint8)])
        return shots
    finally:
        cap.release()


def _first_frame(video: Path, w: int, h: int) -> np.ndarray:
    cap = cv2.VideoCapture(str(video))
    try:
        ok, frame = cap.read()
        return _fit(frame, w, h) if ok else np.zeros((h, w, 3), np.uint8)
    finally:
        cap.release()


def _font(text: str, px: int):
    if any(ord(c) > 0x2E7F for c in text):  # kana / kanji / hangul
        from covers import _cjk_font

        font = _cjk_font(px)
        if font is not None:
            return font
    return _date_font(px)


def text_layer(width: int, text: str, px: int) -> np.ndarray:
    """``text`` in small letter-spaced bold, one centred line, as a grey layer ``width`` wide (shrunk to fit)."""
    from PIL import Image, ImageDraw

    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    while True:
        fonts = [_font(c, px) for c in text]  # Helvetica, with a Japanese font for the kanji
        widths = [probe.textlength(c, font=f) for c, f in zip(text, fonts)]
        spacing = px * 0.08
        total = sum(widths) + spacing * max(0, len(text) - 1)
        if total <= width * 0.86 or px <= 10:
            break
        px = int(px * 0.92)
    canvas = Image.new("L", (width, px * 2), 0)
    draw = ImageDraw.Draw(canvas)
    x = (width - total) / 2
    for c, f, cw in zip(text, fonts, widths):
        draw.text((x, px * 1.3), c, fill=235, font=f, anchor="ls")
        x += cw + spacing
    return np.asarray(canvas)


def _typed(layer: np.ndarray, progress: float) -> np.ndarray:
    """``layer`` written from the left up to ``progress`` (0..1), its newest letters still faint (the captions'
    trailing dissolve)."""
    cols = np.nonzero(layer.max(axis=0))[0]
    if progress >= 1.0 or not len(cols):
        return layer
    x0, x1 = float(cols[0]), float(cols[-1])
    tail = max(1.0, (x1 - x0) * 0.3)
    head = x0 + (x1 - x0 + tail) * max(0.0, progress)
    ramp = np.clip((head - np.arange(layer.shape[1])) / tail, 0.0, 1.0).astype(np.float32)
    return (layer.astype(np.float32) * ramp[None, :]).astype(np.uint8)


def _glow(layer: np.ndarray, px: int, width: int) -> np.ndarray:
    """A grey text layer in the end card's CRT style (BGR: soft halo and colour fringe)."""
    grey = cv2.cvtColor(layer, cv2.COLOR_GRAY2BGR)
    soft = cv2.GaussianBlur(grey, (0, 0), sigmaX=max(1.0, px * 0.18))
    grey = cv2.max(grey, (soft.astype(np.float32) * 0.9).astype(np.uint8))
    return apply_chromatic_aberration(grey, shift_px=max(1, int(round(width / 700))))


def _logo_word(logo_path: Path | None, width: int) -> np.ndarray | None:
    """The logo cut to its visible word at the covers' size, as a float BGR picture to screen on."""
    if logo_path is None or not Path(logo_path).is_file():
        return None
    img = cv2.imread(str(logo_path), cv2.IMREAD_COLOR)
    if img is None:
        return None
    from covers import _trim_logo

    f = _trim_logo(np.clip((img.astype(np.float32) / 255.0 - 0.14) / 0.86, 0.0, 1.0))
    lw = max(2, int(width * 0.34))
    lh = max(2, int(round(f.shape[0] * lw / f.shape[1])))
    return cv2.resize(f, (lw, lh), interpolation=cv2.INTER_AREA)


def _screen(frame: np.ndarray, part: np.ndarray, x: int, y: int, opacity: float) -> None:
    """``part`` (float BGR 0..1) screened on ``frame`` with its top left at (x, y), in place."""
    h, w = frame.shape[:2]
    ph, pw = part.shape[:2]
    xs, ys, xe, ye = max(x, 0), max(y, 0), min(x + pw, w), min(y + ph, h)
    if xe <= xs or ye <= ys or opacity <= 0:
        return
    a = part[ys - y:ye - y, xs - x:xe - x] * min(1.0, opacity)
    base = frame[ys:ye, xs:xe].astype(np.float32) / 255.0
    frame[ys:ye, xs:xe] = ((1.0 - (1.0 - base) * (1.0 - a)) * 255.0).astype(np.uint8)


def _vignette(width: int, height: int) -> np.ndarray:
    y = np.linspace(-1.0, 1.0, height, dtype=np.float32)[:, None]
    x = np.linspace(-1.0, 1.0, width, dtype=np.float32)[None, :]
    return (1.0 - 0.55 * np.clip((x * x + y * y) - 0.25, 0.0, 1.0))[..., None]


def hook_frames(*, clip: Path, teaser: tuple[Path, float, float] | None, settings: dict, text: str, logo: Path | None,
                width: int, height: int, fps: float, seconds: float, bpm: float | None, seed: int = 7):
    """Yields the BGR frames of the hook intro that goes in front of ``clip``. ``teaser`` = (video, from, to) is where
    the teaser shots come from."""
    rng = np.random.default_rng(seed)
    n = max(1, round(seconds * fps))
    punch = float(settings["hook_punch"]) / 100.0
    times = shot_times(seconds, settings["hook_shots"], bpm)
    lengths = [b - a for a, b in zip(times, [*times[1:], seconds])]
    opening = _first_frame(clip, width, height)
    teasers = read_shots(*teaser, lengths[:-1], fps, width, height) if settings["hook_teaser"] and teaser and len(times) > 1 else []

    line = " ".join((text or "").lower().split())[:60]
    size = max(10, int(width * 0.05))
    layer = text_layer(width, line, size) if line else None
    mark = _logo_word(logo, width) if settings["hook_logo"] else None
    dots = 0
    beat = 60.0 / bpm if bpm and bpm > 0 else seconds / 4
    while beat < MIN_SHOT:
        beat *= 2
    if settings["hook_countdown"]:
        dots = min(4, max(1, int(seconds / beat + 0.01)))
    scan = build_scanline_mask(height, width, strength=0.12, spacing=3)
    vignette = _vignette(width, height)
    px = width / 1080.0

    for i in range(n):
        t = i / fps
        shot = max(k for k, start in enumerate(times) if start <= t + 1e-6)
        into = t - times[shot]
        hit = max(0.0, 1.0 - into / 0.16)  # 1 on the cut, gone 0.16 s later
        landing = shot == len(times) - 1
        p = min(1.0, into / max(1e-6, lengths[shot] - 1 / fps)) if landing else 0.0
        if p >= 1.0:  # the clip itself
            yield opening.copy()
            continue
        veil = 1.0 - p * p  # how much of the intro is still over the picture
        if shot < len(teasers):
            run = teasers[shot]
            frame = _zoom(run[min(len(run) - 1, int(round(into * fps)))], 1.04 + 0.05 * into)
        else:  # no teaser, or the landing: the clip's first frame, drifting back into place
            frame = _zoom(opening, 1.0 + 0.08 * (veil if landing else 1.0 - 0.3 * shot))
        dark = np.clip(frame.astype(np.float32) * vignette * (DIM * TINT) + (6.0, 2.0, 4.0), 0, 255)
        frame = (dark * veil + frame.astype(np.float32) * (1.0 - veil)).astype(np.uint8)
        if punch and hit > 0 and shot > 0:
            frame = transition_glitch(frame, 0.6 * punch * hit, rng)

        if mark is not None:  # where the covers have it
            _screen(frame, mark, width - mark.shape[1] - int(width * 0.06), int(height * 0.125), veil)
        base_y = int(height * 0.74)
        if layer is not None:
            typed = _glow(_typed(layer, t / max(1e-6, min(0.8, seconds * 0.55))), size, width)
            _screen(frame, typed.astype(np.float32) / 255.0, 0, base_y - int(size * 1.3), 0.92 * veil)
        if dots:  # one goes out on every beat
            lit = dots - min(dots - 1, int(t / beat))
            r = max(2, int(5 * px))
            for k in range(dots):
                x = int(width / 2 + (k - (dots - 1) / 2) * r * 6)
                level = int((225 if k < lit else 60) * veil + 0.5)
                cv2.circle(frame, (x, base_y + int(size * 1.5)), r, (level, level, level), -1, cv2.LINE_AA)
        if settings["hook_progress"]:
            y = base_y + int(size * 2.4)
            x0, x1 = int(width * 0.3), int(width * 0.7)
            end = x0 + int((x1 - x0) * (i + 1) / n)
            frame[y:y + max(1, int(2 * px)), x0:end] = int(200 * veil)

        grain = rng.normal(-2.5, 7.0, size=(height // 2 + 1, width // 2 + 1)).astype(np.float32)
        grain = cv2.resize(grain, (width, height), interpolation=cv2.INTER_NEAREST)[:, :, None]
        flicker = 1.0 + float(rng.normal(0.0, 0.025))
        lines = 1.0 - (1.0 - scan) * veil
        yield np.clip(frame.astype(np.float32) * lines * (1.0 + (flicker - 1.0) * veil) + grain * veil, 0, 255).astype(np.uint8)
