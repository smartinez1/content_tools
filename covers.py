"""covers: still-image covers (single art, album art) made with the same Lo-Fi effect stack as the videos.

A cover is a square canvas: the picture placed on it (zoom / centre / inset on a black matte), an optional title
drawn on it, then ``video_fx.apply_fx_frame`` over everything, so the title gets the chromatic split and grain like
the picture does. A still has no music, so three levels stand in for the bands: *bass* drives the zoom bounce, the fog
pulse and the colour split, *mids* the glitch slices and *highs* the grain.

``render_cover`` is pure (path or array in, array out). The pixel-sized effect knobs are tuned for 1080 px and scale
with the canvas, so a 1080 px preview and a 3000 px export look the same.
"""

from __future__ import annotations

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
    "bass": _f("Bass", 0.0, 1.0, 0.02, 0.35, "levels", "Zoom bounce, fog pulse and colour-split pulse"),
    "mids": _f("Mids", 0.0, 1.0, 0.02, 0.0, "levels", "Glitch: horizontal slices shifted (0 = none)"),
    "highs": _f("Highs", 0.0, 1.0, 0.02, 0.4, "levels", "Extra grain on top of the base level"),
    "seed": _f("Variation", 0, 9999, 1, 7, "levels", "Another roll of the glitch slices and the grain"),
}
GROUPS = [
    {"id": "picture", "label": "Picture", "hint": "Zoom, framing, matte"},
    {"id": "title", "label": "Title", "hint": "Text drawn under the effects"},
    {"id": "levels", "label": "Sound levels", "hint": "Stand in for the music: what the effects react to"},
]
TEXT_DEFAULTS = {"title": "", "title_color": "#f0ece0", "bg": "#000000"}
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
    out["title"] = str(data.get("title", out["title"]))[:200]
    for key in ("title_color", "bg"):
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


def draw_title(frame: np.ndarray, s: dict) -> np.ndarray:
    """The title laid on ``frame`` (BGR): bold Helvetica, letter-spaced, optionally soft, centred on (title_x, title_y)."""
    text = (s.get("title") or "").strip("\n")
    if not text.strip() or s["title_opacity"] <= 0:
        return frame
    from PIL import Image, ImageDraw

    size = frame.shape[0]
    px = max(8, int(round(size * s["title_size"] / 100.0)))
    font = _title_font(px)
    gap = s["title_spacing"] * px
    lines = text.split("\n")
    line_h = px * 1.12
    widths = []
    for line in lines:
        widths.append(sum(font.getlength(ch) + gap for ch in line) - (gap if line else 0))
    layer = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(layer)
    top = s["title_y"] * size - line_h * len(lines) / 2
    for i, line in enumerate(lines):
        x = s["title_x"] * size - widths[i] / 2
        for ch in line:
            draw.text((x, top + i * line_h), ch, font=font, fill=255)
            x += font.getlength(ch) + gap
    alpha = np.asarray(layer, np.float32) / 255.0
    sigma = s["title_blur"] * size / PREVIEW_SIZE
    if sigma > 0.2:
        alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=sigma)
    alpha = (alpha * s["title_opacity"])[..., None]
    color = np.array(_hex_bgr(s["title_color"], "#f0ece0"), np.float32)
    return np.clip(frame.astype(np.float32) * (1.0 - alpha) + color * alpha, 0, 255).astype(np.uint8)


def effects_config(s: dict) -> AestheticConfig:
    """The effect settings for a still: no frame-rate decimation, and a glitch that always fires (its strength is the
    *mids* level)."""
    cfg = AestheticConfig.from_dict(s["fx"])
    return replace(cfg, framerate_decimate=False, glitch_probability=1.0, glitch_threshold=0.0, seed=int(s["seed"]))


def render_cover(image: np.ndarray, settings: dict | None, size: int | None = None) -> np.ndarray:
    """The finished cover (BGR, ``size`` x ``size``) from a loaded ``image`` and ``settings`` (any partial dict)."""
    s = normalise(settings)
    size = int(size or s["size"])
    frame = draw_title(_place(image, size, s), s)
    cfg = effects_config(s)
    if not cfg.enabled:
        return frame
    ctx = build_fx_context(cfg, size, size, np.random.default_rng(cfg.seed), pool=1)
    return apply_fx_frame(frame, ctx, s["bass"], s["mids"], s["highs"])


def encode(frame: np.ndarray, kind: str = "jpg", quality: int = 92) -> bytes:
    ok, buf = cv2.imencode(".png" if kind == "png" else ".jpg", frame,
                           [cv2.IMWRITE_JPEG_QUALITY, int(quality)] if kind != "png" else [cv2.IMWRITE_PNG_COMPRESSION, 3])
    if not ok:
        raise RuntimeError("Could not encode the cover.")
    return buf.tobytes()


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
            "sizes": list(EXPORT_SIZES)}
