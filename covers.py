"""covers: still-image covers (single art, album art) made with the same Lo-Fi effect stack as the videos.

A cover is a square canvas: the picture placed on it (zoom / centre / inset on a black matte), an optional title
drawn on it, then ``video_fx.apply_fx_frame`` over everything, so the title gets the chromatic split and grain like
the picture does. A still has no music, so three levels stand in for the bands: *bass* drives the zoom bounce, the fog
pulse and the colour split, *mids* the glitch slices and *highs* the grain.

``render_cover`` is pure (path or array in, array out). The pixel-sized effect knobs are tuned for 1080 px and scale
with the canvas, so a 1080 px preview and a 3000 px export look the same.
"""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np

from video_fx import AestheticConfig, apply_fx_frame, build_fx_context

IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")
PREVIEW_SIZE = 1080
EXPORT_SIZES = (1500, 3000)


def _f(label, lo, hi, step, default, group, hint=""):
    return {"label": label, "min": lo, "max": hi, "step": step, "default": default, "group": group, "hint": hint}


# the cover's own knobs (the effects come from video_fx.AESTHETIC_SPECS)
FIELDS: dict[str, dict] = {
    "zoom": _f("Zoom", 1.0, 4.0, 0.05, 1.0, "picture", "Zoom into the picture"),
    "cx": _f("Centre X", 0.0, 1.0, 0.01, 0.5, "picture", "Which part of the picture stays in view"),
    "cy": _f("Centre Y", 0.0, 1.0, 0.01, 0.5, "picture"),
    "inset": _f("Picture size", 0.4, 1.0, 0.01, 1.0, "picture", "Below 1 the picture sits on a black matte, like a poster"),
    "inset_y": _f("Picture position", -0.5, 0.5, 0.01, 0.0, "picture", "Moves the inset picture up or down"),
    "title_size": _f("Size (% of the cover)", 2.0, 40.0, 0.5, 12.0, "title"),
    "title_x": _f("Position X", 0.0, 1.0, 0.01, 0.5, "title"),
    "title_y": _f("Position Y", 0.0, 1.0, 0.01, 0.1, "title"),
    "title_spacing": _f("Letter spacing", -0.1, 0.5, 0.01, 0.0, "title", "In fractions of the text size"),
    "title_blur": _f("Softness (px)", 0.0, 12.0, 0.5, 0.0, "title", "Blurs the title before the effects, like a soft print"),
    "title_opacity": _f("Opacity", 0.0, 1.0, 0.02, 0.92, "title"),
    "name_size": _f("Size (% of the cover)", 2.0, 40.0, 0.5, 6.0, "name"),
    "name_x": _f("Position X", 0.0, 1.0, 0.01, 0.5, "name"),
    "name_y": _f("Position Y", 0.0, 1.0, 0.01, 0.93, "name"),
    "name_spacing": _f("Letter spacing", -0.1, 0.5, 0.01, 0.1, "name", "In fractions of the text size"),
    "name_blur": _f("Softness (px)", 0.0, 12.0, 0.5, 0.0, "name", "Blurs the name before the effects, like a soft print"),
    "name_opacity": _f("Opacity", 0.0, 1.0, 0.02, 0.92, "name"),
    "logo_size": _f("Size (% of the width)", 5.0, 100.0, 1.0, 55.0, "logo"),
    "logo_x": _f("Position X", 0.0, 1.0, 0.01, 0.5, "logo"),
    "logo_y": _f("Position Y", 0.0, 1.0, 0.01, 0.1, "logo"),
    "logo_opacity": _f("Opacity", 0.0, 1.0, 0.02, 1.0, "logo"),
    "logo_cut": _f("Black cut", 0.0, 0.6, 0.01, 0.12, "logo", "Pushes the dark of the logo to pure black so it disappears"),
    "bass": _f("Bass", 0.0, 1.0, 0.02, 0.35, "levels", "Zoom bounce, fog pulse and colour-split pulse"),
    "mids": _f("Mids", 0.0, 1.0, 0.02, 0.0, "levels", "Glitch: horizontal slices shifted (0 = none)"),
    "highs": _f("Highs", 0.0, 1.0, 0.02, 0.4, "levels", "Extra grain on top of the base level"),
    "seed": _f("Variation", 0, 9999, 1, 7, "levels", "Another roll of the glitch slices and the grain"),
}
GROUPS = [
    {"id": "picture", "label": "Picture", "hint": "Zoom, framing, matte"},
    {"id": "title", "label": "Title", "hint": "Text drawn under the effects"},
    {"id": "name", "label": "Project name", "hint": "A second line of text (the name of the project)"},
    {"id": "logo", "label": "Logo", "hint": "The logo on top of the picture", "toggle": "logo_on"},
    {"id": "levels", "label": "Sound levels", "hint": "Stand in for the music: what the effects react to"},
]
TEXT_DEFAULTS = {"title": "", "title_color": "#f0ece0", "name": "", "name_color": "#f0ece0", "bg": "#000000",
                 "logo_on": False, "logo_path": "", "logo_screen": True}
