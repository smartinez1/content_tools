"""Time maths for song versions (a master sped up / slowed down, maybe transposed).

A version is the original master warped from 0:00, so version time = master time / ``ratio`` where
``ratio = version BPM / original BPM``. A video that uses a version is sped up by the same ratio:
source time ``t`` plays at output time ``t / ratio``.
"""

from __future__ import annotations

MIN_RATIO, MAX_RATIO = 0.25, 4.0


def ratio_of(version_bpm, original_bpm) -> float | None:
    """version BPM / original BPM (``None`` when either is unknown or the result is absurd)."""
    try:
        r = float(version_bpm) / float(original_bpm)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return r if MIN_RATIO <= r <= MAX_RATIO else None


def video_filter(ratio: float) -> str:
    """Speed the picture up (ratio > 1) or slow it down; goes first in a filter chain."""
    return f"setpts=(PTS-STARTPTS)/{ratio:.6f}"


def warp_timings(lines: list[dict], offset: float, ratio: float) -> list[dict]:
    """Lyric lines moved to output time: ``t -> (t + offset) / ratio`` (words too). The result is meant to
    be used with a time offset of 0, so it also does what ``lyrics_sync.shift_timings`` does for an offset:
    nothing starts before 0 and lines that end up entirely before 0 (sung before the clip begins) are
    dropped. Without that every earlier line would flash by in turn at the start of the clip."""
    def move(t) -> float:
        return max(0.0, (float(t) + offset) / ratio)

    out = []
    for ln in lines:
        if (float(ln["end"]) + offset) / ratio <= 0:
            continue
        item = {**ln, "start": move(ln["start"]), "end": move(ln["end"])}
        if isinstance(ln.get("words"), list):
            item["words"] = [{**w, "start": move(w["start"]), "end": move(w["end"])} for w in ln["words"]]
        out.append(item)
    return out


def audio_args(file, start: float, length: float) -> tuple[list[str], list[str]]:
    """ffmpeg input arguments for ``length`` seconds of ``file`` from ``start``, plus the filters to put
    on that sound. A negative ``start`` (the song begins after the picture does) pads silence first."""
    if start >= 0:
        return ["-ss", f"{start:.3f}", "-t", f"{length:.3f}", "-i", str(file)], []
    ms = int(round(-start * 1000))
    return ["-t", f"{max(0.0, length + start):.3f}", "-i", str(file)], [f"adelay={ms}:all=1"]
