#!/usr/bin/env python3
"""Local FastAPI web UI for lyrics synchronization, subtitle styling, and video rendering."""

import argparse
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote

import cv2
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio_analysis
import brand
import editor
import library
import media
from lyrics_sync import (
    DEFAULT_FORMAT,
    FORMATS,
    PROJECT_ROOT,
    SAFE_AREA_DEFAULT,
    SAFE_AREA_LIMITS,
    CaptionStyle,
    align_lyrics,
    build_ass,
    estimate_offset,
    find_ffmpeg,
    get_duration,
    get_format,
    has_audio,
    normalise_timings,
    parse_lyrics,
    parse_safe_area,
    render,
    safe_area_frame,
    safe_area_style,
)
from snippets import (
    MAX_SNIPPET_SECONDS,
    TRANSITION_LABELS,
    TRANSITIONS,
    SnippetConfig,
    build_end_card,
    detect_beats,
    render_snippet,
    render_snippet_frame,
    sync_to_beats,
)
from stitch_segments import (
    Cancelled as StitchCancelled,
)
from stitch_segments import (
    discover_groups,
    probe_video,
    stitch,
)
from video_fx import (
    AestheticConfig,
    aesthetic_schema,
    apply_fx_to_frame,
    process_video_lofi,
    render_fx_clip,
    render_fx_frame,
)

app = FastAPI(title="content_tools - Lyrics & Subtitles Studio")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

executor = ThreadPoolExecutor(max_workers=2)

# In-memory jobs tracking
jobs_lock = threading.Lock()
jobs = {}



def lib() -> library.Library:
    """The song library of the current project (evaluated per call so tests/--project-root can move it)."""
    return library.Library(PROJECT_ROOT)


def data_dir() -> Path:
    """App data that belongs to no song: presets, preview cache, preview copies."""
    d = lib().data_dir
    d.mkdir(parents=True, exist_ok=True)
    return d


def previews_dir() -> Path:
    d = data_dir() / "previews"
    d.mkdir(parents=True, exist_ok=True)
    return d


def presets_file() -> Path:
    return data_dir() / "presets.json"


def song_or_404(song_name: str | None) -> library.Song:
    song = lib().get(song_name)
    if song is None:
        raise HTTPException(status_code=404, detail=f"Song {song_name!r} is not in the library.")
    return song

# End-card logo for snippets (override with --logo)
DEFAULT_LOGO_STEM = "Gemini_Generated_Image_e6vvqpe6vvqpe6vv"


def default_logo(project_root: Path) -> Path:
    """The bundled end-card logo, tolerant of the extension it was saved with."""
    folder = project_root / "gemini_gens"
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        candidate = folder / f"{DEFAULT_LOGO_STEM}{ext}"
        if candidate.is_file():
            return candidate
    return folder / f"{DEFAULT_LOGO_STEM}.jpg"


LOGO_FILE = default_logo(PROJECT_ROOT)


def get_project_root() -> Path:
    return PROJECT_ROOT


def list_system_fonts() -> list[str]:
    """Discover installed system font families or return common fallbacks."""
    fonts = [
        "Helvetica",
        "Arial",
        "Futura",
        "Avenir",
        "Impact",
        "Trebuchet MS",
        "Verdana",
        "Georgia",
        "Times New Roman",
        "Courier New",
    ]
    try:
        res = subprocess.run(["fc-list", ":", "family"], capture_output=True, text=True, check=False)
        if res.returncode == 0:
            found = set()
            for line in res.stdout.splitlines():
                for part in line.split(","):
                    p = part.strip()
                    if p and not p.startswith("."):
                        found.add(p)
            if found:
                for f in sorted(found):
                    if f not in fonts:
                        fonts.append(f)
    except Exception:
        pass
    return fonts


def range_streaming_response(request: Request, file_path: Path, media_type: str = "video/mp4"):
    """Handle HTTP range requests for smooth HTML5 video scrubbing and seeking."""
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    file_size = file_path.stat().st_size
    range_header = request.headers.get("Range")

    if not range_header:
        return FileResponse(file_path, media_type=media_type)

    match = re.match(r"bytes=(\d+)-(\d*)", range_header)
    if not match:
        raise HTTPException(status_code=416, detail="Invalid Range header")

    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else file_size - 1

    if start >= file_size or end >= file_size or start > end:
        headers = {"Content-Range": f"bytes */{file_size}"}
        return Response(status_code=416, headers=headers)

    chunk_length = end - start + 1

    def iterfile():
        with open(file_path, "rb") as f:
            f.seek(start)
            remaining = chunk_length
            chunk_size = 1024 * 512
            while remaining > 0:
                read_len = min(remaining, chunk_size)
                data = f.read(read_len)
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_length),
        "Content-Type": media_type,
    }
    return StreamingResponse(iterfile(), status_code=206, headers=headers)


def _format_id(value) -> str:
    """Validated format id from a request (``None`` -> mobile)."""
    try:
        return get_format(value)["id"]
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


def _find_source(song_name: str | None, fmt: str = DEFAULT_FORMAT, video: str | None = None):
    """The source file of a video (by id), or of the format's default lyric video; None when missing."""
    song = lib().get(song_name)
    if song is None:
        return None
    v = song.video(video) if video else song.default_video(fmt)
    return song.video_source(v)


def _framed_path(song: library.Song, v: dict) -> Path | None:
    """Where the framed copy of an edit video lives: the recording trimmed, cropped (or fitted) to
    1080x1920 with no effects or lyrics, so the Studio and Look stage can treat it like any 9:16 video.
    The name carries a hash of the settings that shape the picture, so a changed crop gets a new copy."""
    src = song.video_source(v)
    if src is None:
        return None
    edit = v.get("edit") or {}
    shaping = {k: edit.get(k) for k in ("start", "end", "cx", "cy", "zoom", "region", "framing", "fit_y")}
    st = src.stat()
    key = hashlib.sha1(json.dumps([shaping, st.st_size, int(st.st_mtime)], sort_keys=True).encode()).hexdigest()[:10]
    return data_dir() / "proxies" / song.id / f"{v['id']}-{key}.mp4"


def _source_of(song: library.Song, v: dict | None) -> Path | None:
    """The file the stage plays for a video: its source, or (edit videos) the framed copy once made."""
    if v is None:
        return None
    if v.get("kind") == "edit":
        p = _framed_path(song, v)
        return p if p and p.is_file() else None
    return song.video_source(v)


def _lyric_vctx(song_name, video, fmt_value, what: str):
    """Like ``_vctx`` for endpoints that need a lyric video's source (an edit video is framed in the Edit tab)."""
    song, v, fmt = _vctx(song_name, video, fmt_value)
    if v is not None and v.get("kind") == "edit":
        raise HTTPException(status_code=400, detail=f"{what} works on lyric videos; this is an edit video (use the Edit tab).")
    return song, v, fmt


def _vctx(song_name: str | None, video: str | None = None, fmt_value=None):
    """``(song, video dict | None, format id)`` for a request. An explicit ``video`` id wins (and says
    the format); without one the format's default lyric video is meant."""
    song = song_or_404(song_name)
    if video:
        v = song.video(video)
        if v is None:
            raise HTTPException(status_code=404, detail=f"Video {video!r} is not in this song.")
        return song, v, v["format"]
    fmt = _format_id(fmt_value)
    return song, song.default_video(fmt), fmt


def default_look(fmt: str) -> dict:
    """The look a video starts with: the format's caption defaults, default effects, its safe-area habit."""
    f = FORMATS[fmt]
    return {
        "style": dict(f.get("caption_defaults") or {}) or None,
        "aesthetics": None,
        "captions": True,
        "safe_area": bool(f["safe_default_on"]),
        "preset": None,
    }


def look_of(v: dict | None, fmt: str) -> dict:
    """A video's saved look with every missing piece filled from the format's defaults."""
    base = default_look(fmt)
    saved = (v or {}).get("look") or {}
    return {**base, **{k: val for k, val in saved.items() if val is not None or k in ("preset",)}}


def _clean_look(raw, fmt: str) -> dict:
    """A look from the browser, validated: only known keys, styles and effects coerced by their
    dataclasses (so a look on disk is always loadable)."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {}
    if "style" in raw:
        if isinstance(raw["style"], dict):
            style = CaptionStyle.from_dict(raw["style"]).to_dict()
            style.pop("time_offset", None)  # per-video timing, not part of a look
            out["style"] = style
        else:
            out["style"] = None
    if "aesthetics" in raw:
        out["aesthetics"] = AestheticConfig.from_dict(raw["aesthetics"]).to_dict() if isinstance(raw["aesthetics"], dict) else None
    if "captions" in raw:
        out["captions"] = bool(raw["captions"])
    if "safe_area" in raw:
        try:
            parse_safe_area(raw["safe_area"], fmt)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        out["safe_area"] = raw["safe_area"] if isinstance(raw["safe_area"], (bool, dict)) else bool(raw["safe_area"])
    if "preset" in raw:
        out["preset"] = str(raw["preset"])[:120] if raw["preset"] else None
    return out


def _look_payload(payload: dict, v: dict | None, fmt: str):
    """``(style dict, aesthetics dict, safe_area payload)`` for a render-like request: whatever the
    request carries, otherwise the video's saved look."""
    look = look_of(v, fmt)
    style = payload["style"] if isinstance(payload.get("style"), dict) else (look["style"] or {})
    fx = payload["aesthetics"] if isinstance(payload.get("aesthetics"), dict) else (look["aesthetics"] or {})
    safe = payload["safe_area"] if "safe_area" in payload else look["safe_area"]
    return style, fx, safe


def _source_where(fmt: str = DEFAULT_FORMAT) -> str:
    return f"footage/ of the song (set as the {FORMATS[fmt]['label']} version in the Songs tab)"


@app.get("/api/songs")
def get_songs(format: str | None = None):
    """The songs of the library and what each one has for this format."""
    fmt = _format_id(format)
    songs = []
    for song in lib().songs():
        video = _source_of_format(song, fmt)
        rendered = song.lyric_video(fmt)
        songs.append(
            {
                "id": song.id,
                "name": song.name,
                "lyrics_path": str(song.lyrics) if song.lyrics else None,
                "video_path": str(video) if video else None,
                "wav_path": str(song.master) if song.master else None,
                "rendered_path": str(rendered) if rendered else None,
                "has_timings": song.timings is not None,
                "ready_to_preview": video is not None and song.lyrics is not None,
            }
        )
    return {"songs": songs, "format": fmt}


@app.get("/api/formats")
def get_formats():
    """Output formats the studio can edit: reference canvas, safe-area defaults and limits."""
    out = []
    for key, f in FORMATS.items():
        top, bottom, left, _ = f["safe_area"]
        out.append({
            "id": key,
            "label": f["label"],
            "ref_w": f["ref"][0],
            "ref_h": f["ref"][1],
            "subdir": f["subdir"],
            "safe_area": {"top": top, "bottom": bottom, "sides": left},
            "safe_limits": f["safe_limits"],
            "safe_default_on": f["safe_default_on"],
            "caption_defaults": f["caption_defaults"],
            "encode_profile": f["encode_profile"],
        })
    return {"formats": out, "default": DEFAULT_FORMAT}


@app.get("/api/fonts")
def get_fonts():
    return {"fonts": list_system_fonts(), "default": "Helvetica"}


@app.get("/api/timings/{song_name}")
def get_timings(song_name: str):
    """Retrieve existing aligned timings JSON or return 404."""
    song = song_or_404(song_name)
    candidate = song.timings
    if candidate:
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
            return {"timings": data, "path": str(candidate)}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to read timings: {e}")
    raise HTTPException(status_code=404, detail="No timings found for song")