# effects a still can't use (they need time): left out of the UI
EXCLUDED_FX_GROUPS = ("audio", "fps")


def default_settings() -> dict:
    data = {k: v["default"] for k, v in FIELDS.items()}
    data.update(TEXT_DEFAULTS)
    data["size"] = 3000
    data["fx"] = AestheticConfig().to_dict()
    return data


def _hex_bgr(value, fallback: str) -> tuple[int, int, int]:
    """``#rrggbb`` / ``#rgb`` as BGR; ``fallback`` (a valid colour) when ``value`` is not one."""
    for candidate in (value, fallback):
        text = str(candidate or "").strip().lstrip("#")
        if len(text) == 3:
            text = "".join(c * 2 for c in text)
        if len(text) == 6:
            try:
                return int(text[4:6], 16), int(text[2:4], 16), int(text[0:2], 16)
            except ValueError:
                pass
    return 0, 0, 0


def normalise(data: dict | None) -> dict:
    """``data`` (untrusted, may be partial) as a complete settings dict with every value clamped to its range."""
    data = data or {}
    out = default_settings()
    for name, spec in FIELDS.items():
        if name in data:
            try:
                value = float(data[name])
            except (TypeError, ValueError):
                continue
            value = min(spec["max"], max(spec["min"], value))
            out[name] = int(round(value)) if name == "seed" else value
    for key in ("title", "name"):
        out[key] = str(data.get(key, out[key]))[:200]
    for key in ("logo_on", "logo_screen"):
        if key in data:
            out[key] = bool(data[key])
    out["logo_path"] = str(data.get("logo_path") or "")[:500]
    for key in ("title_color", "name_color", "bg"):
        out[key] = "#%02x%02x%02x" % tuple(reversed(_hex_bgr(data.get(key), out[key])))
    try:
        out["size"] = int(min(4000, max(256, int(data.get("size", out["size"])))))
    except (TypeError, ValueError):
        pass
    fx = data.get("fx")
    out["fx"] = AestheticConfig.from_dict(fx if isinstance(fx, dict) else {}).to_dict()
    return out


def load_image(path: Path, background: tuple[int, int, int] = (0, 0, 0)) -> np.ndarray:
    """The picture as a BGR uint8 array, turned upright by its EXIF tag, transparency laid on ``background``."""
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = None
    try:
        img = ImageOps.exif_transpose(Image.open(path))
    except Exception as exc:
        raise ValueError(f"Cannot read the image {Path(path).name}: {exc}") from exc
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        base = Image.new("RGBA", img.size, (background[2], background[1], background[0], 255))
        img = Image.alpha_composite(base, img)
    rgb = np.asarray(img.convert("RGB"))
    return np.ascontiguousarray(rgb[:, :, ::-1])


def _place(image: np.ndarray, size: int, s: dict) -> np.ndarray:
    """The picture on a ``size`` square canvas: cropped square by zoom/centre, scaled to the inset, on the matte."""
    h, w = image.shape[:2]
    side = max(2.0, min(h, w) / s["zoom"])
    x0 = min(max(s["cx"] * w - side / 2, 0.0), w - side)
    y0 = min(max(s["cy"] * h - side / 2, 0.0), h - side)
    crop = image[int(round(y0)):int(round(y0 + side)), int(round(x0)):int(round(x0 + side))]
    inner = max(2, int(round(size * s["inset"])))
    interp = cv2.INTER_AREA if inner < crop.shape[0] else cv2.INTER_CUBIC
    crop = cv2.resize(crop, (inner, inner), interpolation=interp)
    canvas = np.zeros((size, size, 3), np.uint8)
    canvas[:] = _hex_bgr(s["bg"], "#000000")
    left = (size - inner) // 2
    top = int(round((size - inner) / 2 + s["inset_y"] * size))
    top = min(max(top, -(inner - 2)), size - 2)
    ys, ye = max(top, 0), min(top + inner, size)
    canvas[ys:ye, left:left + inner] = crop[ys - top:ye - top]
    return canvas


