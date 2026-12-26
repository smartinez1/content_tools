"""Quick edits for screen recordings (FL Studio footage, etc.): trim, 9:16 crop, sound, export.

The crop is described by a centre (0..1 of the source) and a zoom (1 = the largest box of the
output's shape that fits the source, 2 = half that size). The same maths feeds the preview frame
and the export so what you see is what you get.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from lyrics_sync import (
    FORMATS,
    YOUTUBE_AUDIO_ARGS,
    CaptionStyle,
    build_ass,
    safe_area_filter,
    safe_area_style,
    stage_ass,
    video_encode_args,
)
from media import decode_mono, fade_filters, find_ffmpeg, probe  # noqa: F401 (probe is re-exported)
from warp import audio_args, warp_timings
from warp import video_filter as warp_video_filter

OUT_W, OUT_H = 1080, 1920
OUT_FPS = 60
VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".m4v", ".webm"}
BROWSER_EXTS = {".mp4", ".mov", ".m4v", ".webm"}
MAX_ZOOM = 8.0
MIN_CONFIDENCE = 0.15


class EditCancelled(Exception):
    pass


def clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def normalise_region(raw, src_w: int, src_h: int) -> tuple[int, int, int, int]:
    """The part of the source that is kept: ``[x, y, w, h]`` in source pixels, even numbers, at least
    64 px each way (or the whole side when the source is smaller), always inside the source. Anything
    unusable means the whole frame."""
    full = (0, 0, src_w // 2 * 2, src_h // 2 * 2)
    try:
        x, y, w, h = (float(v) for v in raw)
    except (TypeError, ValueError):
        return full
    if not all(v == v and abs(v) < 1e9 for v in (x, y, w, h)):
        return full
    min_w, min_h = min(64, full[2]), min(64, full[3])
    w = int(clamp(round(w), min_w, full[2])) // 2 * 2
    h = int(clamp(round(h), min_h, full[3])) // 2 * 2
    x = int(clamp(round(x), 0, full[2] - w)) // 2 * 2
    y = int(clamp(round(y), 0, full[3] - h)) // 2 * 2
    return x, y, w, h


def crop_rect(src_w: int, src_h: int, cx: float = 0.5, cy: float = 0.5, zoom: float = 1.0,
              out_w: int = OUT_W, out_h: int = OUT_H, region=None) -> tuple[int, int, int, int]:
    """(x, y, w, h) in source pixels of the box that becomes the output frame (even numbers).

    The box has the output's aspect ratio, is ``1/zoom`` of the largest one that fits and is kept
    inside the source (or inside ``region``, the part left after cutting the edges) however far the
    centre (``cx``, ``cy``: 0..1 of the source) is dragged.
    """
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Unknown source size")
    rx, ry, rw, rh = normalise_region(region, src_w, src_h) if region is not None else (0, 0, src_w, src_h)
    zoom = clamp(float(zoom), 1.0, MAX_ZOOM)
    aspect = out_w / out_h
    full_h = min(float(rh), rw / aspect)
    h = max(2, int(full_h / zoom) // 2 * 2)
    w = min(rw // 2 * 2, max(2, round(h * aspect / 2) * 2))
    x = int(round(clamp(cx, 0.0, 1.0) * src_w - w / 2))
    y = int(round(clamp(cy, 0.0, 1.0) * src_h - h / 2))
    x = int(clamp(x, rx, rx + rw - w)) // 2 * 2
    y = int(clamp(y, ry, ry + rh - h)) // 2 * 2
    return x, y, w, h


def upscale_factor(rect: tuple[int, int, int, int], out_w: int = OUT_W) -> float:
    """How much the crop is enlarged to reach the output width (>1 = soft picture)."""
    return out_w / rect[2]


def video_filter(rect: tuple[int, int, int, int], fps: int = OUT_FPS,
                 out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    x, y, w, h = rect
    return f"crop={w}:{h}:{x}:{y},scale={out_w}:{out_h}:flags=lanczos,fps={fps},setsar=1,format=yuv420p"


def fit_filter(region: tuple[int, int, int, int], fit_y: float = 0.5,
               out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    """The whole cut area, scaled to fit the output, over a blurred and darkened copy of itself.
    ``fit_y`` (0 top .. 1 bottom) places it vertically. Same look as the safe-area backdrop."""
    x, y, w, h = region
    return (
        f"crop={w}:{h}:{x}:{y},split[fitbg][fitfg];"
        f"[fitbg]scale={out_w}:{out_h}:force_original_aspect_ratio=increase,crop={out_w}:{out_h},"
        "boxblur=40:3,eq=brightness=-0.22:saturation=0.85[fitb];"
        f"[fitfg]scale={out_w}:{out_h}:force_original_aspect_ratio=decrease:flags=lanczos[fitf];"
        f"[fitb][fitf]overlay=x=(main_w-overlay_w)/2:y=(main_h-overlay_h)*{clamp(fit_y, 0.0, 1.0):.4f}"
    )


def picture_geometry(s: dict, info: dict, out_w: int = OUT_W, out_h: int = OUT_H) -> dict:
    """What part of the source ends up in the picture: the 9:16 window (Fill) or the cut area (Fit),
    and how much it is enlarged to reach the output width (>1 = soft)."""
    region = tuple(s["region"])
    if s["framing"] == "fit":
        scale = min(out_w / region[2], out_h / region[3])
        return {"rect": region, "upscale": scale, "shrink": scale}
    rect = crop_rect(info["width"], info["height"], s["cx"], s["cy"], s["zoom"], out_w, out_h, region)
    return {"rect": rect, "upscale": out_w / rect[2], "shrink": 1.0}


def build_filter(s: dict, info: dict, *, ass_file: Path | None = None, safe_area=None,
                 safe_ref=None, out_w: int = OUT_W, out_h: int = OUT_H, tau: float | None = None,
                 final: bool = True) -> str:
    """The whole picture chain: crop/fit -> safe area -> lyrics. One place for the preview frame and
    the export, so they can't drift apart. ``tau`` shifts the clock for a single-frame preview so the
    lyrics see the time they will have in the export."""
    if s["framing"] == "fit":
        chain = fit_filter(tuple(s["region"]), s["fit_y"], out_w, out_h)
    else:
        x, y, w, h = picture_geometry(s, info, out_w, out_h)["rect"]
        chain = f"crop={w}:{h}:{x}:{y},scale={out_w}:{out_h}:flags=lanczos"
    if safe_area:
        chain += "," + safe_area_filter(safe_area, safe_ref or FORMATS["mobile"]["ref"])
    if ass_file is not None:
        chain += "," + stage_ass(ass_file)
    if tau is not None:
        chain = f"setpts=PTS+{tau:.4f}/TB," + chain
    if final:
        chain += f",fps={s['fps']},setsar=1,format=yuv420p"
    return chain


def list_recordings(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(
        (p for p in folder.iterdir()
         if p.is_file() and p.suffix.lower() in VIDEO_EXTS and not p.name.startswith(".") and ".part." not in p.name),
        key=lambda p: p.name.lower(),
    )


def browser_copy(src: Path, dst: Path, ffmpeg: str | None = None, cancel_check=None) -> Path:
    """A browser-playable mp4 of a recording (mkv etc.): remux first, light transcode if that fails."""
    ffmpeg = ffmpeg or find_ffmpeg()
    dst.parent.mkdir(parents=True, exist_ok=True)
    scratch = dst.with_name(f"{dst.stem}.part.mp4")
    attempts = [
        ["-c", "copy"],
        ["-vf", "scale=-2:720", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "160k"],
    ]
    last = ""
    for extra in attempts:
        proc = subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-i", str(src), *extra, "-movflags", "+faststart", str(scratch)],
            capture_output=True, text=True,
        )
        if cancel_check and cancel_check():
            scratch.unlink(missing_ok=True)
            raise EditCancelled()
        if proc.returncode == 0 and scratch.is_file():
            scratch.replace(dst)
            return dst
        last = proc.stderr[-300:]
    scratch.unlink(missing_ok=True)
    raise RuntimeError(f"Could not make a preview copy: {last}")


def frame_jpeg(src: Path, t: float, rect: tuple[int, int, int, int] | None, ffmpeg: str | None = None,
               out_w: int = OUT_W, out_h: int = OUT_H, quality: int = 3) -> bytes:
    """One frame at ``t`` seconds, cropped like the export when ``rect`` is given (else the full frame)."""
    ffmpeg = ffmpeg or find_ffmpeg()
    vf = f"crop={rect[2]}:{rect[3]}:{rect[0]}:{rect[1]},scale={out_w}:{out_h}:flags=lanczos" if rect else "null"
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1", "-vf", vf,
         "-q:v", str(quality), "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("Could not read that frame")
    return proc.stdout


def frame_image(src: Path, t: float, s: dict, info: dict, *, ass_file: Path | None = None, safe_area=None,
                out_w: int = OUT_W, out_h: int = OUT_H, local_t: float = 0.0, ffmpeg: str | None = None,
                quality: int = 3) -> bytes:
    """One finished frame (crop or fit, safe area, lyrics) as JPEG: exactly what the export draws at
    clip time ``local_t`` (the source is read at ``t``)."""
    ffmpeg = ffmpeg or find_ffmpeg()
    vf = build_filter(s, info, ass_file=ass_file, safe_area=safe_area, out_w=out_w, out_h=out_h,
                      tau=local_t if ass_file is not None else None, final=False)
    proc = subprocess.run(
        [ffmpeg, "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1", "-vf", vf,
         "-q:v", str(quality), "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
        capture_output=True,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("Could not render that frame: " + proc.stderr.decode(errors="replace")[-300:])
    return proc.stdout


def lyric_state(timings_file: Path, time_offset: float, local_t: float, ratio: float = 1.0) -> dict:
    """Is a lyric line on screen at clip time ``local_t``? ``next`` is when the next one starts (clip
    time), so the UI can say "nothing is sung here, the next line is at 0:07"."""
    lines = json.loads(Path(timings_file).read_text(encoding="utf-8"))
    spans = sorted(((float(ln["start"]) + time_offset) / ratio - 0.15, (float(ln["end"]) + time_offset) / ratio + 0.25,
                    (float(ln["start"]) + time_offset) / ratio) for ln in lines)
    active = any(a <= local_t <= b for a, b, _ in spans)
    upcoming = [start for _, _, start in spans if start > local_t]
    return {"active": active, "next": round(min(upcoming), 2) if upcoming else None}


def lyrics_ass(timings_file: Path, style: dict | None, length: float, *, time_offset: float,
               safe_area=None, ref: tuple[int, int] | None = None, ratio: float = 1.0) -> str:
    """ASS text for a clip: the song's lyric lines moved by ``time_offset`` so that clip time 0 is the
    clip's in point. Same builder (and safe-area handling) as the Studio render."""
    ref = ref or FORMATS["mobile"]["ref"]
    lines = json.loads(Path(timings_file).read_text(encoding="utf-8"))
    st = CaptionStyle.from_dict(style or {})
    if ratio != 1.0:  # a song version: the lines move to output time, the caption offset stays 0
        lines = warp_timings(lines, float(time_offset), ratio)
        time_offset = 0.0
    st.time_offset = float(time_offset)
    return build_ass(lines, length, width=ref[0], height=ref[1], style=safe_area_style(st, safe_area, ref))