@app.put("/api/timings/{song_name}")
def put_timings(song_name: str, payload: dict = Body(...)):
    """Persist user-edited line text/start/end and return the normalised result.

    Writes the exact file that /api/preview and /api/render read. The first save keeps the
    original alignment as ``<file>.bak`` so a bad edit (or a re-align) can be undone.
    """
    try:
        timings = normalise_timings(payload.get("timings"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not timings:
        raise HTTPException(status_code=400, detail="At least one non-empty line is required")

    song = song_or_404(song_name)
    target = song.timings_path
    backup = target.with_name(target.name + ".bak")
    if target.exists() and not backup.exists():
        shutil.copyfile(target, backup)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(json.dumps(timings, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(target)
    if song.data.get("timings") != song.rel(target):
        song.data["timings"] = song.rel(target)
        song.save()
    return {"timings": timings, "path": str(target)}


@app.get("/api/video/source/{song_name}")
def stream_source_video(song_name: str, request: Request, format: str | None = None, video: str | None = None):
    song, v, _ = _vctx(song_name, video, format)
    video = _source_of(song, v)
    if not video:
        raise HTTPException(status_code=404, detail="Source video not found")
    return range_streaming_response(request, video)


@app.get("/api/video/preview/{preview_id}")
def stream_preview_video(preview_id: str, request: Request):
    clip = previews_dir() / f"{preview_id}.mp4"
    if not clip.exists():
        raise HTTPException(status_code=404, detail="Preview clip not found")
    return range_streaming_response(request, clip)


@app.get("/api/video/rendered/{song_name}")
def stream_rendered_video(song_name: str, request: Request, format: str | None = None, video: str | None = None):
    song, v, _ = _vctx(song_name, video, format)
    clip = song.video_export(v)
    if clip is None:
        raise HTTPException(status_code=404, detail="Rendered video not found")
    return range_streaming_response(request, clip)


@app.get("/api/aesthetics")
def get_aesthetics():
    """Defaults plus the knob schema (groups, labels, ranges) the UI builds its controls from."""
    return aesthetic_schema()


_FX_FRAME_SLOTS = threading.BoundedSemaphore(2)


@app.post("/api/fx-frame")
def fx_frame(payload: dict = Body(...)):
    """Render one source frame with the Lo-Fi stack applied (JPEG) for fast knob tuning."""
    song, vid, fmt = _vctx(payload.get("song_name"), payload.get("video"), payload.get("format"))
    video = _source_of(song, vid)
    if not video:
        raise HTTPException(status_code=404, detail="Source video not found")
    try:
        time_sec = float(payload.get("time_sec", 0.0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="time_sec must be a number")
    _, fx_dict, safe_raw = _look_payload(payload, vid, fmt)
    cfg = AestheticConfig.from_dict(fx_dict or {})
    safe_area = _payload_safe_area({"safe_area": safe_raw if "safe_area" in payload or payload.get("video") else False}, fmt)
    ref = FORMATS[fmt]["ref"]
    apply_fx = bool(payload["apply_fx"]) if "apply_fx" in payload else bool((fx_dict or {}).get("enabled", True))
    try:
        # Sync endpoints run on a big thread pool; cap concurrent renders so slider spam can't
        # spawn a pile of ffmpeg/librosa jobs.
        with _FX_FRAME_SLOTS:
            frame = render_fx_frame(
                video,
                time_sec,
                cfg,
                frame_transform=(lambda f: safe_area_frame(f, safe_area, ref)) if safe_area else None,
                apply_fx=apply_fx,
            )
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to encode frame")
    return Response(content=buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/fx-clip")
def fx_clip(payload: dict = Body(...)):
    """A short, low-resolution animation (WebP, or GIF as a fallback) of the Lo-Fi stack so audio-reactive effects are visible."""
    song_name = payload.get("song_name")
    song, vid, fmt = _vctx(song_name, payload.get("video"), payload.get("format"))
    video = _source_of(song, vid)
    if not video:
        raise HTTPException(
            status_code=404,
            detail=f"No source video for '{song_name}'. Put '<song> - Compose.mp4' in {_source_where(fmt)}.",
        )
    try:
        start = float(payload.get("time_sec", 0.0))
        duration = float(payload.get("duration", 1.0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="time_sec and duration must be numbers")
    _, fx_dict, safe_raw = _look_payload(payload, vid, fmt)
    cfg = AestheticConfig.from_dict(fx_dict or {})
    safe_area = _payload_safe_area({"safe_area": safe_raw if "safe_area" in payload or payload.get("video") else False}, fmt)
    ref = FORMATS[fmt]["ref"]
    apply_fx = bool(payload["apply_fx"]) if "apply_fx" in payload else bool((fx_dict or {}).get("enabled", True))
    try:
        with _FX_FRAME_SLOTS:
            frames = render_fx_clip(
                video,
                start,
                min(max(duration, 0.2), 3.0),
                cfg,
                frame_transform=(lambda f: safe_area_frame(f, safe_area, ref)) if safe_area else None,
                apply_fx=apply_fx,
            )
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    from PIL import Image, features

    images = [Image.fromarray(cv2.cvtColor(f, cv2.COLOR_BGR2RGB)) for f in frames]
    frame_ms = max(20, int(round(1000.0 * min(max(duration, 0.2), 3.0) / len(frames))))
    buf = io.BytesIO()
    # Animated WebP is ~10x smaller than GIF for grainy footage and every current browser plays it
    # in an <img>; fall back to GIF only if this Pillow build lacks WebP.
    if features.check("webp"):
        fmt, mime, opts = "WEBP", "image/webp", {"quality": 60}
    else:
        fmt, mime, opts = "GIF", "image/gif", {"optimize": False}
    images[0].save(buf, format=fmt, save_all=True, append_images=images[1:], duration=frame_ms, loop=0, **opts)
    return Response(content=buf.getvalue(), media_type=mime, headers={"Cache-Control": "no-store"})


def _normalise_preset(raw) -> dict:
    """Presets are ``{"style": {...} | None, "aesthetics": {...} | None}``.

    A ``None`` half means "leave that part of the studio as it is" when the preset is applied.
    Older preset files stored a bare caption-style dict; those become style-only presets.
    """
    if not isinstance(raw, dict):
        return {"style": None, "aesthetics": None}
    if "style" in raw or "aesthetics" in raw:
        style, fx = raw.get("style"), raw.get("aesthetics")
    else:
        style, fx = raw, None
    if isinstance(style, dict):
        style = CaptionStyle.from_dict(style).to_dict()
        style.pop("time_offset", None)  # per-song timing, not part of a look
    else:
        style = None
    out = {
        "style": style,
        "aesthetics": AestheticConfig.from_dict(fx).to_dict() if isinstance(fx, dict) else None,
    }
    if raw.get("format") in FORMATS:  # the format the caption layout was made for
        out["format"] = raw["format"]
    return out


# Built-in FX looks (style left untouched). Values are overrides on top of AestheticConfig defaults.
FX_LOOK_PRESETS = {
    "FX · Original": {},
    "FX · Subtle": {
        "wash_amount": 0.5, "zoom_amount": 0.012, "fog_amount": 0.6, "ca_shift_px": 2,
        "glitch_probability": 0.2, "scanline_strength": 0.05, "noise_gain": 0.6, "target_fps": 24,
    },
    "FX · Faded Film": {
        "color_grade": True, "grade_fade": 28, "grade_contrast": 0.92, "grade_saturation": 0.8,
        "wash_amount": 0.4, "wash_tint_b": 4, "wash_tint_g": 6, "wash_tint_r": 14,
        "fog_amount": 0.5, "fog_haze": 0.25, "scanline_strength": 0.0, "noise_size": 2,
        "noise_strength": 0.45, "ca_shift_px": 1, "glitch_probability": 0.0, "target_fps": 24,
    },
    "FX · VHS Tape": {
        "ca_shift_px": 4, "ca_vertical_px": 2, "ca_pulse": 4, "scanline_strength": 0.18,
        "scanline_thickness": 2, "scanline_spacing": 5, "glitch_threshold": 0.3,
        "glitch_probability": 0.6, "glitch_max_slices": 9, "glitch_slice_height": 60,
        "glitch_swap_chance": 0.05, "noise_size": 2, "fog_haze": 0.15, "target_fps": 20,
    },
    "FX · Heavy Lo-Fi": {
        "wash_tint": 1.5, "zoom_amount": 0.05, "fog_amount": 1.2, "fog_blur": 14, "ca_shift_px": 6,
        "glitch_threshold": 0.35, "glitch_probability": 0.7, "glitch_max_shift": 40,
        "scanline_strength": 0.2, "noise_gain": 1.5, "target_fps": 12, "low_release": 120,
    },
}


def _builtin_presets() -> dict:
    """Presets that ship with the app: always present, never editable or deletable."""
    presets = {name: _normalise_preset(p) for name, p in _default_style_presets().items()}
    for name, overrides in FX_LOOK_PRESETS.items():
        presets[name] = {"style": None, "aesthetics": AestheticConfig.from_dict(overrides).to_dict()}
    return presets


def _read_user_presets() -> dict:
    """The presets saved by the user (built-in names in an old file are ignored)."""
    if not presets_file().exists():
        return {}
    try:
        stored = json.loads(presets_file().read_text(encoding="utf-8"))
    except Exception:
        return {}
    if not isinstance(stored, dict):
        return {}
    builtin = _builtin_presets()
    return {name: _normalise_preset(p) for name, p in stored.items() if name not in builtin}


def _write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _all_presets() -> dict:
    presets = {name: {**p, "builtin": True} for name, p in _builtin_presets().items()}
    presets.update({name: {**p, "builtin": False} for name, p in _read_user_presets().items()})
    return presets


def _clean_preset_name(name: str) -> str:
    name = (name or "").strip()
    if not name or len(name) > 80:
        raise HTTPException(status_code=400, detail="Preset name must be 1-80 characters")
    return name


@app.get("/api/presets")
def get_presets():
    return _all_presets()


def _default_style_presets() -> dict:
    default_presets = {
        "Lo-Fi Emo-Trap (Default)": CaptionStyle(
            font_name="Helvetica",
            font_size=48,
            box_width=680,
            lowercase=True,
            text_opacity=0.88,
            opacity_trailing=True,
            fade_in_ms=180,
            fade_out_ms=350,
        ).to_dict(),
        "Narrow Blocky Column": CaptionStyle(
            font_name="Helvetica",
            font_size=44,
            box_width=480,
            lowercase=True,
            text_opacity=0.85,
            opacity_trailing=True,
            margin_v=780,
        ).to_dict(),
        "Helvetica Modern Clean": CaptionStyle(
            font_name="Helvetica",
            font_size=48,
            box_width=800,
            lowercase=False,
            text_opacity=1.0,
            opacity_trailing=False,
        ).to_dict(),
        "Minimal Ghost Text": CaptionStyle(
            font_name="Helvetica",
            font_size=42,
            box_width=620,
            primary_color="#FFFFFF",
            secondary_color="#B0B0B0",
            text_opacity=0.75,
            outline=2.0,
            shadow=1.0,
            fade_in_ms=220,
            fade_out_ms=400,
            lowercase=True,
        ).to_dict(),
        "Bold Impact Pop": CaptionStyle(
            font_name="Impact",
            font_size=56,
            primary_color="#00FFAA",
            secondary_color="#FFFFFF",
            outline=5.0,
            shadow=3.0,
            pop_scale=20.0,
            lowercase=False,
        ).to_dict(),
    }
    return default_presets


@app.post("/api/presets/{preset_name}")
def save_preset(preset_name: str, data: dict = Body(...)):
    """Save ``{"style": {...}, "aesthetics": {...}}`` (a bare style dict is still accepted).
    Saving under an existing user preset's name overwrites it; built-in names are protected."""
    name = _clean_preset_name(preset_name)
    if name in _builtin_presets():
        raise HTTPException(status_code=400, detail="That is a built-in preset; choose another name")
    user = _read_user_presets()
    user[name] = _normalise_preset(data)
    _write_json_atomic(presets_file(), user)
    return {"status": "ok", "presets": _all_presets()}


@app.delete("/api/presets/{preset_name}")
def delete_preset(preset_name: str):
    if preset_name in _builtin_presets():
        raise HTTPException(status_code=400, detail="Built-in presets cannot be deleted")
    user = _read_user_presets()
    if preset_name not in user:
        raise HTTPException(status_code=404, detail="Preset not found")
    del user[preset_name]
    _write_json_atomic(presets_file(), user)
    return {"status": "ok", "presets": _all_presets()}


@app.post("/api/presets/{preset_name}/rename")
def rename_preset(preset_name: str, data: dict = Body(...)):
    new_name = _clean_preset_name(data.get("new_name", ""))
    builtin = _builtin_presets()
    if preset_name in builtin or new_name in builtin:
        raise HTTPException(status_code=400, detail="Built-in presets cannot be renamed or replaced")
    user = _read_user_presets()
    if preset_name not in user:
        raise HTTPException(status_code=404, detail="Preset not found")
    if new_name != preset_name and new_name in user:
        raise HTTPException(status_code=409, detail="A preset with that name already exists")
    # keep the list order: rebuild with the new key in the old slot
    user = {(new_name if k == preset_name else k): v for k, v in user.items()}
    _write_json_atomic(presets_file(), user)
    return {"status": "ok", "presets": _all_presets()}


# Per-song settings that are not part of a look (currently the global subtitle offset).
MAX_TIME_OFFSET = 5.0  # the studio's offset slider range


@app.get("/api/song-settings/{song_name}")
def get_song_settings(song_name: str, format: str | None = None, video: str | None = None):
    song, v, fmt = _vctx(song_name, video, format)
    return {"time_offset": _offset_of(song, fmt, v["id"] if v else None)}


@app.put("/api/song-settings/{song_name}")
def put_song_settings(song_name: str, data: dict = Body(...)):
    song, v, fmt = _vctx(song_name, data.get("video"), data.get("format"))
    try:
        offset = float(data.get("time_offset", 0.0))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="time_offset must be a number")
    if not math.isfinite(offset):
        raise HTTPException(status_code=400, detail="time_offset must be a number")
    offset = round(max(-MAX_TIME_OFFSET, min(MAX_TIME_OFFSET, offset)), 2)
    song.set_video_offset(v or song.ensure_default_video(fmt), offset)
    song.save()
    return {"time_offset": offset}


@app.post("/api/song-settings/{song_name}/detect-offset")
def detect_offset(song_name: str, data: dict = Body(default={})):
    """Measure how much later/earlier a format's video plays the song than the mobile video the
    lyrics were aligned on. Nothing is saved; the studio applies the result to the offset slider."""
    song, v, fmt = _vctx(song_name, data.get("video"), data.get("format"))
    ref_video = song.video(song.data.get("timings_ref")) or song.default_video(DEFAULT_FORMAT)
    if v is None or v is ref_video or (fmt == DEFAULT_FORMAT and not data.get("video")):
        raise HTTPException(status_code=400, detail="This is the video the lyrics were timed on; pick another one.")
    reference = song.video_source(ref_video)
    other = song.video_source(v)
    if not reference:
        raise HTTPException(status_code=404, detail=f"No mobile video for '{song_name}' to compare against.")
    if not other:
        raise HTTPException(status_code=404, detail=f"No {fmt} video for '{song_name}'.")
    try:
        result = estimate_offset(reference, other)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    result["reliable"] = result["confidence"] >= 0.15 and abs(result["offset"]) <= MAX_TIME_OFFSET
    return {**result, "format": fmt, "reference": reference.name, "other": other.name}


class Job:
    def __init__(self, job_type: str, song_name: str):
        self.id = uuid.uuid4().hex[:10]
        self.type = job_type
        self.song_name = song_name
        self.status = "queued"          # queued, running, completed, failed, cancelled
        self.progress = 0.0
        self.message = "Initializing..."
        self.output_url = None
        self.error = None
        self.result = None
        self.cancel_requested = False


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found")
        j = jobs[job_id]
        return {
            "id": j.id,
            "type": j.type,
            "song_name": j.song_name,
            "status": j.status,
            "progress": j.progress,
            "message": j.message,
            "output_url": j.output_url,
            "error": j.error,
            "result": j.result,
        }


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found")
        jobs[job_id].cancel_requested = True
        return {"status": "cancelling"}


@app.post("/api/align")
def start_align(payload: dict = Body(...)):
    song_name = payload.get("song_name")
    if not song_name:
        raise HTTPException(status_code=400, detail="song_name required")

    # Check everything up front so the user gets a precise message instead of a failed job.
    song, vid, fmt = _lyric_vctx(song_name, payload.get("video"), payload.get("format"), "Aligning")
    video = song.video_source(vid)
    lyrics_path = song.lyrics
    wav = song.master
    problems = []
    if not lyrics_path:
        problems.append("no lyrics yet (add them in the Songs tab)")
    if not video:
        problems.append(f"no {FORMATS[fmt]['label']} video (add one in the Songs tab)")
    if not video and not wav:
        problems.append("no audio to align either (add the song's master)")
    if problems:
        raise HTTPException(status_code=422, detail="Cannot align '" + song_name + "': " + "; ".join(problems) + ".")

    job = Job("align", song_name)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Loading audio & Whisper model..."
        try:
            lines = parse_lyrics(lyrics_path)
            if not lines:
                raise RuntimeError(
                    f"'{lyrics_path.name}' has no lyric lines. Lines must be under a [Section] header."
                )
            audio = video
            if not video or not has_audio(video):
                if not wav:
                    raise RuntimeError("Video has no audio and no WAV master found.")
                audio = wav

            job.message = "Aligning words with Whisper..."
            job.progress = 25.0
            aligned = align_lyrics(audio, lines, model_size="small", language="es")
            timings_path = song.timings_path
            timings_path.write_text(json.dumps(aligned, ensure_ascii=False, indent=2), encoding="utf-8")
            if vid:
                song.data["timings_ref"] = vid["id"]  # the video these timings were measured on
            song.data["timings"] = song.rel(timings_path)
            song.save()
            job.status = "completed"
            job.progress = 100.0
            job.message = "Alignment complete."
        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.message = f"Failed: {e}"

    executor.submit(run)
    return {"job_id": job.id}


MAX_PREVIEW_CLIPS = 12
_JOB_STEM = re.compile(r"^[0-9a-f]{10}(_sub)?$")


def prune_previews(keep: int = MAX_PREVIEW_CLIPS) -> None:
    """Delete the oldest generated preview clips (and their .ass files), keeping ``keep``.

    Only files named like job ids are touched, so anything else a user drops in the folder is safe.
    """
    try:
        clips = [p for p in previews_dir().glob("*.mp4") if _JOB_STEM.match(p.stem)]
        clips.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        for old in clips[keep:]:
            for leftover in previews_dir().glob(f"{old.stem}.*"):
                leftover.unlink(missing_ok=True)
    except OSError:
        pass  # pruning is best-effort; never block a preview on it


def _payload_safe_area(payload: dict, fmt: str = DEFAULT_FORMAT):
    """`safe_area` in a request: false = full frame, true = the format's default margins, or custom
    margins. Absent means "the format's habit" (mobile: on, youtube: off)."""
    try:
        return parse_safe_area(payload.get("safe_area", FORMATS[fmt]["safe_default_on"]), fmt)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/safe-area")
def get_safe_area():
    """Default margins and limits the studio's safe-area controls start from."""
    top, bottom, sides, _ = SAFE_AREA_DEFAULT
    return {"default": {"top": top, "bottom": bottom, "sides": sides}, "limits": SAFE_AREA_LIMITS}


@app.post("/api/preview")
def start_preview(payload: dict = Body(...)):
    song_name = payload.get("song_name")
    song, vid, fmt = _lyric_vctx(song_name, payload.get("video"), payload.get("format"), "Previews")
    style_dict, aesthetics_dict, safe_raw = _look_payload(payload, vid, fmt)
    apply_lofi = payload.get("apply_lofi", True)
    ref = FORMATS[fmt]["ref"]
    profile = FORMATS[fmt]["encode_profile"]
    safe_area = _payload_safe_area({"safe_area": safe_raw}, fmt)
    start_sec = float(payload.get("start_sec", 24.0))
    duration_sec = float(payload.get("duration_sec", 10.0))

    video = song.video_source(vid)
    if not video:
        raise HTTPException(status_code=404, detail="Source video not found")

    timings_path = song.timings
    if not timings_path:
        raise HTTPException(status_code=400, detail="Timings not found. Run alignment first.")

    prune_previews()
    job = Job("preview", song_name)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Generating subtitle file..."
        temp_sub_clip = None
        try:
            style = CaptionStyle.from_dict(style_dict)
            aligned = json.loads(timings_path.read_text(encoding="utf-8"))
            total_dur = get_duration(video)
            ass_text = build_ass(
                aligned, total_dur, width=ref[0], height=ref[1],
                style=safe_area_style(style, safe_area, ref),
            )

            temp_ass = previews_dir() / f"{job.id}.ass"
            temp_ass.write_text(ass_text, encoding="utf-8")

            out_clip = previews_dir() / f"{job.id}.mp4"
            ffmpeg = find_ffmpeg()

            if apply_lofi:
                temp_sub_clip = previews_dir() / f"{job.id}_sub.mp4"
                target_burn = temp_sub_clip
            else:
                target_burn = out_clip

            def on_progress(k, v):
                if k == "out_time_us":
                    cur_s = float(v) / 1_000_000
                    scale = 30.0 if apply_lofi else 100.0
                    job.progress = min(scale - 1.0, max(5.0, (cur_s / duration_sec) * scale))
                    job.message = f"Encoding subtitles ({job.progress:.0f}%)..."

            render(
                video,
                temp_ass,
                target_burn,
                ffmpeg,
                preview=(start_sec, duration_sec),
                on_progress=on_progress,
                cancel_check=lambda: job.cancel_requested,
                safe_area=safe_area,
                safe_area_ref=ref,
                encode_profile="youtube_intermediate" if (apply_lofi and profile) else profile,
            )

            # Stage 2: Audio-reactive Lo-Fi pipeline if enabled
            if apply_lofi:
                job.message = "Applying Lo-Fi Emo-Trap audio reactivity..."
                job.progress = 30.0
                cfg = AestheticConfig.from_dict(aesthetics_dict)

                def on_lofi_progress(pct, msg):
                    job.progress = 30.0 + (pct * 0.70)
                    job.message = msg

                # temp_sub_clip is already cut to [start_sec, start_sec + duration_sec] and
                # keeps its audio track, so analyse/mux audio from the clip itself. Using the
                # full source here read the audio from 0s of the song instead of the window.
                process_video_lofi(
                    temp_sub_clip,
                    out_clip,
                    config=cfg,
                    on_progress=on_lofi_progress,
                    cancel_check=lambda: job.cancel_requested,
                    encode_profile=profile,
                )

            job.status = "completed"
            job.progress = 100.0
            job.message = "Preview ready."
            job.output_url = f"/api/video/preview/{job.id}"
        except Exception as e:
            job.status = "cancelled" if job.cancel_requested else "failed"
            job.error = str(e)
            job.message = f"Error: {e}"
        finally:
            if temp_sub_clip and temp_sub_clip.exists():
                try:
                    temp_sub_clip.unlink()
                except Exception:
                    pass

    executor.submit(run)
    return {"job_id": job.id}


@app.post("/api/render")
def start_render(payload: dict = Body(...)):
    song_name = payload.get("song_name")
    song, vid, fmt = _lyric_vctx(song_name, payload.get("video"), payload.get("format"), "Renders")
    style_dict, aesthetics_dict, safe_raw = _look_payload(payload, vid, fmt)
    saved_fx = look_of(vid, fmt)["aesthetics"] or {}
    lofi_mode = bool(payload["lofi_mode"]) if "lofi_mode" in payload else bool(saved_fx.get("enabled", True))
    ref = FORMATS[fmt]["ref"]
    profile = FORMATS[fmt]["encode_profile"]
    final_out = song.lyric_output(vid) if vid else song.exports_dir(fmt) / f"{song.name} - lyrics.mp4"
    vdir = final_out.parent
    safe_area = _payload_safe_area({"safe_area": safe_raw}, fmt)

    video = song.video_source(vid)
    if not video:
        raise HTTPException(status_code=404, detail="Source video not found")

    timings_path = song.timings
    if not timings_path:
        raise HTTPException(status_code=400, detail="Timings not found. Run alignment first.")

    job = Job("render", song_name)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Preparing video export..."
        # Everything is written to scratch files first and only moved over the real output once
        # the whole job succeeded, so a cancelled/failed render can't clobber an earlier export.
        scratch_clean = final_out.with_name(f"{final_out.stem}.clean.part.mp4")
        scratch_out = final_out.with_name(f"{final_out.stem}.part.mp4")
        try:
            vdir.mkdir(parents=True, exist_ok=True)  # exports/<format>/ on the first render
            style = CaptionStyle.from_dict(style_dict)
            aligned = json.loads(timings_path.read_text(encoding="utf-8"))
            total_dur = get_duration(video)
            ass_text = build_ass(
                aligned, total_dur, width=ref[0], height=ref[1],
                style=safe_area_style(style, safe_area, ref),
            )

            final_ass = final_out.with_suffix(".ass")
            final_ass.write_text(ass_text, encoding="utf-8")

            ffmpeg = find_ffmpeg()
            target_burn = scratch_clean if lofi_mode else scratch_out

            def on_progress(k, v):
                if k == "out_time_us":
                    cur_s = float(v) / 1_000_000
                    scale = 25.0 if lofi_mode else 100.0
                    job.progress = min(scale - 1.0, max(2.0, (cur_s / total_dur) * scale))
                    job.message = f"Rendering subtitles ({job.progress:.1f}%)..."

            render(
                video,
                final_ass,
                target_burn,
                ffmpeg,
                on_progress=on_progress,
                cancel_check=lambda: job.cancel_requested,
                safe_area=safe_area,
                safe_area_ref=ref,
                encode_profile="youtube_intermediate" if (lofi_mode and profile) else profile,
            )

            # Stage 2: Full Lo-Fi Audio-Reactive processing pass
            if lofi_mode:
                job.message = "Starting Lo-Fi Emo-Trap processing pass..."
                job.progress = 25.0
                cfg = AestheticConfig.from_dict(aesthetics_dict)

                def on_lofi_progress(pct, msg):
                    job.progress = 25.0 + (pct * 0.75)
                    job.message = msg

                process_video_lofi(
                    scratch_clean,
                    scratch_out,
                    audio_source=video,
                    config=cfg,
                    on_progress=on_lofi_progress,
                    cancel_check=lambda: job.cancel_requested,
                    encode_profile=profile,
                )

            os.replace(scratch_out, final_out)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Export completed!"
            job.output_url = (f"/api/video/rendered/{quote(song.id)}?video={quote(vid['id'])}" if vid
                              else f"/api/video/rendered/{quote(song.id)}?format={fmt}")
        except Exception as e:
            job.status = "cancelled" if job.cancel_requested else "failed"
            job.error = str(e)
            job.message = f"Render failed: {e}"
        finally:
            for scratch in (scratch_clean, scratch_out):
                scratch.unlink(missing_ok=True)

    executor.submit(run)
    return {"job_id": job.id}


# Mount web assets
WEB_DIR = Path(__file__).resolve().parent / "web"
if WEB_DIR.exists():
    class NoCacheStatic(StaticFiles):
        """The UI files change with every update; make browsers revalidate instead of guessing."""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-cache"
            return response

    app.mount("/static", NoCacheStatic(directory=str(WEB_DIR)), name="static")


# ---------------------------------------------------------------------------
# Snippets: short promo cuts of the rendered "<song> - lyrics.mp4" with a transition + end card
# ---------------------------------------------------------------------------

SNIPPET_SUFFIX = " - lyrics.mp4"


def _snippets_dir(song: library.Song, fmt: str = DEFAULT_FORMAT) -> Path:
    return song.snippets_dir(fmt)


def _snippet_source(song_name: str, fmt: str = DEFAULT_FORMAT, video: str | None = None) -> Path | None:
    """The rendered video snippets are cut from: the selected video's export (a lyric render or an
    edit export), else the format's default lyric video."""
    song = lib().get(song_name)
    if song is None:
        return None
    v = song.video(video) if video else song.default_video(fmt)
    return song.video_export(v) if v else (song.lyric_video(fmt) if not video else None)


def _fmt_stamp(t: float) -> str:
    return f"{int(t // 60):02d}m{t % 60:05.2f}s"


def _source_of_format(song: library.Song, fmt: str) -> Path | None:
    """The source file of the format's default lyric video."""
    return song.video_source(song.default_video(fmt))


def _offset_of(song: library.Song, fmt: str, vid: str | None = None) -> float:
    """A video's subtitle offset: the video ``vid`` when named, else the format's default video."""
    return song.video_offset(song.video(vid) if vid else song.default_video(fmt))


def _snippet_beats(payload: dict, video: Path, cfg: SnippetConfig):
    """The beat grid snippets snap to: the one the Edit tab uses, following a tempo set by hand for the song."""
    owner = lib().get(payload.get("song_name") or "")
    a = (owner.analysis or {}) if owner else {}
    hint = a["bpm"] if (a.get("override") or {}).get("bpm") else None
    return detect_beats(video, cfg.start, cfg.end, hint, data_dir() / "beats")


def _snippet_request(payload: dict) -> tuple[Path, SnippetConfig, float]:
    """Validate a snippet request up front, so problems come back as a precise 4xx message."""
    song = payload.get("song_name") or ""
    owner = lib().get(song)
    v = owner.video(payload.get("video")) if owner and payload.get("video") else None
    fmt = v["format"] if v else _format_id(payload.get("format"))
    video = _snippet_source(song, fmt, payload.get("video"))
    if not video:
        raise HTTPException(
            status_code=404,
            detail=f"No rendered video for '{song}'. Render it in the Studio first.",
        )
    cfg = SnippetConfig.from_dict(payload.get("config") or {})
    duration = get_duration(video)
    if cfg.end <= cfg.start:
        raise HTTPException(status_code=422, detail="The end time must be after the start time.")
    if cfg.start >= duration:
        raise HTTPException(
            status_code=422, detail=f"Start {cfg.start:.2f}s is past the end of the video ({duration:.2f}s)."
        )
    if cfg.end > duration + 0.05:
        raise HTTPException(
            status_code=422, detail=f"End {cfg.end:.2f}s is past the end of the video ({duration:.2f}s)."
        )
    if cfg.clip_duration > MAX_SNIPPET_SECONDS:
        raise HTTPException(
            status_code=422, detail=f"Snippets are limited to {MAX_SNIPPET_SECONDS:.0f}s; this one is "
                                    f"{cfg.clip_duration:.1f}s."
        )
    if cfg.transition_duration > cfg.clip_duration:
        cfg.transition_duration = max(0.2, cfg.clip_duration)
    return video, cfg, duration


def _logo() -> Path | None:
    return LOGO_FILE if LOGO_FILE and Path(LOGO_FILE).is_file() else None


@app.get("/api/snippet-sources")
def snippet_sources(format: str | None = None, all: bool = False):
    """Rendered videos snippets can be cut from: one row per video that has an export. ``all`` lists
    every format (the header's video picker decides); otherwise only the given format's."""
    fmt = _format_id(format)
    songs = []
    for song in lib().songs():
        for f in (FORMATS if all else [fmt]):
            vids = [v for v in song.videos() if v.get("format") == f]
            rows = [(v, song.video_export(v)) for v in vids]
            if not any(r[1] for r in rows) and not song.default_video(f) and song.lyric_video(f):
                rows = [(None, song.lyric_video(f))]  # a render whose video entry is gone
            for v, video in rows:
                if video:
                    songs.append({"name": song.name, "video": v["id"] if v else None, "tag": v["tag"] if v else "main",
                                  "format": f, "duration": get_duration(video),
                                  "release_text": song.data.get("release_text")})
    return {
        "songs": songs,
        "transitions": [{"id": t, "label": TRANSITION_LABELS[t]} for t in TRANSITIONS],
        "defaults": SnippetConfig().to_dict(),
        "logo": str(_logo()) if _logo() else None,
    }


@app.get("/api/video/snippet-source/{song_name}")
def stream_snippet_source(song_name: str, request: Request, format: str | None = None, video: str | None = None):
    video = _snippet_source(song_name, _format_id(format), video)
    if not video:
        raise HTTPException(status_code=404, detail="Rendered video not found")
    return range_streaming_response(request, video)


@app.post("/api/snippet-frame")
def snippet_frame(payload: dict = Body(...)):
    """One frame of the snippet timeline (clip, transition or end card) as a JPEG."""
    video, cfg, _ = _snippet_request(payload)
    try:
        t = float(payload.get("time_sec", cfg.clip_duration + cfg.card_duration / 2))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="time_sec must be a number")
    try:
        with _FX_FRAME_SLOTS:
            frame = render_snippet_frame(video, t, cfg, _logo(), beats=_snippet_beats(payload, video, cfg))
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if not ok:
        raise HTTPException(status_code=500, detail="Failed to encode frame")
    return Response(content=buf.tobytes(), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def _snippet_job(kind: str, song: str, video: Path, cfg: SnippetConfig, out: Path,
                 fmt: str = DEFAULT_FORMAT, **render_kw):
    job = Job(kind, song)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Preparing snippet..."

        def progress(pct, msg):
            job.progress = pct
            job.message = msg

        try:
            render_snippet(
                video, out, cfg, logo_path=_logo(), on_progress=progress,
                cancel_check=lambda: job.cancel_requested, **render_kw,
            )
            job.status = "completed"
            job.progress = 100.0
            job.message = "Snippet ready." if kind == "snippet" else "Transition preview ready."
            job.output_url = (
                f"/api/video/snippet/{quote(out.name)}?format={fmt}&song={quote(song_or_404(song).id)}" if kind == "snippet"
                else f"/api/video/preview/{out.stem}"
            )
        except Exception as e:
            job.status = "cancelled" if job.cancel_requested else "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    executor.submit(run)
    return {"job_id": job.id}


@app.post("/api/snippet")
def start_snippet(payload: dict = Body(...)):
    video, cfg, _ = _snippet_request(payload)
    song = payload["song_name"]
    owner, v, fmt = _vctx(song, payload.get("video"), payload.get("format"))
    label = song if not v or v.get("tag") == "main" else f"{song} - {v['tag']}"
    out = _snippets_dir(owner, fmt) / f"{label} - snippet {_fmt_stamp(cfg.start)}-{_fmt_stamp(cfg.end)}.mp4"
    # 4K masters are cut at 1080p: the transitions are per-frame numpy work and a promo clip
    # does not need more.
    extra = {"max_width": 1920} if fmt != DEFAULT_FORMAT else {}
    out.parent.mkdir(parents=True, exist_ok=True)
    return _snippet_job("snippet", song, video, cfg, out, fmt=fmt, beats=_snippet_beats(payload, video, cfg), **extra)


@app.post("/api/snippet-preview")
def start_snippet_preview(payload: dict = Body(...)):
    """Fast, low-res render of just the ending (a little clip, the transition and the card)."""
    video, cfg, _ = _snippet_request(payload)
    prune_previews()
    # snap to the beat grid first: the window below must be measured on the final timeline
    beats = _snippet_beats(payload, video, cfg)
    cfg = replace(sync_to_beats(video, cfg, beats), beat_sync=False)
    lead = min(cfg.clip_duration, cfg.transition_duration + 1.0)
    window = (cfg.clip_duration - lead, cfg.total_duration)
    out = previews_dir() / f"{uuid.uuid4().hex[:10]}.mp4"
    return _snippet_job(
        "snippet-preview", payload["song_name"], video, cfg, out,
        window=window, max_width=540, preset="veryfast", crf=24,
        beats=beats,
    )


@app.get("/api/snippets")
def list_snippets(format: str | None = None, song: str | None = None, all: bool = False):
    fmt = _format_id(format)
    owners = [song_or_404(song)] if song else lib().songs()
    found = []
    for owner in owners:
        for f in (FORMATS if all else [fmt]):
            folder = _snippets_dir(owner, f)
            if folder.is_dir():
                found += [(owner, p, f) for p in folder.glob("*.mp4") if ".part" not in p.name]
    found.sort(key=lambda t: t[1].stat().st_mtime, reverse=True)
    return {"snippets": [
        {
            "name": p.name,
            "song": owner.name,
            "format": f,
            "url": f"/api/video/snippet/{quote(p.name)}?format={f}&song={quote(owner.id)}",
            "size_mb": round(p.stat().st_size / 1e6, 1),
        }
        for owner, p, f in found
    ]}


@app.get("/api/video/snippet/{name}")
def stream_snippet(name: str, request: Request, song: str, format: str | None = None):
    folder = _snippets_dir(song_or_404(song), _format_id(format)).resolve()
    path = (folder / name).resolve()
    if path.parent != folder or path.suffix != ".mp4" or not path.is_file():
        raise HTTPException(status_code=404, detail="Snippet not found")
    return range_streaming_response(request, path)


# ---------------- Stitch tab: join the ranges Oto can export ----------------

_PROBE_CACHE: dict[tuple, dict] = {}


def _probe_cached(ffmpeg: str, path: Path) -> dict:
    key = (str(path), path.stat().st_mtime_ns, path.stat().st_size)
    if key not in _PROBE_CACHE:
        if len(_PROBE_CACHE) > 400:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = probe_video(ffmpeg, path)
    return _PROBE_CACHE[key]


def _inside_project(value: str | None, default: Path) -> Path:
    """Resolve a path the browser sent, refusing anything outside the project."""
    root = PROJECT_ROOT.resolve()
    if not value:
        return default
    candidate = Path(value).expanduser()
    candidate = (candidate if candidate.is_absolute() else root / candidate).resolve()
    if candidate != root and root not in candidate.parents:
        raise HTTPException(status_code=400, detail="Path must be inside the project folder.")
    return candidate


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        return str(path)


def _compose_name(song: library.Song, target: str) -> str:
    return f"{song.name} - Compose 4K.mp4" if target == "youtube" else f"{song.name} - Compose.mp4"


@app.get("/api/stitch-sources")
def stitch_sources(song: str | None = None):
    owner = song_or_404(song)
    base = owner.oto_dir
    ffmpeg = find_ffmpeg()
    master = owner.master

    groups = []
    for name, files in (discover_groups(base) if base.is_dir() else []):
        try:
            infos = [_probe_cached(ffmpeg, f) for f in files]
        except RuntimeError:
            continue
        targets = {
            fmt: {
                "path": _rel(owner.footage_dir / _compose_name(owner, fmt)),
                "exists": (owner.footage_dir / _compose_name(owner, fmt)).is_file(),
                "current": _source_of_format(owner, fmt) is not None
                and _source_of_format(owner, fmt).name == _compose_name(owner, fmt),
            }
            for fmt in FORMATS
        }
        groups.append({
            "name": name,
            "seconds": round(sum(i["duration"] for i in infos), 2),
            "width": infos[0]["width"],
            "height": infos[0]["height"],
            "fps": infos[0]["fps"],
            "segments": [
                {
                    "name": f.name,
                    "path": _rel(f),
                    "url": f"/api/video/stitch?path={quote(_rel(f))}",
                    "seconds": round(i["duration"], 2),
                    "frames": i["frames"],
                    "width": i["width"],
                    "height": i["height"],
                    "fps": i["fps"],
                    "size_mb": round(f.stat().st_size / 1e6, 1),
                }
                for f, i in zip(files, infos)
            ],
            "targets": targets,
            "suggested_target": (
                "youtube" if library.classify_video(infos[0]["width"], infos[0]["height"]) == "youtube" else "mobile"
            ),
        })
    return {
        "song": owner.id,
        "folder": _rel(base),
        "groups": groups,
        "audio": (
            {"name": master.name, "seconds": round(get_duration(master), 2)} if master else None
        ),
        "defaults": {"audio_start": "auto", "reencode": False},
    }


@app.post("/api/stitch")
def start_stitch(payload: dict = Body(...)):
    owner = song_or_404(payload.get("song"))
    folder = owner.oto_dir
    group = (payload.get("group") or "").strip()
    if not group:
        raise HTTPException(status_code=400, detail="group required")

    found = dict(discover_groups(folder) if folder.is_dir() else []).get(group)
    if not found:
        raise HTTPException(status_code=404, detail=f"No .mp4 pieces for {group!r} in {_rel(folder)}")

    # The browser may send its own order (e.g. after reordering the list).
    order = payload.get("files")
    if order:
        by_name = {p.name: p for p in found}
        missing = [n for n in order if n not in by_name]
        if missing:
            raise HTTPException(status_code=400, detail="Unknown segment(s): " + ", ".join(missing))
        files = [by_name[n] for n in order]
    else:
        files = found
    if len(files) < 2:
        raise HTTPException(status_code=400, detail="Need at least two segments to join.")

    audio_path = None
    if payload.get("use_master", True) and owner.master:
        audio_path = owner.master
    elif payload.get("use_master") is True:
        raise HTTPException(status_code=404, detail="This song has no master audio yet.")

    raw_start = payload.get("audio_start") or 0
    if raw_start == "auto":
        audio_start = "auto"  # measured from the first piece while joining
    else:
        try:
            audio_start = float(raw_start)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="audio_start must be a number or 'auto'")
        if not math.isfinite(audio_start):
            raise HTTPException(status_code=400, detail="audio_start must be a number or 'auto'")
        audio_start = max(-MAX_TIME_OFFSET * 2, audio_start)

    target = payload.get("target") or "youtube"
    if target not in FORMATS:
        raise HTTPException(status_code=400, detail=f"Unknown format {target!r}")
    output = owner.footage_dir / _compose_name(owner, target)

    reencode = bool(payload.get("reencode"))
    job = Job("stitch", group)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Starting..."

        def progress(fraction, message):
            job.progress = round(fraction * 100, 1)
            job.message = message

        # Write next to the target and only move it into place on success, so a failed or
        # cancelled join never leaves a half-written file or destroys an existing video.
        scratch = output.with_name(f"{output.stem}.part.mp4")
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            result = stitch(
                files,
                scratch,
                audio=audio_path,
                audio_start=audio_start,
                reencode=reencode,
                on_progress=progress,
                cancel_check=lambda: job.cancel_requested,
            )
            os.replace(scratch, output)
            # the joined video becomes the song's version for that format
            fresh = library.Song(owner.folder)
            vid = fresh.video(payload.get("video")) if payload.get("video") else None
            if vid is not None and vid.get("format") == target and vid.get("kind") == "lyric":
                vid["source"] = fresh.rel(output)  # the selected video, when it is of that format
            else:
                fresh.set_video_source(fresh.ensure_default_video(target), fresh.rel(output))
            fresh.save()
            result["output"] = str(output)
            job.status = "completed"
            job.progress = 100.0
            job.message = (
                f"Done: {result['seconds']:.2f} s, {result['frames']} frames, "
                f"{result['width']}x{result['height']} @ {result['fps']:g} fps. "
                f"Now the song's {FORMATS[target]['label']} video."
            )
            if result["audio"] == "master" and result["audio_confidence"] is not None:
                job.message += (
                    f" Master aligned automatically ({result['audio_start']:+.3f} s, "
                    f"{result['audio_confidence']:.0%} match)."
                )
            if result["faded"] and result["audio"] != "master":
                job.message += " Warning: some pieces end with Oto's fade-out (use the song master as the sound)."
            job.output_url = f"/api/video/stitch?path={quote(_rel(output))}"
            job.result = result
        except StitchCancelled:
            scratch.unlink(missing_ok=True)
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            scratch.unlink(missing_ok=True)
            job.status = "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    executor.submit(run)
    return {"job_id": job.id, "output": _rel(output)}


@app.get("/api/video/stitch")
def stream_stitch(path: str, request: Request):
    target = _inside_project(path, PROJECT_ROOT / "missing.mp4")
    if target.suffix.lower() != ".mp4" or not target.is_file():
        raise HTTPException(status_code=404, detail="Stitched video not found")
    return range_streaming_response(request, target)


# ---------------------------------------------------------------------------
# Edit tab: quick edits of a song's footage (trim, 9:16 crop, sound) -> exports/mobile/edits/


def _proxy_path(song: library.Song, src: Path) -> Path:
    return data_dir() / "proxies" / f"{song.id} - {src.stem}.mp4"


def _edit_source(song: library.Song, value: str | None) -> Path:
    """A video of the song's footage/ folder named by the browser (path relative to the song)."""
    if not value:
        raise HTTPException(status_code=400, detail="path required")
    try:
        path = song.path(value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    footage = song.footage_dir.resolve()
    if (path is None or footage not in path.parents or path.suffix.lower() not in editor.VIDEO_EXTS
            or not path.is_file()):
        raise HTTPException(status_code=404, detail="Video not found in the song's footage.")
    return path


def _edit_playable(song: library.Song, src: Path) -> Path | None:
    """The file the browser can play: the video itself or its preview copy."""
    if src.suffix.lower() in editor.BROWSER_EXTS:
        return src
    proxy = _proxy_path(song, src)
    return proxy if proxy.is_file() else None


def _edit_candidates(song: library.Song) -> list[Path]:
    """Footage that can be edited: everything in footage/ except the Oto pieces and the song's own
    phone / YouTube versions."""
    skip = {c.resolve() for c in (_source_of_format(song, f) for f in FORMATS) if c}
    return [p for p in editor.list_recordings(song.footage_dir) if p.resolve() not in skip]


EDIT_KEYS = ("start", "end", "cx", "cy", "zoom", "region", "framing", "fit_y", "audio", "fade_in", "fade_out",
             "lyrics_nudge", "beat_lock", "beat_grid", "brand_logo_in", "brand_logo_out", "brand_tag")


def _edit_video(owner: library.Song, src: Path, create: bool = False) -> dict | None:
    """The ``edit`` video that works on this recording (made on first use when ``create``)."""
    rel = owner.rel(src)
    v = next((x for x in owner.videos() if x.get("kind") == "edit" and x.get("source") == rel), None)
    if v is None and create:
        v = owner.add_video("mobile", Path(rel).stem, rel, "edit", look={"captions": False, "safe_area": False}, edit={})
    return v


def _edit_view(v: dict | None) -> dict | None:
    """The flat settings dict the Edit tab and ``editor.normalise_settings`` speak, built from a video:
    its ``edit`` block plus the toggles of its look."""
    if not v:
        return None
    edit = v.get("edit") or {}
    look = look_of(v, "mobile")
    aes = look.get("aesthetics") or {}
    view = {k: edit[k] for k in EDIT_KEYS if k in edit}
    view.update({
        "fx": bool(aes.get("enabled")) if look.get("aesthetics") else False,
        "captions": bool(look.get("captions")),
        "safe_area": bool(look.get("safe_area")),
        "look": {"source": "preset" if look.get("preset") else "studio", "preset": look.get("preset") or "",
                 "style": look.get("style"), "aesthetics": look.get("aesthetics")},
    })
    return view


def _merged_edit_settings(owner: library.Song, src: Path, given: dict | None) -> dict:
    """What the request says, over what the video has saved (so a request may carry only a few keys)."""
    given = given if isinstance(given, dict) else {}
    base = _edit_view(_edit_video(owner, src)) or {}
    look = {**(base.get("look") or {}), **{k: val for k, val in (given.get("look") or {}).items() if val is not None}}
    return {**base, **given, "look": look}


@app.get("/api/edit-sources")
def edit_sources(song: str | None = None):
    owner = song_or_404(song)
    ffmpeg = find_ffmpeg()
    sources = []
    for f in _edit_candidates(owner):
        try:
            info = editor.probe(f, ffmpeg)
        except RuntimeError:
            continue
        rel = owner.rel(f)
        clip = owner.clip_for_file(rel) or {}
        ev = _edit_video(owner, f)
        playable = _edit_playable(owner, f)
        sources.append({
            "name": f.name,
            "path": rel,
            **info,
            "label": clip.get("label"),
            "video": ev["id"] if ev else None,
            "tag": ev["tag"] if ev else library.slug_tag(Path(rel).stem),
            "output_name": f"{owner.name} - {ev['tag'] if ev else library.slug_tag(Path(rel).stem)}",
            "size_mb": round(f.stat().st_size / 1e6, 1),
            "playable": playable is not None,
            "url": f"/api/edit-video?song={quote(owner.id)}&path={quote(rel)}" if playable else None,
            "settings": _edit_view(ev),
            "song_position": (ev or {}).get("edit", {}).get("song_position") if ev and ev.get("edit") else None,
        })
    return {
        "song": owner.id,
        "folder": _rel(owner.footage_dir),
        "inbox": _rel(lib().inbox_dir),
        "sources": sources,
        "master": owner.master.name if owner.master else None,
        "lyrics_ready": bool(owner.timings),
        "edit_defaults": owner.data.get("edit_defaults") or {},
        "mobile_offset": _offset_of(owner, DEFAULT_FORMAT, owner.data.get("timings_ref")),
        "output": _rel(owner.edits_dir),
        "out": {"width": editor.OUT_W, "height": editor.OUT_H, "fps": editor.OUT_FPS},
    }


@app.get("/api/edit-beats")
def edit_beats(song: str, path: str):
    """The beat grid of a recording (steady grid when the tempo is steady), cached on disk."""
    owner = song_or_404(song)
    src = _edit_source(owner, path)
    try:
        # a tempo the user corrected by hand wins over what the recording's sound suggests
        a = owner.analysis or {}
        hint = a["bpm"] if (a.get("override") or {}).get("bpm") else None
        return audio_analysis.beat_grid(src, data_dir() / "beats", hint)
    except Exception as e:  # no audio track, ffmpeg or librosa trouble
        raise HTTPException(status_code=422, detail=f"Could not find the beat: {e}")


_analysis_lock = threading.Lock()


def _song_analysis(owner: library.Song, refresh: bool = False) -> dict | None:
    """Tempo / key / length / loudness of the master: computed once, kept in song.json (``None``
    when the song has no master). Caches from before the loudness was measured are completed."""
    if not owner.master:
        return None
    with _analysis_lock:
        cached = None if refresh else owner.analysis
        if cached is None or "lufs" not in cached:
            try:
                fresh = audio_analysis.analyse_track(owner.master)
            except Exception as e:
                raise HTTPException(status_code=422, detail=f"Could not analyse the master: {e}")
            owner.set_analysis(fresh)
            cached = owner.analysis
    return cached


@app.get("/api/library/songs/{song_id}/analysis")
def song_analysis(song_id: str, refresh: bool = False):
    """Tempo, key and length of the song's master. Computed on first request, then kept in song.json."""
    owner = song_or_404(song_id)
    if not owner.master:
        raise HTTPException(status_code=404, detail="This song has no master yet.")
    return _song_analysis(owner, refresh)


@app.put("/api/library/songs/{song_id}/analysis")
def set_song_analysis(song_id: str, payload: dict = Body(...)):
    """Correct the detected tempo and/or key by hand (``null`` goes back to the detected value)."""
    owner = song_or_404(song_id)
    if not owner.master:
        raise HTTPException(status_code=404, detail="This song has no master yet.")
    _song_analysis(owner)
    changes = {}
    if "bpm" in payload:
        v = payload["bpm"]
        try:
            v = None if v in (None, "") else round(float(v), 2)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="bpm must be a number")
        if v is not None and not 30 <= v <= 300:
            raise HTTPException(status_code=400, detail="bpm must be between 30 and 300")
        changes["bpm"] = v
    if "key" in payload:
        v = payload["key"] or None
        if v is not None and not re.match(r"^([A-G]#?) (major|minor)$", str(v)):
            raise HTTPException(status_code=400, detail='key looks like "G major" or "E minor"')
        changes["key"] = v
    owner.set_override(**changes)
    return owner.analysis


# ---- producer tag + logo (one tag for every song) ----

def brand_dir() -> Path:
    d = data_dir() / "brand"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _brand_file() -> Path:
    return brand_dir() / "brand.json"


def _brand_state() -> dict:
    """``{"tag": Path | None, "name": str | None, "settings": {...}}`` from the project's brand folder."""
    try:
        raw = json.loads(_brand_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    name = raw.get("tag") if isinstance(raw, dict) else None
    tag = brand_dir() / name if name and "/" not in name and "\\" not in name else None
    if tag is not None and not tag.is_file():
        tag = None
    return {"tag": tag, "name": tag.name if tag else None,
            "settings": brand.clean_settings(raw.get("settings") if isinstance(raw, dict) else None)}


def _save_brand(tag_name: str | None, settings: dict) -> None:
    _write_json_atomic(_brand_file(), {"tag": tag_name, "settings": settings})


def _brand_for_song(owner: library.Song | None) -> dict:
    """What the tag does for this song: the key it moves to and the loudness it aims for."""
    st = _brand_state()
    a = _song_analysis(owner) if owner is not None and owner.master else None
    key = (a or {}).get("key")
    bpm = (a or {}).get("bpm")
    speed = brand.tempo_ratio(bpm, st["settings"]["tag_bpm"]) if st["settings"]["match_tempo"] else 1.0
    return {"state": st, "key": key, "lufs": (a or {}).get("lufs"), "shift": brand.semitones(key, st["settings"]),
            "target": brand.target_note(key), "bpm": bpm, "speed": speed}


@app.get("/api/brand")
def get_brand(song: str | None = None):
    owner = song_or_404(song) if song else None
    plan = _brand_for_song(owner)
    st = plan["state"]
    logo = _logo()
    return {
        "logo": logo.name if logo else None,
        "tag": {**brand.tag_info(st["tag"]), "url": "/api/brand/tag-audio"} if st["tag"] else None,
        "settings": st["settings"],
        "notes": list(brand.NOTES),
        "song": {"key": plan["key"], "target": plan["target"], "shift": plan["shift"], "lufs": plan["lufs"],
                 "bpm": plan["bpm"], "speed": round(plan["speed"], 3)} if owner else None,
        "transitions": [{"id": t, "label": TRANSITION_LABELS[t]} for t in TRANSITIONS],
    }


@app.put("/api/brand/tag")
async def upload_brand_tag(request: Request, filename: str):
    """Stream the producer tag to disk (replaces the old one, which goes to the trash)."""
    ext = Path(filename).suffix.lower()
    if ext not in brand.AUDIO_EXTS:
        raise HTTPException(status_code=400, detail=f"The tag must be an audio file ({', '.join(sorted(brand.AUDIO_EXTS))}).")
    name = "producer-tag" + ext
    target = brand_dir() / name
    scratch = target.with_name(f"producer-tag.part{ext}")
    size = 0
    try:
        with scratch.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The upload was empty.")
        old = _brand_state()["tag"]
        for stale in {old, target} - {None}:
            if stale.exists():
                _trash(stale)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    _save_brand(name, _brand_state()["settings"])
    return get_brand()


@app.delete("/api/brand/tag")
def delete_brand_tag():
    st = _brand_state()
    if st["tag"]:
        _trash(st["tag"])
    _save_brand(None, st["settings"])
    return get_brand()


@app.put("/api/brand/settings")
def put_brand_settings(payload: dict = Body(...)):
    st = _brand_state()
    _save_brand(st["name"], brand.clean_settings(payload.get("settings"), st["settings"]))
    return get_brand(payload.get("song"))


def _tag_for_song(owner: library.Song | None, plan: dict, dest: Path, music_lufs: float | None = None) -> dict:
    st = plan["state"]
    return brand.process_tag(st["tag"], dest, st["settings"], plan["key"],
                             music_lufs if music_lufs is not None else plan["lufs"], plan["bpm"])


@app.get("/api/brand/tag-audio")
def brand_tag_audio(song: str | None = None, processed: bool = False):
    """The tag as uploaded, or (``processed``) as it will sound for ``song``: its key, effects and level."""
    st = _brand_state()
    if not st["tag"]:
        raise HTTPException(status_code=404, detail="No producer tag yet.")
    if not processed:
        return FileResponse(st["tag"])
    owner = song_or_404(song) if song else None
    plan = _brand_for_song(owner)
    stamp = st["tag"].stat()
    digest = hashlib.sha1(json.dumps([st["name"], stamp.st_mtime_ns, st["settings"], plan["key"], plan["lufs"], plan["bpm"]],
                                     sort_keys=True).encode()).hexdigest()[:16]
    out = brand_dir() / "preview" / f"{digest}.wav"
    if not out.is_file():
        for old in out.parent.glob("*.wav") if out.parent.is_dir() else []:
            old.unlink(missing_ok=True)
        try:
            _tag_for_song(owner, plan, out)
        except (subprocess.CalledProcessError, RuntimeError) as e:
            raise HTTPException(status_code=422, detail=f"Could not process the tag: {e}")
    return FileResponse(out, media_type="audio/wav")


@app.get("/api/brand/card-preview")
def brand_card_preview(which: str = "start", song: str | None = None):
    """A small clip of the start or end logo card with its effects (and the tag for ``song`` when it sounds there)."""
    if which not in ("start", "end"):
        raise HTTPException(status_code=400, detail="which must be start or end")
    st = _brand_state()
    logo = _logo()
    if logo is None and not st["tag"]:
        raise HTTPException(status_code=404, detail="No logo picture and no tag to show.")
    owner = song_or_404(song) if song else None
    plan = _brand_for_song(owner)
    settings = st["settings"]
    stamp = [which, st["name"], st["tag"].stat().st_mtime_ns if st["tag"] else 0, settings, plan["key"], plan["bpm"],
             str(logo), logo.stat().st_mtime_ns if logo and logo.is_file() else 0, owner.data.get("release_text") if owner else ""]
    digest = hashlib.sha1(json.dumps(stamp, sort_keys=True, default=str).encode()).hexdigest()[:16]
    out = brand_dir() / "preview" / f"card-{digest}.mp4"
    if not out.is_file():
        out.parent.mkdir(parents=True, exist_ok=True)
        for old_file in out.parent.glob("card-*.mp4"):
            old_file.unlink(missing_ok=True)
        work = Path(tempfile.mkdtemp(prefix="brand_card_"))
        try:
            tag_wav = None
            if st["tag"] and settings["placement"] in (which, "both"):
                tag_wav = work / "tag.wav"
                _tag_for_song(owner, plan, tag_wav)
            tag_len = media.duration(tag_wav) if tag_wav else 0.0
            d_in, d_out = brand.card_seconds(settings, tag_len, settings["placement"], which == "start", which == "end")
            intro, outro = _render_cards(settings, logo, (owner.data.get("release_text") if owner else "") or "",
                                         360, 640, 30.0, d_in, d_out, work, tag_wav)
            os.replace(intro if which == "start" else outro, out)
        except RuntimeError as e:
            raise HTTPException(status_code=422, detail=str(e))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return FileResponse(out, media_type="video/mp4")


@app.get("/api/edit-video")
def stream_edit_video(song: str, path: str, request: Request):
    owner = song_or_404(song)
    src = _edit_source(owner, path)
    playable = _edit_playable(owner, src)
    if playable is None:
        raise HTTPException(status_code=404, detail="No preview copy yet (prepare it first).")
    return range_streaming_response(request, playable)


@app.post("/api/edit-proxy")
def start_edit_proxy(payload: dict = Body(...)):
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    job = Job("edit-proxy", src.stem)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Preparing a preview copy..."
        try:
            editor.browser_copy(src, _proxy_path(owner, src), cancel_check=lambda: job.cancel_requested)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Preview copy ready."
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = str(e)
            job.message = f"Error: {e}"

    executor.submit(run)
    return {"job_id": job.id}


def _edit_position(owner: library.Song, src: Path, start: float) -> dict | None:
    """Where the recording's in point sits in the song's master (cached on the clip while the in
    point and the master stay the same). ``None`` when the song has no master."""
    master = owner.master
    if master is None:
        return None
    ev = _edit_video(owner, src)
    cached = ((ev or {}).get("edit") or {}).get("song_position")
    if (isinstance(cached, dict) and cached.get("master") == master.name
            and abs(float(cached.get("at", -1)) - start) < 0.01):
        return cached
    found = editor.find_in_master(master, src, clip_start=start)
    entry = {"at": round(start, 3), "position": round(found["position"], 3),
             "confidence": round(found["confidence"], 3), "master": master.name}
    ev = _edit_video(owner, src, create=True)
    ev.setdefault("edit", {})["song_position"] = entry
    owner.save()
    return entry


def _master_lag(owner: library.Song) -> float:
    """How much later the master plays the song than the phone video the lyrics were timed on
    (measured once, cached in song.json)."""
    master, mobile = owner.master, _source_of_format(owner, "mobile")
    if master is None or mobile is None:
        return 0.0
    key = [master.name, mobile.name, master.stat().st_size, mobile.stat().st_size]
    slot = owner.data.setdefault("formats", {}).setdefault("mobile", {})
    cached = slot.get("master_lag")
    if isinstance(cached, dict) and cached.get("key") == key:
        return float(cached.get("value", 0.0))
    try:
        found = estimate_offset(mobile, master)
    except RuntimeError:
        return 0.0
    value = found["offset"] if found["confidence"] >= 0.15 and abs(found["offset"]) <= MAX_TIME_OFFSET else 0.0
    slot["master_lag"] = {"key": key, "value": value}
    owner.save()
    return value


def _edit_prepare(owner: library.Song, src: Path, info: dict, s: dict, scratch: Path, *,
                  start: float | None = None, length: float | None = None) -> dict:
    """Everything an export or a preview needs besides the picture maths: the song position (for the
    master's sound and the lyrics), the lyric subtitle file, the safe area and the effect config.
    ``start``/``length`` describe a window inside the selected range (previews)."""
    start = s["start"] if start is None else start
    length = (s["end"] - s["start"]) if length is None else length
    plan = {"entry": None, "master_position": None, "ass": None, "safe_area": None, "fx": None, "note": "",
            "lyric_offset": None}
    if s["captions"] and owner.master is None:
        raise HTTPException(status_code=400, detail="Lyrics need the song's master audio (add it in the Songs tab).")
    if s["captions"] and owner.timings is None:
        raise HTTPException(status_code=400, detail="This song has no lyric timings yet (run Re-align in the Studio).")
    if s["captions"] or s["audio"] == "master":
        entry = _edit_position(owner, src, s["start"])
        plan["entry"] = entry
        if entry and entry["confidence"] >= editor.MIN_CONFIDENCE:
            plan["master_position"] = entry["position"] + (start - s["start"])
            plan["note"] = f" Master matched at {entry['position']:.2f} s ({entry['confidence']:.0%})."
        elif s["captions"]:
            raise HTTPException(
                status_code=422,
                detail=f"No clear match with the master ({(entry or {}).get('confidence', 0):.0%}), so the "
                       "lyrics can't be placed. Try an in point where the song is audible.",
            )
        elif entry:
            plan["note"] = (f" The master did not match ({entry['confidence']:.0%}), so the recording's"
                            " own sound was used.")
    if s["safe_area"]:
        plan["safe_area"] = parse_safe_area(True, DEFAULT_FORMAT)
    if s["captions"]:
        offset = _offset_of(owner, DEFAULT_FORMAT) + _master_lag(owner) - plan["master_position"] + s["lyrics_nudge"]
        text = editor.lyrics_ass(owner.timings, s["look"]["style"], length, time_offset=offset,
                                 safe_area=plan["safe_area"], ref=FORMATS[DEFAULT_FORMAT]["ref"])
        plan["lyric_offset"] = offset
        plan["ass"] = scratch / "lyrics.ass"
        plan["ass"].write_text(text, encoding="utf-8")
    if s["fx"]:
        plan["fx"] = AestheticConfig.from_dict(s["look"]["aesthetics"] or {})
    return plan


def _http_detail(e: Exception) -> str:
    return str(getattr(e, "detail", None) or e)


@app.post("/api/edit-frame")
def edit_frame(payload: dict = Body(...)):
    """The frame at time ``t`` as the export draws it: crop or fit, safe area, lyrics and (with
    ``fx``) the Lo-Fi effects. ``crop: false`` gives the full source frame."""
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    plan_offset = None
    try:
        info = editor.probe(src)
        s = editor.normalise_settings(_merged_edit_settings(owner, src, payload), info)
        geo = editor.picture_geometry(s, info)
        try:
            t = float(payload.get("t", 0))
        except (TypeError, ValueError):
            t = 0.0
        t = max(0.0, min(t if math.isfinite(t) else 0.0, max(0.0, info["duration"] - 0.05)))
        if not payload.get("crop", True):
            jpeg = editor.frame_jpeg(src, t, None)
        else:
            with tempfile.TemporaryDirectory(prefix="edit_frame_") as tmp:
                plan = _edit_prepare(owner, src, info, s, Path(tmp))
                plan_offset = plan["lyric_offset"]
                jpeg = editor.frame_image(src, t, s, info, ass_file=plan["ass"], safe_area=plan["safe_area"],
                                          local_t=max(0.0, t - s["start"]))
            if plan["fx"] is not None:
                import numpy as np

                img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
                img = apply_fx_to_frame(img, src, t, plan["fx"], total=info["duration"], src_fps=info["fps"])
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
                if not ok:
                    raise RuntimeError("Could not encode the preview frame")
                jpeg = buf.tobytes()
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    headers = {
        "Cache-Control": "no-store",
        "X-Crop": ",".join(map(str, geo["rect"])),
        "X-Upscale": f"{geo['upscale']:.2f}",
    }
    if plan_offset is not None:
        state = editor.lyric_state(owner.timings, plan_offset, max(0.0, t - s["start"]))
        headers["X-Lyrics"] = "on" if state["active"] else "none"
        if state["next"] is not None:
            headers["X-Lyrics-Next"] = f"{state['next']:.2f}"
    return Response(content=jpeg, media_type="image/jpeg", headers=headers)


@app.post("/api/edit-match")
def edit_match(payload: dict = Body(...)):
    """Find where the recording's sound sits inside the song's master (whole master searched)."""
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    master = owner.master
    if master is None:
        raise HTTPException(status_code=400, detail="This song has no master audio yet.")
    try:
        at = float(payload.get("at", 0) or 0)
    except (TypeError, ValueError):
        at = 0.0
    try:
        found = editor.find_in_master(master, src, clip_start=max(0.0, at))
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    found["reliable"] = found["confidence"] >= editor.MIN_CONFIDENCE
    return found


@app.put("/api/edit-settings")
def put_edit_settings(payload: dict = Body(...)):
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        raise HTTPException(status_code=400, detail="settings required")
    ev = _edit_video(owner, src, create=True)
    ev["edit"] = {**{k: v for k, v in (ev.get("edit") or {}).items() if k not in EDIT_KEYS},
                  **{k: settings[k] for k in EDIT_KEYS if k in settings}}
    # the toggles (and a chosen preset / look, when the request carries one) go to the video's look
    look = look_of(ev, "mobile")
    saved = dict(ev.get("look") or {})
    given = settings.get("look") if isinstance(settings.get("look"), dict) else {}
    if isinstance(given.get("style"), dict):
        saved["style"] = _clean_look({"style": given["style"]}, "mobile").get("style")
    if isinstance(given.get("aesthetics"), dict):
        saved["aesthetics"] = _clean_look({"aesthetics": given["aesthetics"]}, "mobile")["aesthetics"]
    if "preset" in given:
        saved["preset"] = given.get("preset") or None
    if "captions" in settings:
        saved["captions"] = bool(settings["captions"])
    if "safe_area" in settings:
        saved["safe_area"] = bool(settings["safe_area"])
    if "fx" in settings:
        aes = dict(saved.get("aesthetics") or look.get("aesthetics") or AestheticConfig().to_dict())
        aes["enabled"] = bool(settings["fx"])
        saved["aesthetics"] = aes
    ev["look"] = saved
    try:
        info = editor.probe(src)
        region = editor.normalise_region(settings.get("region"), info["width"], info["height"])
        regions = owner.data.setdefault("edit_defaults", {}).setdefault("regions", {})
        size = f"{info['width']}x{info['height']}"
        if region == editor.normalise_region(None, info["width"], info["height"]):
            regions.pop(size, None)
        else:
            regions[size] = list(region)
    except RuntimeError:
        pass
    owner.save()
    return {"ok": True, "video": ev["id"]}


def _brand_plan(owner: library.Song, raw: dict) -> dict | None:
    """What to add around an edit: logo cards and the producer tag (all on unless the video says no).
    The tag needs a card to sound on, so a wanted tag brings its card along. ``None`` = nothing to add."""
    st = _brand_state()
    want_tag = bool(st["tag"]) and raw.get("brand_tag", True) is not False
    place = st["settings"]["placement"]
    logo = _logo()
    intro = (raw.get("brand_logo_in", True) is not False and logo is not None) or (want_tag and place in ("start", "both"))
    outro = (raw.get("brand_logo_out", True) is not False and logo is not None) or (want_tag and place in ("end", "both"))
    if not intro and not outro:
        return None
    return {"intro": intro, "outro": outro, "tag": want_tag}


def _render_cards(settings: dict, logo: Path | None, text_end: str, w: int, h: int, fps: float, d_in: float, d_out: float,
                  work: Path, tag_wav: Path | None = None) -> tuple[Path | None, Path | None]:
    """The start and end logo cards as finished pieces (picture, effects and the tag where it plays)."""
    fx = settings["fx_seconds"]
    place = settings["placement"]
    intro = outro = None
    if d_in:
        intro = brand.render_card(work / "intro.mp4", build_end_card(w, h, logo, ""), fps=fps, seconds=d_in,
                                  fx_in=settings["start_in"], fx_out=settings["start_out"], fx_seconds=fx,
                                  audio=tag_wav if place in ("start", "both") else None)
    if d_out:
        outro = brand.render_card(work / "outro.mp4", build_end_card(w, h, logo, text_end), fps=fps, seconds=d_out,
                                  fx_in=settings["end_in"], fx_out=settings["end_out"], fx_seconds=fx, seed=11,
                                  audio=tag_wav if place in ("end", "both") else None)
    return intro, outro


def _apply_brand(owner: library.Song, scratch: Path, result: dict, plan: dict, work: Path, job: "Job") -> str:
    """Wrap the finished edit in ``scratch`` with the logo cards and the song's version of the tag."""
    job.progress = 95.0
    job.message = "Preparing the tag..."
    info = editor.probe(scratch)
    w, h = info["width"], info["height"]
    settings = _brand_state()["settings"]
    tag_wav, note = None, ""
    if plan["tag"]:
        bp = _brand_for_song(owner)
        music = media.measure_lufs(scratch) if info["has_audio"] else None  # the clip as it ends up
        tag_wav = work / "tag.wav"
        done = _tag_for_song(owner, bp, tag_wav, music)
        note = (f" Tag {done['semitones']:+d} semitones"
                + (f" for {bp['key']}" if bp["key"] else "")
                + (f", tempo x{done['speed']:.2f}" if abs(done["speed"] - 1) > 0.005 else "")
                + f", {done['gain_db']:+.1f} dB.")
    d_in, d_out = brand.card_seconds(settings, media.duration(tag_wav) if tag_wav else 0.0, settings["placement"],
                                     plan["intro"], plan["outro"])
    job.progress = 96.0
    job.message = "Rendering the logo cards..."
    intro, outro = _render_cards(settings, _logo(), owner.data.get("release_text") or "", w, h, info["fps"], d_in, d_out,
                                 work, tag_wav)
    job.progress = 98.0
    job.message = "Joining the logo cards to the clip..."
    wrapped = work / "wrapped.mp4"
    brand.wrap_clip(scratch, wrapped, width=w, height=h, fps=info["fps"], seconds=info["duration"],
                    intro_video=intro, outro_video=outro, blend=settings["blend_seconds"])
    os.replace(wrapped, scratch)
    joins = bool(d_in) + bool(d_out)
    result["seconds"] = result["seconds"] + d_in + d_out - settings["blend_seconds"] * joins
    result["brand"] = {"intro": d_in, "outro": d_out}
    return " With the logo" + (" and tag" if tag_wav else "") + "." + note


def _edit_job(owner: library.Song, src: Path, info: dict, s: dict, job: "Job", scratch: Path, output: Path, *,
              start: float | None = None, length: float | None = None, preview: bool = False,
              brand_plan: dict | None = None):
    """Shared by the export and the preview: prepare, run ``editor.export`` into ``scratch`` and move it
    to ``output``. Returns ``(result, note)``."""
    work = Path(tempfile.mkdtemp(prefix="edit_job_"))
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        if s["captions"] or s["audio"] == "master":
            job.message = "Finding the song in the master..."
        plan = _edit_prepare(owner, src, info, s, work, start=start, length=length)
        if job.cancel_requested:
            raise editor.EditCancelled()

        def progress(fraction, message="Exporting..."):
            job.progress = round(fraction * 100, 1)
            job.message = f"{message} {job.progress:.0f}%"

        run_s = {**s, "start": s["start"] if start is None else start}
        if brand_plan and not preview and _brand_state()["settings"]["blend_seconds"] > 0:
            # a logo card blends into / out of the clip, which replaces the clip's own fade on that side
            if brand_plan["intro"]:
                run_s["fade_in"] = 0.0
            if brand_plan["outro"]:
                run_s["fade_out"] = 0.0
        run_s["end"] = run_s["start"] + (length if length is not None else s["end"] - s["start"])
        result = editor.export(
            src, scratch, run_s, info,
            master=owner.master if s["audio"] == "master" else None, master_position=plan["master_position"],
            on_progress=progress, cancel_check=lambda: job.cancel_requested,
            ass_file=plan["ass"], safe_area=plan["safe_area"], fx_config=plan["fx"],
            out_w=540 if preview else editor.OUT_W, out_h=960 if preview else editor.OUT_H, fast=preview,
        )
        note = plan["note"]
        if brand_plan and not preview:
            note += _apply_brand(owner, scratch, result, brand_plan, work, job)
        os.replace(scratch, output)
        return result, note
    finally:
        scratch.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)


@app.post("/api/edit-export")
def start_edit_export(payload: dict = Body(...)):
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    try:
        info = editor.probe(src)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    raw = _merged_edit_settings(owner, src, payload.get("settings"))
    s = editor.normalise_settings(raw, info)
    brand_plan = _brand_plan(owner, raw)
    if s["audio"] == "master" and owner.master is None:
        raise HTTPException(status_code=400, detail="This song has no master audio. Use the recording's sound.")
    if s["captions"] and owner.master is None:
        raise HTTPException(status_code=400, detail="Lyrics need the song's master audio (add it in the Songs tab).")
    ev = _edit_video(owner, src, create=True)
    owner.save()
    default_name = owner.edit_output(ev).stem
    name = re.sub(r"[^\w .()-]+", "_", (payload.get("name") or default_name).strip()) or "edit"
    output = owner.edits_dir / f"{name}.mp4"
    job = Job("edit", src.stem)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Starting..."
        scratch = output.with_name(f"{output.stem}.part.mp4")
        try:
            result, note = _edit_job(owner, src, info, s, job, scratch, output, brand_plan=brand_plan)
            job.status = "completed"
            job.progress = 100.0
            extras = ", ".join(x for x, on in (("Lo-Fi effects", result["fx"]), ("lyrics", result["captions"])) if on)
            job.message = (
                f"Done: {result['seconds']:.1f} s, {result['width']}x{result['height']} @ "
                f"{result['fps']} fps, sound from {result['audio']}." + (f" With {extras}." if extras else "") + note
            )
            if result["upscale"] > 1.5:
                job.message += f" Warning: the picture is enlarged {result['upscale']:.1f}x, it may look soft."
            job.output_url = f"/api/edit-output?song={quote(owner.id)}&name={quote(output.name)}"
            job.result = {**result, "output": _rel(output)}
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = _http_detail(e)
            job.message = f"Error: {job.error}"

    executor.submit(run)
    return {"job_id": job.id, "output": _rel(output)}


@app.post("/api/edit-preview")
def start_edit_preview(payload: dict = Body(...)):
    """A short low-resolution run of the whole pipeline (lyrics, effects) starting at ``at``."""
    owner = song_or_404(payload.get("song"))
    src = _edit_source(owner, payload.get("path"))
    try:
        info = editor.probe(src)
    except RuntimeError as e:
        raise HTTPException(status_code=422, detail=str(e))
    s = editor.normalise_settings(_merged_edit_settings(owner, src, payload.get("settings")), info)
    try:
        at = float(payload.get("at", s["start"]))
    except (TypeError, ValueError):
        at = s["start"]
    at = editor.clamp(at if math.isfinite(at) else s["start"], s["start"], max(s["start"], s["end"] - 0.5))
    length = round(min(float(payload.get("seconds") or 5.0), s["end"] - at, 15.0), 3)
    prune_previews()
    job = Job("edit-preview", src.stem)
    with jobs_lock:
        jobs[job.id] = job
    output = previews_dir() / f"{job.id}.mp4"

    def run():
        job.status = "running"
        job.message = "Starting..."
        try:
            _edit_job(owner, src, info, s, job, previews_dir() / f"{job.id}.part.mp4", output,
                      start=at, length=length, preview=True)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Preview ready."
            job.output_url = f"/api/video/preview/{job.id}"
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = _http_detail(e)
            job.message = f"Error: {job.error}"

    executor.submit(run)
    return {"job_id": job.id}


@app.get("/api/edit-output")
def stream_edit_output(song: str, name: str, request: Request):
    target = song_or_404(song).edits_dir / Path(name).name
    if target.suffix.lower() != ".mp4" or not target.is_file() or ".part." in target.name:
        raise HTTPException(status_code=404, detail="Export not found")
    return range_streaming_response(request, target)


def _lyric_clip_offset(owner: library.Song, src: Path, s: dict) -> dict:
    """What the stage needs to lay the song's lyrics on an edit video's framed copy: the offset (lyric
    times + offset = clip time) from the master match, or why that isn't possible."""
    if owner.master is None:
        return {"offset": None, "note": "The song has no master audio, so the lyrics can't be placed on this clip."}
    if owner.timings is None:
        return {"offset": None, "note": "The song has no lyric timings yet."}
    try:
        entry = _edit_position(owner, src, s["start"])
    except RuntimeError as e:
        return {"offset": None, "note": str(e)}
    if not entry or entry["confidence"] < editor.MIN_CONFIDENCE:
        return {"offset": None, "note": "No clear match with the master at the in point, so the lyrics can't be placed."}
    offset = (_offset_of(owner, DEFAULT_FORMAT, owner.data.get("timings_ref")) + _master_lag(owner)
              - entry["position"] + s["lyrics_nudge"])
    return {"offset": round(offset, 3), "note": ""}


@app.post("/api/video-prepare")
def prepare_video(payload: dict = Body(...)):
    """Make an edit video playable on the Studio / Look stage: its framed copy (a job, cached by the
    crop settings) and the lyric offset for clip time. Lyric videos are ready as they are."""
    song, v, _ = _vctx(payload.get("song"), payload.get("video"))
    if v is None:
        raise HTTPException(status_code=404, detail="No such video.")
    if v.get("kind") != "edit":
        return {"ready": song.video_source(v) is not None, "kind": "lyric", "key": None, "offset": None}
    src = song.video_source(v)
    if src is None:
        raise HTTPException(status_code=404, detail="The recording of this edit video is missing.")
    info = editor.probe(src)
    s = editor.normalise_settings(_merged_edit_settings(song, src, None), info)
    out = _framed_path(song, v)
    lyric = _lyric_clip_offset(song, src, s)
    base = {"kind": "edit", "key": out.stem, "offset": lyric["offset"], "offset_note": lyric["note"],
            "length": round(s["end"] - s["start"], 2)}
    if out.is_file():
        return {**base, "ready": True}
    job = Job("video-prepare", v["id"])
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Framing the clip for the stage..."
        scratch = out.with_name(f"{out.stem}.part.mp4")
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            for old in out.parent.glob(f"{v['id']}-*.mp4"):  # a changed crop leaves old copies behind
                if ".part." not in old.name:
                    old.unlink(missing_ok=True)
            plain = {**s, "captions": False, "fx": False, "safe_area": False, "audio": "recording", "fps": 30,
                     "fade_in": 0.0, "fade_out": 0.0}

            def progress(fraction, message="Framing"):
                job.progress = round(fraction * 100, 1)
                job.message = f"{message} {job.progress:.0f}%"

            editor.export(src, scratch, plain, info, on_progress=progress, cancel_check=lambda: job.cancel_requested,
                          fast=True)
            os.replace(scratch, out)
            job.status = "completed"
            job.progress = 100.0
            job.message = "Ready."
        except editor.EditCancelled:
            job.status = "cancelled"
            job.message = "Stopped."
        except Exception as e:
            job.status = "failed"
            job.error = _http_detail(e)
            job.message = f"Error: {job.error}"
        finally:
            scratch.unlink(missing_ok=True)

    executor.submit(run)
    return {**base, "ready": False, "job_id": job.id}


# ---------------------------------------------------------------------------
# Songs tab: the library (songs/<name>/, inbox/)

_INFO_CACHE: dict[tuple, dict] = {}
MEDIA_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm",
               ".mkv": "video/mp4", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac",
               ".m4a": "audio/mp4"}


def _media_info(path: Path) -> dict:
    """Size/fps/duration of a video (header only, cached by mtime)."""
    st = path.stat()
    key = (str(path), st.st_mtime_ns, st.st_size)
    if key not in _INFO_CACHE:
        if len(_INFO_CACHE) > 500:
            _INFO_CACHE.clear()
        try:
            _INFO_CACHE[key] = editor.probe(path)
        except RuntimeError:
            _INFO_CACHE[key] = {"width": 0, "height": 0, "fps": 0, "duration": 0.0, "has_audio": False}
    return _INFO_CACHE[key]


def _file_row(song: library.Song, path: Path) -> dict:
    row = {"name": path.name, "path": song.rel(path), "size_mb": round(path.stat().st_size / 1e6, 1)}
    if path.suffix.lower() in library.VIDEO_EXTS:
        info = _media_info(path)
        row.update(width=info["width"], height=info["height"], fps=info["fps"], duration=round(info["duration"], 2),
                   guess=library.classify_video(info["width"], info["height"], path.name))
    return row


def _trash(path: Path) -> Path:
    """Nothing is deleted from the app: files go to .content_tools/trash/."""
    dst = data_dir() / "trash" / f"{time.strftime('%Y%m%d-%H%M%S')} - {path.name}"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(dst))
    return dst


def _inbox_file(rel: str | None) -> Path:
    root = lib().inbox_dir.resolve()
    target = (root / (rel or "")).resolve()
    if not rel or root not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="That file is not in the inbox.")
    return target


def _video_row(song: library.Song, v: dict) -> dict:
    src = song.video_source(v)
    out = song.video_export(v)
    return {
        "id": v["id"], "tag": v["tag"], "format": v["format"], "kind": v.get("kind", "lyric"),
        "source": v.get("source"), "source_ok": src is not None,
        "label": f"{song.name} · {FORMATS[v['format']]['label'].split()[0].lower()} · {v['tag']}",
        "look": look_of(v, v["format"]), "has_look": bool(v.get("look")),
        "time_offset": v.get("time_offset", 0.0),
        "export": _file_row(song, out) if out else None,
    }


@app.get("/api/library/songs/{song_id}/videos")
def list_song_videos(song_id: str):
    song = song_or_404(song_id)
    return {"videos": [_video_row(song, v) for v in song.videos()]}


@app.post("/api/library/songs/{song_id}/videos")
def add_song_video(song_id: str, payload: dict = Body(...)):
    """A new tagged video: ``format``, ``tag``, optional ``source`` (a file of the song's footage),
    ``kind`` (lyric | edit) and ``look_from`` (default | preset:<name> | video:<id>)."""
    song = song_or_404(song_id)
    fmt = _format_id(payload.get("format"))
    kind = payload.get("kind") or "lyric"
    if kind not in ("lyric", "edit"):
        raise HTTPException(status_code=400, detail="kind must be lyric or edit")
    source = payload.get("source")
    if source:
        try:
            target = song.path(source)
        except ValueError:
            raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
        if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
            raise HTTPException(status_code=404, detail="Video not found in the song.")
        source = song.rel(target)
    tag = library.slug_tag(payload.get("tag") or ("main" if kind == "lyric" else Path(source or "edit").stem))
    base = default_look(fmt)
    origin = str(payload.get("look_from") or "default")
    if origin.startswith("preset:"):
        preset = _all_presets().get(origin[7:])
        if preset is None:
            raise HTTPException(status_code=404, detail=f"No preset called {origin[7:]!r}.")
        base = {**base, "style": preset.get("style") or base["style"], "aesthetics": preset.get("aesthetics"),
                "preset": origin[7:]}
    elif origin.startswith("video:"):
        other = song.video(origin[6:])
        if other is None:
            raise HTTPException(status_code=404, detail="That video is not in this song.")
        base = {**base, **look_of(other, other["format"])}
    if kind == "edit":
        base = {**base, "captions": False, "safe_area": False}
    try:
        v = song.add_video(fmt, tag, source, kind, look=base, edit={} if kind == "edit" else None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    song.save()
    return {"video": _video_row(song, v), **_song_detail(song)}


@app.patch("/api/library/songs/{song_id}/videos/{vid}")
def patch_song_video(song_id: str, vid: str, payload: dict = Body(...)):
    song = song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    if "source" in payload:
        rel = payload.get("source")
        if rel:
            try:
                target = song.path(rel)
            except ValueError:
                raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
            if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
                raise HTTPException(status_code=404, detail="Video not found in the song.")
            v["source"] = song.rel(target)
        else:
            v["source"] = None
    if payload.get("tag") and library.slug_tag(payload["tag"]) != v["tag"]:
        new_tag = library.slug_tag(payload["tag"])
        if song.video_export(v):
            raise HTTPException(status_code=409, detail="This video has an export; its tag can't change.")
        if song.video(library.video_id(v["format"], new_tag)):
            raise HTTPException(status_code=409, detail=f"There is already a video tagged {new_tag!r}.")
        if song.data.get("timings_ref") == v["id"]:
            song.data["timings_ref"] = library.video_id(v["format"], new_tag)
        v["tag"], v["id"] = new_tag, library.video_id(v["format"], new_tag)
    song.save()
    return {"video": _video_row(song, v), **_song_detail(song)}


@app.get("/api/library/songs/{song_id}/videos/{vid}/look")
def get_video_look(song_id: str, vid: str):
    song = song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    return {"look": look_of(v, v["format"]), "saved": bool(v.get("look")), "format": v["format"]}


@app.put("/api/library/songs/{song_id}/videos/{vid}/look")
def put_video_look(song_id: str, vid: str, payload: dict = Body(...)):
    """Save (part of) a video's look. Missing keys keep what the video has."""
    song = song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    v["look"] = {**(v.get("look") or {}), **_clean_look(payload, v["format"])}
    song.save()
    return {"look": look_of(v, v["format"]), "saved": True}


@app.delete("/api/library/songs/{song_id}/videos/{vid}")
def remove_song_video(song_id: str, vid: str):
    """Forget a video. Its files (source, exports) stay where they are."""
    song = song_or_404(song_id)
    if not song.remove_video(vid):
        raise HTTPException(status_code=404, detail="Video not found.")
    if song.data.get("timings_ref") == vid:
        song.data.pop("timings_ref", None)
    song.save()
    return _song_detail(song)


def _song_detail(song: library.Song) -> dict:
    footage = [_file_row(song, p) for p in sorted(song.footage_dir.glob("*"))
               if p.is_file() and p.suffix.lower() in library.VIDEO_EXTS and ".part." not in p.name
               and not p.name.startswith(".")] if song.footage_dir.is_dir() else []
    oto = [_file_row(song, p) for p in sorted(song.oto_dir.glob("*.mp4"))] if song.oto_dir.is_dir() else []
    compose = {f: song.rel(_source_of_format(song, f)) if _source_of_format(song, f) else None for f in FORMATS}
    by_source = {v.get("source"): v for v in song.videos() if v.get("source")}
    clip_files = {c.get("file"): c for c in song.clips()}
    for row in footage:
        owner_video = by_source.get(row["path"])
        row["role"] = ("video:" + owner_video["id"]) if owner_video \
            else ("clip" if row["path"] in clip_files else "untracked")
        row["clip"] = clip_files.get(row["path"])
    exports = {}
    for fmt in FORMATS:
        rows = []
        for folder, kind in ((song.exports_dir(fmt), "lyrics"), (song.snippets_dir(fmt), "snippet"),
                             (song.edits_dir if fmt == "mobile" else None, "edit")):
            if folder and folder.is_dir():
                rows += [{**_file_row(song, p), "kind": kind} for p in sorted(folder.glob("*.mp4"))
                         if ".part." not in p.name]
        exports[fmt] = rows
    lyrics_text = song.lyrics.read_text(encoding="utf-8") if song.lyrics else ""
    return {
        **song.summary(),
        "aliases": song.data.get("aliases") or [],
        "master_file": _file_row(song, song.master) if song.master else None,
        "lyrics_text": lyrics_text,
        "footage": footage,
        "oto": oto,
        "compose": compose,
        "videos": [_video_row(song, v) for v in song.videos()],
        "exports": exports,
        "offsets": {f: _offset_of(song, f) for f in FORMATS},
    }


def _inbox_rows() -> list[dict]:
    root = lib().inbox_dir
    rows = []
    for p in lib().inbox_files():
        row = {"name": p.name, "path": str(p.relative_to(root)), "size_mb": round(p.stat().st_size / 1e6, 1),
               "folder": str(p.parent.relative_to(root)) if p.parent != root else ""}
        if p.suffix.lower() in library.VIDEO_EXTS:
            info = _media_info(p)
            row.update(width=info["width"], height=info["height"], duration=round(info["duration"], 2),
                       guess=library.classify_video(info["width"], info["height"], p.name))
        rows.append(row)
    return rows


@app.get("/api/library")
def get_library():
    return {"songs": [s.summary() for s in lib().songs()], "inbox": _inbox_rows(),
            "formats": [{"id": k, "label": v["label"]} for k, v in FORMATS.items()]}


@app.get("/api/library/songs/{song_id}")
def get_library_song(song_id: str):
    return _song_detail(song_or_404(song_id))


@app.post("/api/library/songs")
def create_library_song(payload: dict = Body(...)):
    try:
        song = lib().create(str(payload.get("name") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    release = (payload.get("release_text") or "").strip()
    if release:
        song.data["release_text"] = release[:40]
    text = payload.get("lyrics")
    if isinstance(text, str) and text.strip():
        (song.folder / f"{song.name}.txt").write_text(text, encoding="utf-8")
        song.data["lyrics"] = f"{song.name}.txt"
    song.save()
    return _song_detail(song)


@app.patch("/api/library/songs/{song_id}")
def patch_library_song(song_id: str, payload: dict = Body(...)):
    song = song_or_404(song_id)
    if "release_text" in payload:
        song.data["release_text"] = (str(payload["release_text"] or "").strip()[:40]) or None
    if isinstance(payload.get("aliases"), list):
        song.data["aliases"] = [str(a).strip() for a in payload["aliases"] if str(a).strip()][:10]
    song.save()
    return _song_detail(song)


@app.delete("/api/library/songs/{song_id}")
def delete_library_song(song_id: str):
    """Moves the whole song folder to .content_tools/trash/ (nothing is erased)."""
    song = song_or_404(song_id)
    return {"trashed": str(_trash(song.folder))}


@app.put("/api/library/songs/{song_id}/lyrics")
def put_song_lyrics(song_id: str, payload: dict = Body(...)):
    song = song_or_404(song_id)
    text = payload.get("text")
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="text required")
    target = song.lyrics or song.folder / f"{song.name}.txt"
    scratch = target.with_name(target.name + ".part")
    scratch.write_text(text, encoding="utf-8")
    try:
        lines = parse_lyrics(scratch)
    except Exception as e:
        scratch.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"Could not read the lyrics: {e}")
    os.replace(scratch, target)
    song.data["lyrics"] = song.rel(target)
    song.save()
    return {"lines": len(lines), "warning": None if lines else "No lyric lines found: lines go under a [Section] header."}


def _unique_target(song: library.Song, role: str, filename: str) -> Path:
    name = Path(filename or "").name.strip()
    if not name or name.startswith("."):
        raise HTTPException(status_code=400, detail="A file name is required.")
    ext = Path(name).suffix.lower()
    if role == "master":
        if ext not in library.AUDIO_EXTS:
            raise HTTPException(status_code=400, detail="The master must be an audio file (wav, mp3, flac, m4a).")
        return song.folder / f"{song.name}{ext}"
    if ext not in library.VIDEO_EXTS:
        raise HTTPException(status_code=400, detail="That is not a video file.")
    if role == "oto":
        return song.oto_dir / name
    if role == "footage":
        return song.footage_dir / name
    raise HTTPException(status_code=400, detail="role must be master, footage or oto")


def _place(song: library.Song, role: str, target: Path) -> None:
    """Common bookkeeping once a file sits at ``target``."""
    if role == "master":
        song.data["master"] = song.rel(target)
    song.save()


@app.put("/api/library/songs/{song_id}/upload")
async def upload_to_song(song_id: str, request: Request, role: str, filename: str, overwrite: bool = False):
    """Stream a file straight to disk (no multipart needed; works for multi-GB videos)."""
    song = song_or_404(song_id)
    target = _unique_target(song, role, filename)
    if target.exists() and not overwrite:
        raise HTTPException(status_code=409, detail=f"{target.name} already exists here.")
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(f"{target.stem}.part{target.suffix}")
    size = 0
    try:
        with scratch.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The upload was empty.")
        if target.exists():
            _trash(target)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    _place(song, role, target)
    return _song_detail(song)


@app.post("/api/library/songs/{song_id}/import")
def import_from_inbox(song_id: str, payload: dict = Body(...)):
    """Move a file from the inbox into the song (role: footage, oto or master)."""
    song = song_or_404(song_id)
    role = payload.get("role") or "footage"
    src = _inbox_file(payload.get("path"))
    target = _unique_target(song, role, src.name)
    if target.exists():
        raise HTTPException(status_code=409, detail=f"{target.name} already exists in the song.")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(target))
    _place(song, role, target)
    return _song_detail(song)


@app.put("/api/library/songs/{song_id}/compose")
def set_song_compose(song_id: str, payload: dict = Body(...)):
    """Say which footage file is the phone / YouTube version of the song (null clears it)."""
    song = song_or_404(song_id)
    fmt = _format_id(payload.get("format"))
    rel = payload.get("path")
    if rel:
        try:
            target = song.path(rel)
        except ValueError:
            raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
        if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
            raise HTTPException(status_code=404, detail="Video not found in the song.")
        song.set_video_source(song.ensure_default_video(fmt), song.rel(target))
    elif song.default_video(fmt):
        song.set_video_source(song.default_video(fmt), None)
    song.save()
    return _song_detail(song)


@app.post("/api/library/songs/{song_id}/clips")
def add_song_clip(song_id: str, payload: dict = Body(...)):
    song = song_or_404(song_id)
    try:
        target = song.path(payload.get("file"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    if not target or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found in the song.")
    clip = song.add_clip(song.rel(target), str(payload.get("kind") or "recording")[:20],
                         (str(payload["label"]).strip()[:80] if payload.get("label") else None))
    if payload.get("label"):
        clip["label"] = str(payload["label"]).strip()[:80]
    song.save()
    return _song_detail(song)


@app.delete("/api/library/songs/{song_id}/clips/{clip_id}")
def remove_song_clip(song_id: str, clip_id: str):
    """Unlink: the file goes back to the inbox, the clip entry disappears."""
    song = song_or_404(song_id)
    clip = song.clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found.")
    file = song.path(clip.get("file"))
    if file and file.is_file():
        dst = lib().inbox_dir / file.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(f"{dst.stem} ({uuid.uuid4().hex[:4]}){dst.suffix}")
        shutil.move(str(file), str(dst))
    song.data["clips"] = [c for c in song.clips() if c is not clip]
    for v in song.videos():
        if v.get("source") == clip.get("file"):
            v["source"] = None
    song.save()
    return _song_detail(song)


@app.delete("/api/library/songs/{song_id}/files")
def trash_song_file(song_id: str, path: str):
    song = song_or_404(song_id)
    try:
        target = song.path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    if (not target or not target.is_file() or target.name == library.SONG_FILE
            or song.folder.resolve() not in target.parents):
        raise HTTPException(status_code=404, detail="File not found in the song.")
    rel = song.rel(target)
    _trash(target)
    for key in ("master", "lyrics", "timings"):
        if song.data.get(key) == rel:
            song.data[key] = None
    for v in song.videos():
        if v.get("source") == rel:
            v["source"] = None
    song.data["clips"] = [c for c in song.clips() if c.get("file") != rel]
    song.save()
    return _song_detail(song)


@app.get("/api/library/media")
def stream_library_media(song: str, path: str, request: Request):
    owner = song_or_404(song)
    try:
        target = owner.path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    media = MEDIA_TYPES.get(target.suffix.lower()) if target else None
    if not target or not target.is_file() or not media or ".part." in target.name:
        raise HTTPException(status_code=404, detail="File not found.")
    return range_streaming_response(request, target, media)


@app.get("/api/library/inbox-media")
def stream_inbox_media(path: str, request: Request):
    target = _inbox_file(path)
    media = MEDIA_TYPES.get(target.suffix.lower())
    if not media:
        raise HTTPException(status_code=404, detail="Not a media file.")
    return range_streaming_response(request, target, media)


@app.get("/")
def index():
    index_file = WEB_DIR / "index.html"
    if index_file.exists():
        return HTMLResponse(content=index_file.read_text(encoding="utf-8"))
    return HTMLResponse("<h2>content_tools Web UI: static files missing.</h2>")


def main():
    parser = argparse.ArgumentParser(description="Run the lyrics & subtitle web studio.")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on (default: 8765)")
    parser.add_argument("--project-root", type=Path, help="Override project root directory")
    parser.add_argument("--logo", type=Path, help="Image used on the snippet end card")
    args = parser.parse_args()

    global PROJECT_ROOT, LOGO_FILE
    if args.project_root:
        PROJECT_ROOT = args.project_root.expanduser().resolve()
        LOGO_FILE = default_logo(PROJECT_ROOT)
    if args.logo:
        LOGO_FILE = args.logo.expanduser().resolve()

    print(f"Starting content_tools studio on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