def _title_font(px: int):
    from PIL import ImageFont

    from lyrics_sync import _reference_font

    font = _reference_font("Helvetica", True, False)
    if font is not None:
        try:
            return font.font_variant(size=px)
        except Exception:
            pass
    try:
        return ImageFont.load_default(size=px)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


_CJK_FONT_SPEC = "sans-serif:lang=ja:bold"
_CJK_FALLBACKS = ("/System/Library/Fonts/ヒラギノ角ゴシック W7.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc",
                  "/Library/Fonts/Arial Unicode.ttf", "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/msgothic.ttc",
                  "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")


def _is_cjk(ch: str) -> bool:
    """Kanji, kana, hangul and full-width forms: what Helvetica has no glyphs for."""
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFE30 <= o <= 0xFE4F
            or 0xFF00 <= o <= 0xFFEF or 0x20000 <= o <= 0x2FA1F)


def _has_cjk_glyphs(font) -> bool:
    """True when ``font`` draws real kanji: a missing glyph is the same empty box for every character."""
    try:
        first, second = font.getmask("希"), font.getmask("望")
        if not any(bytes(first)):
            return False
        return first.size != second.size or bytes(first) != bytes(second)
    except Exception:
        return False


def _cjk_font(px: int):
    """A bold Japanese-capable font at ``px`` (fontconfig first, then well-known files), or None."""
    from PIL import ImageFont

    candidates: list[tuple[str, int]] = []
    try:
        out = subprocess.run(["fc-match", "-f", "%{file}\n%{index}", _CJK_FONT_SPEC], capture_output=True,
                             text=True, timeout=5).stdout.split("\n")
        if out and out[0].strip():
            candidates.append((out[0].strip(), int(out[1]) & 0xFFFF if len(out) > 1 and out[1].strip().isdigit() else 0))
    except Exception:
        pass
    candidates += [(path, 0) for path in _CJK_FALLBACKS]
    for path, index in candidates:
        try:
            font = ImageFont.truetype(path, px, index=index)
        except Exception:
            continue
        if _has_cjk_glyphs(font):
            return font
    return None


def draw_text(frame: np.ndarray, s: dict, prefix: str = "title") -> np.ndarray:
    """A text layer laid on ``frame`` (BGR): bold Helvetica, letter-spaced, optionally soft, centred on its position.
    ``prefix`` picks the layer: ``title`` or ``name`` (the name of the project)."""
    text = (s.get(prefix) or "").strip("\n")
    opacity = s[f"{prefix}_opacity"]
    if not text.strip() or opacity <= 0:
        return frame
    from PIL import Image, ImageDraw

    size = frame.shape[0]
    px = max(8, int(round(size * s[f"{prefix}_size"] / 100.0)))
    latin = _title_font(px)
    cjk = _cjk_font(px) if any(_is_cjk(ch) for ch in text) else None

    def font_of(ch):  # Helvetica has no kanji / kana: those letters come from a Japanese font
        return cjk if cjk is not None and _is_cjk(ch) else latin

    gap = s[f"{prefix}_spacing"] * px
    lines = text.split("\n")
    line_h = px * 1.12
    widths = []
    for line in lines:
        widths.append(sum(font_of(ch).getlength(ch) + gap for ch in line) - (gap if line else 0))
    try:
        ascent = latin.getmetrics()[0]
    except AttributeError:
        ascent = int(px * 0.8)
    layer = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(layer)
    top = s[f"{prefix}_y"] * size - line_h * len(lines) / 2
    for i, line in enumerate(lines):
        x = s[f"{prefix}_x"] * size - widths[i] / 2
        for ch in line:
            f = font_of(ch)
            # one baseline for every font, so Latin and Japanese letters sit on the same line
            draw.text((x, top + i * line_h + ascent), ch, font=f, fill=255, anchor="ls")
            x += f.getlength(ch) + gap
    alpha = np.asarray(layer, np.float32) / 255.0
    sigma = s[f"{prefix}_blur"] * size / PREVIEW_SIZE
    if sigma > 0.2:
        alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=sigma)
    alpha = (alpha * opacity)[..., None]
    color = np.array(_hex_bgr(s[f"{prefix}_color"], "#f0ece0"), np.float32)
    return np.clip(frame.astype(np.float32) * (1.0 - alpha) + color * alpha, 0, 255).astype(np.uint8)