# ---------------------------------------------------------------------------
# Finding a recording's sound inside the song master


def find_in_master(master: Path, clip: Path, *, clip_start: float = 0.0, seconds: float = 20.0,
                   sr: int = 8000) -> dict:
    """Where (in seconds into ``master``) the recording's sound at ``clip_start`` plays.

    Unlike ``lyrics_sync.estimate_offset`` this searches the whole master, so a recording that starts
    mid-song is found. Returns ``{"position", "confidence"}``; ``position`` is the master time that
    matches the clip's ``clip_start``. Confidence is the normalised correlation peak (1 = identical).
    """
    import numpy as np
    from scipy.signal import fftconvolve

    needle = decode_mono(clip, sr, clip_start or 0.0, seconds)
    hay = decode_mono(master, sr)
    if len(needle) < sr * 2:
        raise RuntimeError("Not enough sound in the recording to match it (need at least 2 s).")
    if len(hay) < len(needle):
        # AAC (and other encoders) pad the sound with a few ms of priming/padding, so a recording exactly as
        # long as the master decodes slightly longer: compare the overlapping part. A real excess is refused.
        if len(needle) - len(hay) > 0.25 * sr:
            raise RuntimeError("The recording is longer than the master.")
        needle = needle[:len(hay)]
    needle = needle - needle.mean()
    hay = hay - hay.mean()
    n_energy = float(np.sqrt((needle * needle).sum()))
    if n_energy == 0.0:
        raise RuntimeError("The recording is silent at that point, so it can't be matched.")

    # sliding correlation via FFT, normalised by the energy of each master window
    corr = fftconvolve(hay, needle[::-1], mode="valid")
    cum = np.concatenate(([0.0], np.cumsum(hay.astype(np.float64) ** 2)))
    win = cum[len(needle):] - cum[:-len(needle)]
    ncc = corr / (n_energy * np.sqrt(np.maximum(win, 1e-9)))
    i = int(np.argmax(ncc))
    return {"position": i / sr, "confidence": float(clamp(ncc[i], 0.0, 1.0))}


