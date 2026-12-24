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
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import cv2
import uvicorn
from fastapi import Body, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parent))

import editor
import library
import routes_brand
import routes_covers
import routes_drive
import routes_edit
import routes_library
import routes_snippets
import routes_stitch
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
    shift_timings,
    transcribe_lyrics,
)
from video_fx import (
    AestheticConfig,
    aesthetic_schema,
    process_video_lofi,
    render_fx_clip,
    render_fx_frame,
)
from warp import warp_timings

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


def _studio_warp(song: library.Song, vid: dict | None, video: Path) -> dict | None:
    """What a lyric video needs to play a song version: its ratio, the version's sound and where it starts
    (the master's time = the video's time + the measured lag). ``None`` for the original master."""
    wanted = song.video_version_id(vid)
    if not wanted:
        return None
    ver = song.video_version(vid)
    if ver is None:
        raise HTTPException(status_code=400, detail="That song version can't be used (its file or the song's tempo is missing).")
    if song.video_version_baked(vid):
        # the picture is already at the version's tempo: keep it and its sound, only the lyrics (timed on the
        # original-speed vocals) are sped up, and they are placed against the version, not the master
        return {"ratio": ver["ratio"], "baked": True, "audio": None, "start": 0.0,
                "lag": routes_edit._version_lag(song, video, ver), "version": ver}
    if song.master is None:
        raise HTTPException(status_code=400, detail="A song version needs the original master to be placed against.")
    lag = routes_edit._master_lag(song, video)
    return {"ratio": ver["ratio"], "audio": ver["file"], "start": lag / ver["ratio"],
            "fps": editor.probe(video)["fps"], "version": ver}


def _warped_ass(aligned: list, style: CaptionStyle, warp: dict, shift: float = 0.0) -> tuple[list, CaptionStyle]:
    """Timings and style for a warped video: lines move to output time, the style's offset becomes 0.
    For a picture that is already at the version's tempo the lines are on the original clock, so the
    video's offset, the preview start and the version's lag count in output seconds."""
    ratio = warp["ratio"]
    if warp.get("baked"):
        offset = (float(style.time_offset) - shift - float(warp.get("lag") or 0.0)) * ratio
    else:
        offset = float(style.time_offset) - shift
    lines = warp_timings(aligned, offset, ratio)
    style.time_offset = 0.0
    return lines, style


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


def _progress_seconds(value) -> float | None:
    """Seconds from ffmpeg's ``out_time_us`` progress value; it reads ``N/A`` until the first frame is out
    (always so at the start of a re-timed, i.e. warped, render)."""
    try:
        return float(value) / 1_000_000
    except (TypeError, ValueError):
        return None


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


def _job_json(j: "Job") -> dict:
    return {"id": j.id, "type": j.type, "song_name": j.song_name, "status": j.status, "progress": j.progress,
            "message": j.message, "output_url": j.output_url, "error": j.error, "result": j.result}