def draw_title(frame: np.ndarray, s: dict) -> np.ndarray:
    return draw_text(frame, s, "title")


def _trim_logo(img: np.ndarray) -> np.ndarray:
    """The logo cut to what is visible (a wide black banner with the word on one side is centred on the word)."""
    peak = img.max(axis=2)
    top = float(peak.max())
    if top <= 0.05:
        return img
    ys, xs = np.nonzero(peak > 0.35 * top)
    if not len(ys):
        return img
    pad_y, pad_x = int(0.08 * (ys.max() - ys.min() + 1)), int(0.04 * (xs.max() - xs.min() + 1))
    h, w = peak.shape
    return img[max(0, ys.min() - pad_y):min(h, ys.max() + pad_y + 1), max(0, xs.min() - pad_x):min(w, xs.max() + pad_x + 1)]


def draw_logo(frame: np.ndarray, logo: np.ndarray | None, s: dict) -> np.ndarray:
    """The logo (BGR) on ``frame``. With ``logo_screen`` it is *screened* on: its black disappears and only the light
    part (the word) stays, after the black cut has pushed the logo's dark noise to pure black."""
    if not s["logo_on"] or logo is None or s["logo_opacity"] <= 0:
        return frame
    img = logo.astype(np.float32) / 255.0
    cut = s["logo_cut"]
    if s["logo_screen"]:
        if cut > 0:
            img = np.clip((img - cut) / (1.0 - cut), 0.0, 1.0)
        img = _trim_logo(img)
    size = frame.shape[0]
    w = max(2, int(round(size * s["logo_size"] / 100.0)))
    h = max(2, int(round(img.shape[0] * w / img.shape[1])))
    img = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA if w < img.shape[1] else cv2.INTER_CUBIC)
    x0, y0 = int(round(s["logo_x"] * size - w / 2)), int(round(s["logo_y"] * size - h / 2))
    xs, ys, xe, ye = max(x0, 0), max(y0, 0), min(x0 + w, size), min(y0 + h, size)
    if xe <= xs or ye <= ys:
        return frame
    part = img[ys - y0:ye - y0, xs - x0:xe - x0]
    base = frame[ys:ye, xs:xe].astype(np.float32) / 255.0
    op = s["logo_opacity"]
    out = 1.0 - (1.0 - base) * (1.0 - part * op) if s["logo_screen"] else base * (1.0 - op) + part * op
    result = frame.copy()
    result[ys:ye, xs:xe] = np.clip(out * 255.0, 0, 255).astype(np.uint8)
    return result


def effects_config(s: dict) -> AestheticConfig:
    """The effect settings for a still: no frame-rate decimation, and a glitch that always fires (its strength is the
    *mids* level)."""
    cfg = AestheticConfig.from_dict(s["fx"])
    return replace(cfg, framerate_decimate=False, glitch_probability=1.0, glitch_threshold=0.0, seed=int(s["seed"]))


def render_cover(image: np.ndarray, settings: dict | None, size: int | None = None,
                 logo: np.ndarray | None = None) -> np.ndarray:
    """The finished cover (BGR, ``size`` x ``size``) from a loaded ``image`` and ``settings`` (any partial dict).
    ``logo`` is the loaded logo picture, used when the settings turn the logo on."""
    s = normalise(settings)
    size = int(size or s["size"])
    frame = draw_text(draw_text(draw_logo(_place(image, size, s), logo, s), s, "title"), s, "name")
    cfg = effects_config(s)
    if not cfg.enabled:
        return frame
    ctx = build_fx_context(cfg, size, size, np.random.default_rng(cfg.seed), pool=1)
    return apply_fx_frame(frame, ctx, s["bass"], s["mids"], s["highs"])