# ---------------------------------------------------------------------------
# Export


# What the Edit tab saves per recording (``videos[].edit``): key -> default. ``None`` means "from the file"
# (the whole clip, the whole picture). The server stores exactly these keys and the page reads the defaults
# from here (``/api/edit-sources`` -> ``edit_schema``), so a new setting is added in one place plus its control.
EDIT_DEFAULTS = {
    "start": 0.0, "end": None, "region": None, "framing": "fill", "fit_y": 0.5, "cx": 0.5, "cy": 0.5, "zoom": 1.0,
    "audio": "recording", "version": None, "version_baked": False, "fade_in": 0.0, "fade_out": 0.0, "lyrics_nudge": 0.0,
    "beat_lock": True, "beat_grid": 1.0,
    "brand_logo_in": True, "brand_logo_out": True, "brand_tag": True,
    "intro_style": "logo", "intro_text": "",
}
EDIT_KEYS = tuple(EDIT_DEFAULTS)


def normalise_settings(raw: dict, info: dict) -> dict:
    """Validated edit settings for a source of the given probe ``info`` (never trusts the browser)."""
    duration = float(info.get("duration") or 0.0)

    def num(key, default, lo, hi):
        try:
            v = float(raw.get(key, default))
        except (TypeError, ValueError):
            v = default
        if v != v or v in (float("inf"), float("-inf")):
            v = default
        return clamp(v, lo, hi)

    start = num("start", 0.0, 0.0, max(0.0, duration))
    end = num("end", duration, 0.0, duration) if duration else num("end", 0.0, 0.0, 1e9)
    if end <= start:
        end = duration
    audio = raw.get("audio") if raw.get("audio") in ("recording", "master", "mute") else "recording"
    version = str(raw.get("version"))[:60] if raw.get("version") else None
    if version:  # a song version is the only sound: never the recording's own
        audio = "version"
    look = raw.get("look") if isinstance(raw.get("look"), dict) else {}
    return {
        "start": start,
        "end": end,
        "region": list(normalise_region(raw.get("region"), int(info.get("width") or 0), int(info.get("height") or 0))),
        "framing": "fit" if raw.get("framing") == "fit" else "fill",
        "fit_y": num("fit_y", EDIT_DEFAULTS["fit_y"], 0.0, 1.0),
        "cx": num("cx", EDIT_DEFAULTS["cx"], 0.0, 1.0),
        "cy": num("cy", EDIT_DEFAULTS["cy"], 0.0, 1.0),
        "zoom": num("zoom", EDIT_DEFAULTS["zoom"], 1.0, MAX_ZOOM),
        "audio": audio,
        "version": version,
        "version_baked": bool(version and raw.get("version_baked")),  # the recording is already at the version's tempo
        "master": raw.get("master") or None,
        "fade_in": num("fade_in", EDIT_DEFAULTS["fade_in"], 0.0, 10.0),
        "fade_out": num("fade_out", EDIT_DEFAULTS["fade_out"], 0.0, 10.0),
        "fps": int(num("fps", OUT_FPS, 24, 60)),
        "fx": bool(raw.get("fx")),
        "captions": bool(raw.get("captions")),
        "safe_area": bool(raw.get("safe_area")),
        "lyrics_nudge": num("lyrics_nudge", EDIT_DEFAULTS["lyrics_nudge"], -2.0, 2.0),
        "intro_style": "hook" if raw.get("intro_style") == "hook" else "logo",
        "intro_text": str(raw.get("intro_text") or "").strip()[:60],
        "look": {
            "source": look.get("source") if look.get("source") in ("studio", "preset", "none") else "studio",
            "preset": str(look.get("preset") or "")[:120],
            "style": look.get("style") if isinstance(look.get("style"), dict) else None,
            "aesthetics": look.get("aesthetics") if isinstance(look.get("aesthetics"), dict) else None,
        },
    }