@app.get("/api/jobs")
def list_active_jobs():
    """Renders, previews and alignments still queued or running, so a reloaded page can show them again."""
    with jobs_lock:
        return {"jobs": [_job_json(j) for j in jobs.values()
                         if j.status in ("queued", "running") and j.type in ("align", "preview", "render")]}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    with jobs_lock:
        if job_id not in jobs:
            raise HTTPException(status_code=404, detail="Job not found")
        return _job_json(jobs[job_id])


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
    # Whisper needs sound, not a video: the vocals, the master or a video's sound all do. A video only matters because
    # the timings are measured on its clock.
    song, vid, fmt = _lyric_vctx(song_name, payload.get("video"), payload.get("format"), "Aligning")
    video = song.video_source(vid)
    lyrics_path = song.lyrics
    wav = song.master
    vocals = song.vocals
    baked = song.video_version_baked(vid)  # its sound is at the version's tempo: Whisper must not listen to it
    problems = []
    # lyrics are optional: with them Whisper aligns exactly that text, without them it listens and writes the lyrics
    language = str(payload.get("language") or song.data.get("language") or "es")[:8]
    if not (vocals or wav or (video and not baked and has_audio(video))):
        problems.append("no audio to listen to (add the song's vocals or master in the Songs tab, or a video with sound)")
    if problems:
        raise HTTPException(status_code=422, detail="Cannot align '" + song_name + "': " + "; ".join(problems) + ".")

    job = Job("align", song_name)
    with jobs_lock:
        jobs[job.id] = job

    def run():
        job.status = "running"
        job.message = "Loading audio & Whisper model..."
        try:
            lines = parse_lyrics(lyrics_path) if lyrics_path else None
            if lyrics_path and not lines:
                raise RuntimeError(f"'{lyrics_path.name}' has no lyric lines.")
            audio = video
            if not video or baked or not has_audio(video):
                audio = wav or vocals
            # vocals alone (optional) are clearer to Whisper than the mix. They run on the master's clock, so with a
            # video the timings are moved back onto the video's (the master's time = the video's time + its lag).
            shift = 0.0
            if vocals:
                audio = vocals
                if video and not baked:
                    job.message = "Lining the vocals up with the video..."
                    shift = -routes_edit._master_lag(song, video)

            job.progress = 25.0
            if lines:
                job.message = "Aligning words with Whisper..."
                aligned = align_lyrics(audio, lines, model_size="small", language=language)
            else:
                job.message = "No lyrics: Whisper is listening and writing them..."
                aligned = transcribe_lyrics(audio, model_size="small", language=language)
                # keep what it heard as the song's lyrics, so they can be corrected and aligned again
                target = song.folder / f"{song.name}.txt"
                target.write_text("\n".join(line["text"] for line in aligned) + "\n", encoding="utf-8")
                song.data["lyrics"] = song.rel(target)
            aligned = shift_timings(aligned, shift)
            timings_path = song.timings_path
            timings_path.write_text(json.dumps(aligned, ensure_ascii=False, indent=2), encoding="utf-8")
            if vid and not baked:  # a sped-up picture's clock isn't the one the timings are on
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

    warp = _studio_warp(song, vid, video)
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
            if warp:
                aligned, style = _warped_ass(aligned, style, warp, start_sec)
                total_dur = duration_sec if warp.get("baked") else duration_sec / warp["ratio"]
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
                cur_s = _progress_seconds(v) if k == "out_time_us" else None
                if cur_s is not None:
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
                warp=warp,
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

    warp = _studio_warp(song, vid, video)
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
            if warp:
                aligned, style = _warped_ass(aligned, style, warp)
                total_dur = total_dur if warp.get("baked") else total_dur / warp["ratio"]
            ass_text = build_ass(
                aligned, total_dur, width=ref[0], height=ref[1],
                style=safe_area_style(style, safe_area, ref),
            )

            final_ass = final_out.with_suffix(".ass")
            final_ass.write_text(ass_text, encoding="utf-8")

            ffmpeg = find_ffmpeg()
            target_burn = scratch_clean if lofi_mode else scratch_out

            def on_progress(k, v):
                cur_s = _progress_seconds(v) if k == "out_time_us" else None
                if cur_s is not None:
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
                warp=warp,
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
                    audio_source=scratch_clean if warp else video,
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


def _source_of_format(song: library.Song, fmt: str) -> Path | None:
    """The source file of the format's default lyric video."""
    return song.video_source(song.default_video(fmt))


def _offset_of(song: library.Song, fmt: str, vid: str | None = None) -> float:
    """A video's subtitle offset: the video ``vid`` when named, else the format's default video."""
    return song.video_offset(song.video(vid) if vid else song.default_video(fmt))


def _logo() -> Path | None:
    return LOGO_FILE if LOGO_FILE and Path(LOGO_FILE).is_file() else None


# ---------------- Stitch tab: join the ranges Oto can export ----------------


def _rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------------------
# Edit tab: quick edits of a song's footage (trim, 9:16 crop, sound) -> exports/mobile/edits/


# ---- producer tag + logo (one tag for every song) ----


def _http_detail(e: Exception) -> str:
    return str(getattr(e, "detail", None) or e)


# ---------------------------------------------------------------------------
# Songs tab: the library (songs/<name>/, inbox/)

_INFO_CACHE: dict[tuple, dict] = {}


def _cached_media_info(path: Path) -> dict | None:
    """What ``_media_info`` already knows about a file, or None (never runs ffmpeg)."""
    try:
        st = path.stat()
    except OSError:
        return None
    return _INFO_CACHE.get((str(path), st.st_mtime_ns, st.st_size))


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


routes_snippets.bind(sys.modules[__name__])
app.include_router(routes_snippets.router)
routes_stitch.bind(sys.modules[__name__])
app.include_router(routes_stitch.router)
routes_brand.bind(sys.modules[__name__])
app.include_router(routes_brand.router)
routes_edit.bind(sys.modules[__name__])
app.include_router(routes_edit.router)
routes_library.bind(sys.modules[__name__])
app.include_router(routes_library.router)
routes_drive.bind(sys.modules[__name__])
app.include_router(routes_drive.router)
routes_covers.bind(sys.modules[__name__])
app.include_router(routes_covers.router)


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

    library.Library(PROJECT_ROOT).ensure_layout()
    print(f"Starting content_tools studio on http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
