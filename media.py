"""Small ffmpeg helpers every module shares: finding ffmpeg, reading a file's facts, decoding sound for
analysis, measuring loudness and building fade filters."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import numpy as np

INSTALL_HINT = "ffmpeg not found. Install it with 'brew install ffmpeg' or 'pip install imageio-ffmpeg'."


def find_ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError:
        raise RuntimeError(INSTALL_HINT) from None


def probe(path: Path, ffmpeg: str | None = None) -> dict:
    """Size, fps, duration and whether there is sound (from ffmpeg's banner, no ffprobe needed)."""
    ffmpeg = ffmpeg or find_ffmpeg()
    info = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    size = re.search(r"Video:.*?, (\d{2,5})x(\d{2,5})", info)
    if not size:
        raise RuntimeError(f"No video track in {Path(path).name}")
    fps = re.search(r"(\d+(?:\.\d+)?) fps", info)
    return {
        "width": int(size.group(1)),
        "height": int(size.group(2)),
        "fps": float(fps.group(1)) if fps else 30.0,
        "duration": _banner_duration(info),
        "has_audio": bool(re.search(r"Stream #.*Audio:", info)),
    }


def _banner_duration(banner: str) -> float:
    dur = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", banner)
    return (int(dur.group(1)) * 3600 + int(dur.group(2)) * 60 + float(dur.group(3))) if dur else 0.0


def duration(path: Path) -> float:
    """Length in seconds of any media file (audio or video); 0 when it can't be read."""
    info = subprocess.run([find_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    return _banner_duration(info)


def decode_mono(path: Path, sr: int, start: float = 0.0, length: float | None = None) -> np.ndarray:
    """A stretch of a file's sound as mono float32 at ``sr`` Hz (any ffmpeg-readable file)."""
    cmd = [find_ffmpeg(), "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(f"Could not read the audio of {Path(path).name}")
    return np.frombuffer(proc.stdout, dtype=np.float32).copy()


def decode_stereo(path: Path, sr: int = 48000, start: float = 0.0, length: float | None = None) -> np.ndarray:
    """A stretch of a file's sound as stereo float32 ``(samples, 2)`` at ``sr`` Hz; empty when it has no sound."""
    cmd = [find_ffmpeg(), "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if length:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-vn", "-ac", "2", "-ar", str(sr), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        return np.zeros((0, 2), np.float32)
    return np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2).copy()


def measure_lufs(path: Path, start: float = 0.0, length: float | None = None) -> float | None:
    """Integrated loudness (LUFS, EBU R128) of a stretch of a file; ``None`` when silent or unreadable."""
    cmd = [find_ffmpeg(), "-hide_banner", "-nostats"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-i", str(path), "-vn", "-af", "ebur128=framelog=quiet", "-f", "null", "-"]
    err = subprocess.run(cmd, capture_output=True, text=True).stderr
    found = re.findall(r"\bI:\s+(-?\d+(?:\.\d+)?) LUFS", err)
    value = float(found[-1]) if found else None
    return value if value is not None and value > -70 else None


def afade(kind: str, start: float, seconds: float, curve: str | None = None) -> str:
    """One ``afade`` filter: ``kind`` is ``"in"`` or ``"out"``."""
    return f"afade=t={kind}:st={max(0.0, start):.3f}:d={seconds:.3f}" + (f":curve={curve}" if curve else "")


def fade_filters(length: float, fade_in: float = 0.0, fade_out: float = 0.0, curve: str | None = None) -> list[str]:
    """Fade-in at the start and fade-out at the end of a ``length`` seconds long sound."""
    out = []
    if fade_in > 0:
        out.append(afade("in", 0.0, min(fade_in, length), curve))
    if fade_out > 0:
        d = min(fade_out, length)
        out.append(afade("out", length - d, d, curve))
    return out