def export(src: Path, output: Path, settings: dict, info: dict, *, master: Path | None = None,
           master_position: float | None = None, on_progress=None, cancel_check=None,
           ass_file: Path | None = None, safe_area=None, fx_config=None,
           out_w: int = OUT_W, out_h: int = OUT_H, fast: bool = False, warp: dict | None = None) -> dict:
    """Trim + crop (or fit) + safe area + lyrics + constant frame rate + chosen sound, written
    through ``output`` (the caller moves the scratch file into place).

    ``master_position`` is where ``settings['start']`` of the recording sits inside ``master``
    (see ``find_in_master``). ``ass_file`` holds lyrics timed from the clip's in point. With
    ``fx_config`` (an ``AestheticConfig``) a second pass runs the Lo-Fi effects over the result; the
    first pass then writes a near-lossless ``*.s1.part.mp4`` next to ``output`` that is removed again.
    ``warp`` = ``{"ratio", "audio", "start"}`` plays the cut sped up by ``ratio`` with a song version's sound
    (``audio``, from ``start`` seconds into it) instead of the recording's; ``ass_file`` is then in output time.
    """
    ffmpeg = find_ffmpeg()
    s = normalise_settings(settings, info)
    source_length = s["end"] - s["start"]
    if source_length < 0.2:
        raise RuntimeError("The selected range is too short.")
    ratio = float(warp["ratio"]) if warp else 1.0
    length = source_length / ratio  # how long the result plays
    geo = picture_geometry(s, info, out_w, out_h)

    cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{s['start']:.3f}", "-t", f"{source_length:.3f}", "-i", str(src)]
    use_master = s["audio"] == "master" and master is not None and master_position is not None and not warp
    version_filters: list[str] = []
    if warp:
        inputs, version_filters = audio_args(warp["audio"], float(warp["start"]), length)
        cmd += inputs
    elif use_master:
        cmd += ["-ss", f"{max(0.0, master_position):.3f}", "-t", f"{length:.3f}", "-i", str(master)]
    vf = build_filter(s, info, ass_file=ass_file, safe_area=safe_area, out_w=out_w, out_h=out_h)
    if warp:
        vf = warp_video_filter(ratio) + "," + vf
    if s["fade_in"]:  # the picture fades up from black with the sound
        vf += f",fade=t=in:st=0:d={min(s['fade_in'], length):.3f}"
    if s["fade_out"]:
        d = min(s["fade_out"], length)
        vf += f",fade=t=out:st={max(0.0, length - d):.3f}:d={d:.3f}"
    cmd += ["-map", "0:v:0", "-vf", vf]
    if s["audio"] == "mute" or (not use_master and not warp and not info.get("has_audio")):
        cmd += ["-an"]
    else:
        afilters = [*version_filters, *fade_filters(length, s["fade_in"], s["fade_out"])]
        cmd += ["-map", "1:a:0" if (use_master or warp) else "0:a:0"]
        if warp:
            cmd += ["-t", f"{length:.3f}"]
        if afilters:
            cmd += ["-af", ",".join(afilters)]
        cmd += ["-c:a", "aac", "-b:a", "128k"] if fast else [*YOUTUBE_AUDIO_ARGS]
    stage_one = output.with_name(f"{output.stem}.s1.part.mp4") if fx_config is not None else output
    if fast:
        enc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p"]
    else:
        enc = video_encode_args("youtube_intermediate" if fx_config is not None else "youtube")
    share = 0.3 if fx_config is not None else 1.0  # how much of the progress bar the first pass owns
    cmd += [*enc, "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(stage_one)]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        try:
            for line in proc.stdout:  # type: ignore[union-attr]
                if cancel_check and cancel_check():
                    proc.kill()
                    raise EditCancelled()
                if line.startswith("out_time_ms=") and on_progress:
                    try:
                        done = int(line.split("=")[1]) / 1e6
                        on_progress(clamp(done / length, 0.0, 1.0) * share, "Cutting and framing...")
                    except ValueError:
                        pass
            proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
        err = proc.stderr.read()[-400:] if proc.stderr else ""
        for pipe in (proc.stdout, proc.stderr):
            if pipe:
                pipe.close()
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg failed: {err}")

        if fx_config is not None:
            from video_fx import process_video_lofi

            def fx_progress(pct, msg):
                if on_progress:
                    on_progress(share + (1.0 - share) * pct / 100.0, msg)

            process_video_lofi(stage_one, output, audio_source=stage_one, config=fx_config,
                               on_progress=fx_progress, cancel_check=cancel_check,
                               encode_profile=None if fast else "youtube")
    except RuntimeError as e:
        if cancel_check and cancel_check() and "cancelled" in str(e).lower():
            raise EditCancelled() from e
        raise
    finally:
        if fx_config is not None:
            stage_one.unlink(missing_ok=True)
    return {
        "seconds": length,
        "rect": geo["rect"],
        "upscale": geo["upscale"],
        "audio": "version" if warp else ("master" if use_master else ("mute" if s["audio"] == "mute" else "recording")),
        "width": out_w,
        "height": out_h,
        "fps": s["fps"],
        "framing": s["framing"],
        "fx": fx_config is not None,
        "captions": ass_file is not None,
    }