# what the Save button can write; ``quality`` marks the formats where it matters
EXPORT_FORMATS = {
    "png": {"label": "PNG (lossless, the default)", "ext": "png", "quality": False},
    "jpg": {"label": "JPEG (small, for uploads)", "ext": "jpg", "quality": True},
    "webp": {"label": "WebP (small, 100 = lossless)", "ext": "webp", "quality": True},
    "tiff": {"label": "TIFF (lossless, for print)", "ext": "tif", "quality": False},
    "bmp": {"label": "BMP (uncompressed)", "ext": "bmp", "quality": False},
    "pdf": {"label": "PDF (for print)", "ext": "pdf", "quality": False},
}
PRINT_DPI = 300


def encode(frame: np.ndarray, kind: str = "jpg", quality: int = 92) -> bytes:
    """The picture (BGR) as the bytes of a ``kind`` file; an unknown kind is a PNG."""
    import io

    from PIL import Image

    kind = kind if kind in EXPORT_FORMATS else "png"
    quality = max(1, min(100, int(quality)))
    image = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    dpi = (PRINT_DPI, PRINT_DPI)
    buf = io.BytesIO()
    if kind == "jpg":
        image.save(buf, "JPEG", quality=quality, subsampling=0 if quality >= 90 else 2, optimize=True, dpi=dpi)
    elif kind == "webp":
        image.save(buf, "WEBP", quality=quality, lossless=quality >= 100, method=4)
    elif kind == "tiff":
        image.save(buf, "TIFF", compression="tiff_lzw", dpi=dpi)
    elif kind == "bmp":
        image.save(buf, "BMP")
    elif kind == "pdf":
        image.save(buf, "PDF", resolution=float(PRINT_DPI))
    else:
        image.save(buf, "PNG", compress_level=3, dpi=dpi)
    return buf.getvalue()


# ----- looks taken from the covers made so far (a starting point; every knob stays editable) -----

def _fx(**kw) -> dict:
    return {**AestheticConfig().to_dict(), **kw}


PRESETS = [
    {"id": "lofi", "label": "Lo-Fi default", "hint": "The video look, as is", "settings": {}},
    {"id": "snow", "label": "Snow wash", "hint": "First cover: cold violet wash, soft title in the corner",
     "settings": {"title_x": 0.74, "title_y": 0.1, "title_size": 13, "title_blur": 2.5, "bass": 0.3, "mids": 0.0, "highs": 0.3,
                  "fx": _fx(color_wash=True, wash_amount=1.0, wash_tint=1.3, fog_amount=0.9, fog_blur=11, fog_radius=0.3,
                            chromatic_aberration=True, ca_shift_px=2, fuzzed_glitch=False, crt_scanlines=False, noise_strength=0.4)}},
    {"id": "rain", "label": "Rain on glass", "hint": "Second cover: black matte, heavy colour split, glitch and grain",
     "settings": {"inset": 0.86, "inset_y": 0.07, "title_x": 0.5, "title_y": 0.09, "title_size": 11, "bass": 0.5, "mids": 0.6,
                  "highs": 0.6,
                  "fx": _fx(color_wash=True, wash_amount=0.9, fog_amount=0.7, fog_radius=0.4, chromatic_aberration=True,
                            ca_shift_px=6, ca_vertical_px=1, fuzzed_glitch=True, glitch_max_shift=24, glitch_max_slices=7,
                            crt_scanlines=True, scanline_strength=0.14, noise_strength=0.5)}},
]


def schema() -> dict:
    """What the UI needs: the cover's own knobs, the effect schema minus the music-only groups, the looks."""
    from video_fx import aesthetic_schema

    fx = aesthetic_schema()
    fx["groups"] = [g for g in fx["groups"] if g["id"] not in EXCLUDED_FX_GROUPS]
    fx["fields"] = {k: v for k, v in fx["fields"].items() if v["group"] not in EXCLUDED_FX_GROUPS}
    return {"defaults": default_settings(), "fields": FIELDS, "groups": GROUPS, "fx": fx, "presets": PRESETS,
            "sizes": list(EXPORT_SIZES),
            "formats": [{"id": k, **v} for k, v in EXPORT_FORMATS.items()]}
