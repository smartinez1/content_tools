"""Quick edits for screen recordings (FL Studio footage, etc.): trim, 9:16 crop, sound, export.

The crop is described by a centre (0..1 of the source) and a zoom (1 = the largest box of the
output's shape that fits the source, 2 = half that size). The same maths feeds the preview frame
and the export so what you see is what you get.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from lyrics_sync import YOUTUBE_AUDIO_ARGS, find_ffmpeg, video_encode_args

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


def crop_rect(src_w: int, src_h: int, cx: float = 0.5, cy: float = 0.5, zoom: float = 1.0,
              out_w: int = OUT_W, out_h: int = OUT_H) -> tuple[int, int, int, int]:
    """(x, y, w, h) in source pixels of the box that becomes the output frame (even numbers).

    The box has the output's aspect ratio, is ``1/zoom`` of the largest one that fits and is kept
    inside the source however far the centre is dragged.
    """
    if src_w <= 0 or src_h <= 0:
        raise ValueError("Unknown source size")
    zoom = clamp(float(zoom), 1.0, MAX_ZOOM)
    aspect = out_w / out_h
    full_h = min(float(src_h), src_w / aspect)
    h = max(2, int(full_h / zoom) // 2 * 2)
    w = min(src_w // 2 * 2, max(2, round(h * aspect / 2) * 2))
    x = int(round(clamp(cx, 0.0, 1.0) * src_w - w / 2))
    y = int(round(clamp(cy, 0.0, 1.0) * src_h - h / 2))
    x = int(clamp(x, 0, src_w - w)) // 2 * 2
    y = int(clamp(y, 0, src_h - h)) // 2 * 2
    return x, y, w, h


def upscale_factor(rect: tuple[int, int, int, int], out_w: int = OUT_W) -> float:
    """How much the crop is enlarged to reach the output width (>1 = soft picture)."""
    return out_w / rect[2]


def video_filter(rect: tuple[int, int, int, int], fps: int = OUT_FPS,
                 out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    x, y, w, h = rect
    return f"crop={w}:{h}:{x}:{y},scale={out_w}:{out_h}:flags=lanczos,fps={fps},setsar=1,format=yuv420p"


def probe(path: Path, ffmpeg: str | None = None) -> dict:
    """Size, fps, duration and whether there is sound (from ffmpeg's banner, no ffprobe needed)."""
    ffmpeg = ffmpeg or find_ffmpeg()
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    size = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", info)
    if not size:
        raise RuntimeError(f"No video track in {path.name}")
    fps = re.search(r"(\d+(?:\.\d+)?) fps", info)
    dur = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", info)
    seconds = (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else 0.0
    return {
        "width": int(size.group(1)),
        "height": int(size.group(2)),
        "fps": float(fps.group(1)) if fps else 30.0,
        "duration": seconds,
        "has_audio": bool(re.search(r"Stream #.*Audio:", info)),
    }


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

    ffmpeg = find_ffmpeg()

    def decode(path: Path, start: float | None, length: float | None):
        cmd = [ffmpeg, "-v", "error"]
        if start:
            cmd += ["-ss", f"{start:.3f}"]
        cmd += ["-i", str(path)]
        if length:
            cmd += ["-t", f"{length:.3f}"]
        cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
        proc = subprocess.run(cmd, capture_output=True)
        if proc.returncode != 0 or not proc.stdout:
            raise RuntimeError(f"Could not read the audio of {path.name}")
        return np.frombuffer(proc.stdout, dtype=np.float32).copy()

    needle = decode(clip, clip_start, seconds)
    hay = decode(master, None, None)
    if len(needle) < sr * 2:
        raise RuntimeError("Not enough sound in the recording to match it (need at least 2 s).")
    if len(hay) < len(needle):
        raise RuntimeError("The recording is longer than the master.")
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
    return {
        "start": start,
        "end": end,
        "cx": num("cx", 0.5, 0.0, 1.0),
        "cy": num("cy", 0.5, 0.0, 1.0),
        "zoom": num("zoom", 1.0, 1.0, MAX_ZOOM),
        "audio": audio,
        "master": raw.get("master") or None,
        "fade_in": num("fade_in", 0.0, 0.0, 10.0),
        "fade_out": num("fade_out", 0.0, 0.0, 10.0),
        "fps": int(num("fps", OUT_FPS, 24, 60)),
    }


def export(src: Path, output: Path, settings: dict, info: dict, *, master: Path | None = None,
           master_position: float | None = None, on_progress=None, cancel_check=None) -> dict:
    """Trim + crop to 1080x1920 + constant frame rate + chosen sound, written through ``output``.

    ``master_position`` is where ``settings['start']`` of the recording sits inside ``master``
    (see ``find_in_master``). The caller moves the scratch file into place.
    """
    ffmpeg = find_ffmpeg()
    s = normalise_settings(settings, info)
    length = s["end"] - s["start"]
    if length < 0.2:
        raise RuntimeError("The selected range is too short.")
    rect = crop_rect(info["width"], info["height"], s["cx"], s["cy"], s["zoom"])

    cmd = [ffmpeg, "-v", "error", "-y", "-ss", f"{s['start']:.3f}", "-t", f"{length:.3f}", "-i", str(src)]
    use_master = s["audio"] == "master" and master is not None and master_position is not None
    if use_master:
        cmd += ["-ss", f"{max(0.0, master_position):.3f}", "-t", f"{length:.3f}", "-i", str(master)]
    cmd += ["-map", "0:v:0", "-vf", video_filter(rect, s["fps"])]
    if s["audio"] == "mute" or (not use_master and not info.get("has_audio")):
        cmd += ["-an"]
    else:
        afilters = []
        if s["fade_in"]:
            afilters.append(f"afade=t=in:st=0:d={min(s['fade_in'], length):.3f}")
        if s["fade_out"]:
            d = min(s["fade_out"], length)
            afilters.append(f"afade=t=out:st={max(0.0, length - d):.3f}:d={d:.3f}")
        cmd += ["-map", "1:a:0" if use_master else "0:a:0"]
        if afilters:
            cmd += ["-af", ",".join(afilters)]
        cmd += [*YOUTUBE_AUDIO_ARGS]
    cmd += [*video_encode_args("youtube"), "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(output)]

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            if cancel_check and cancel_check():
                proc.kill()
                raise EditCancelled()
            if line.startswith("out_time_ms=") and on_progress:
                try:
                    done = int(line.split("=")[1]) / 1e6
                    on_progress(clamp(done / length, 0.0, 1.0))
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
    return {
        "seconds": length,
        "rect": rect,
        "upscale": upscale_factor(rect),
        "audio": "master" if use_master else ("mute" if s["audio"] == "mute" else "recording"),
        "width": OUT_W,
        "height": OUT_H,
        "fps": s["fps"],
    }
