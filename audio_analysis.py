"""Song metadata (tempo, key, length) and the beat grid of a recording.

Used by the Edit tab to lock cut points to the beat, and shown next to the song so the numbers are
at hand. Everything runs on a mono 22.05 kHz copy of the sound, so any ffmpeg-readable file works
(a master .wav/.mp3 or a screen recording).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import numpy as np

from media import (  # noqa: F401 (measure_lufs: the analysis' loudness lives here)
    decode_mono,
    measure_lufs,
)

SR = 22050
NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
# Krumhansl-Kessler key profiles (how much each pitch class says "this is the tonic")
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])
MIN_BEATS = 8
MAX_GRID_ERROR = 0.05  # s: beats further than this from a steady grid mean the tempo is not steady


def transpose_key(key: str | None, semitones: int) -> str | None:
    """``"A minor"`` moved up ``semitones`` -> ``"B minor"`` (``None`` stays ``None``)."""
    m = re.match(r"^\s*([A-G]#?)\s+(major|minor)\s*$", key or "", re.I)
    if not m:
        return key
    return f"{NOTES[(NOTES.index(m.group(1).upper()) + int(semitones)) % 12]} {m.group(2).lower()}"


def _load(path: Path) -> np.ndarray:
    return decode_mono(path, SR)


def _tempo_of(value) -> float:
    return float(np.atleast_1d(value)[0])


def detect_key(y: np.ndarray) -> dict | None:
    """Best-fitting major/minor key from the average pitch-class energy; ``None`` for silence."""
    import librosa

    chroma = librosa.feature.chroma_stft(y=y, sr=SR).mean(axis=1)
    if not np.isfinite(chroma).all() or chroma.sum() <= 0:
        return None
    best = None
    for mode, profile in (("major", _MAJOR), ("minor", _MINOR)):
        for tonic in range(12):
            score = float(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1])
            if best is None or score > best[0]:
                best = (score, tonic, mode)
    score, tonic, mode = best
    return {"key": f"{NOTES[tonic]} {mode}", "tonic": NOTES[tonic], "mode": mode, "confidence": round(score, 2)}


def analyse_track(path: Path) -> dict:
    """Length, tempo and key of an audio file."""
    import librosa

    y = _load(path)
    duration = len(y) / SR
    out: dict = {"duration": round(duration, 2), "bpm": None, "key": None}
    if duration < 5:
        return out
    tempo, frames = librosa.beat.beat_track(y=y, sr=SR)
    bpm = _tempo_of(tempo)
    grid = fit_grid(y, librosa.frames_to_time(frames, sr=SR))  # the fitted tempo is exact where the tracker's is rounded
    if grid["bpm"]:
        bpm = grid["bpm"]
    out["bpm"] = round(bpm, 1) if bpm > 0 else None
    k = detect_key(y)
    if k:
        out.update(key=k["key"], key_confidence=k["confidence"])
    out["lufs"] = measure_lufs(path)
    return out


def fit_grid(y: np.ndarray, beats: np.ndarray, bpm_hint: float | None = None) -> dict:
    """A steady beat grid across the whole sound.

    The tracked beats give the rough tempo; the exact tempo and the phase are then the pair whose
    grid lands on the strongest onsets (kicks, snares). That survives the tracker skipping a beat or
    sitting on the off-beat, which a straight fit through its beats does not. Tempo is assumed
    steady, as it is for anything made in a DAW.

    ``bpm_hint`` (a tempo the user set by hand) replaces the tracker's rough tempo: the grid is built
    at that tempo (searching only a couple of percent either side) even when the tracker disagrees.
    """
    import librosa

    beats = np.asarray(beats, dtype=float)
    duration = len(y) / SR
    if duration < 5 or (not bpm_hint and len(beats) < MIN_BEATS):
        return {"bpm": None, "beats": [], "regular": False}
    hop = 128
    env = librosa.onset.onset_strength(y=y, sr=SR, hop_length=hop)
    env = env / (env.max() or 1.0)
    fps = SR / hop
    if bpm_hint:
        rough, spread = 60.0 / float(bpm_hint), np.linspace(0.98, 1.02, 41)
    else:
        rough, spread = float(np.median(np.diff(beats))), np.linspace(0.96, 1.04, 81)
    best = None
    for period in rough * spread:
        n = int(duration / period)
        k = np.arange(n)
        for phase in np.linspace(0.0, period, 48, endpoint=False):
            t = phase + k * period
            score = float(np.interp(t * fps, np.arange(len(env)), env).mean())
            if best is None or score > best[0]:
                best = (score, period, phase)
    _score, period, phase = best
    # refine the phase around the winner at the onset's own resolution
    fine = np.linspace(phase - period / 48, phase + period / 48, 21)
    k = np.arange(int(duration / period))
    scores = [float(np.interp((f + k * period) * fps, np.arange(len(env)), env).mean()) for f in fine]
    phase = float(fine[int(np.argmax(scores))]) % period
    grid = phase + period * np.arange(int((duration - phase) / period) + 1)
    return {"bpm": round(60.0 / period, 2), "beats": [round(float(t), 3) for t in grid], "regular": True}


def beat_grid(path: Path, cache_dir: Path | None = None, bpm_hint: float | None = None) -> dict:
    """``{"bpm", "beats": [seconds...], "regular", "duration"}`` for a recording (cached on disk).
    ``bpm_hint``: a tempo set by hand, which the grid then follows instead of the detected one."""
    import librosa

    stat = path.stat()
    cache = None
    if cache_dir is not None:
        digest = hashlib.sha1(f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}|{bpm_hint or ''}".encode()).hexdigest()[:16]
        cache = cache_dir / f"{digest}.json"
        if cache.is_file():
            try:
                return json.loads(cache.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    y = _load(path)
    duration = len(y) / SR
    result = {"bpm": None, "beats": [], "regular": False, "duration": round(duration, 2)}
    if duration >= 5:
        _tempo, frames = librosa.beat.beat_track(y=y, sr=SR)
        result.update(fit_grid(y, librosa.frames_to_time(frames, sr=SR), bpm_hint))
        result["from_hint"] = bool(bpm_hint and result["bpm"])
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(result), encoding="utf-8")
    return result
