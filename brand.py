"""The producer tag and the logo cards that open and close an edit.

The tag is one audio file for the whole project (every song uses it). For a song it is
  * repitched up so it is in the song's key (the signature is recorded in C),
  * shaped with a few basic effects (tone, reverb, fade),
  * and set to a loudness relative to the music it sits next to.
The logo cards are the static logo picture (the Snippets end card) before and after the clip.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import cv2

from lyrics_sync import YOUTUBE_AUDIO_ARGS, find_ffmpeg, video_encode_args

NOTES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".aif", ".aiff"}
SR = 48000
PLACEMENTS = ("start", "end", "both")

DEFAULTS = {
    "tag_note": "C",       # the key the signature was recorded in
    "repitch": True,       # move it to the song's key
    "closest": False,      # False: always up (0-11 semitones); True: the shortest way, may go down
    "auto_level": True,    # fit the loudness to the music
    "level_db": -3.0,      # tag loudness relative to the music (auto_level) / plain gain (otherwise)
    "reverb": 0,           # 0-100 %
    "tone_hz": 0,          # low-pass cutoff, 0 = off
    "fade_out": 0.3,       # seconds
    "placement": "start",  # start | end | both
}
LIMITS = {"level_db": (-24.0, 12.0), "reverb": (0, 100), "tone_hz": (0, 20000), "fade_out": (0.0, 3.0)}


def clean_settings(raw: dict | None, base: dict | None = None) -> dict:
    """Validated settings (never trusts the browser); missing keys come from ``base`` / the defaults."""
    out = {**DEFAULTS, **(base or {})}
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("tag_note") in NOTES:
        out["tag_note"] = raw["tag_note"]
    for key in ("repitch", "closest", "auto_level"):
        if key in raw:
            out[key] = bool(raw[key])
    if raw.get("placement") in PLACEMENTS:
        out["placement"] = raw["placement"]
    for key, (lo, hi) in LIMITS.items():
        if key in raw:
            try:
                v = float(raw[key])
            except (TypeError, ValueError):
                continue
            if v == v:
                out[key] = min(hi, max(lo, v))
    return out


# ---------------- key ----------------

def target_note(song_key: str | None) -> str | None:
    """The note the tag should sound on for a song key such as ``"E minor"``: the tonic of a major key,
    the relative major's tonic for a minor key (so a tag in C fits A minor as well as C major)."""
    m = re.match(r"^([A-G]#?) (major|minor)$", song_key or "")
    if not m:
        return None
    i = NOTES.index(m.group(1))
    return NOTES[(i + 3) % 12] if m.group(2) == "minor" else NOTES[i]


def semitones(song_key: str | None, settings: dict) -> int:
    """How far the tag moves: up from its own key to the song's target note (shortest way when allowed)."""
    target = target_note(song_key)
    if target is None or not settings.get("repitch", True):
        return 0
    shift = (NOTES.index(target) - NOTES.index(settings.get("tag_note", "C"))) % 12
    if settings.get("closest") and shift > 6:
        shift -= 12
    return shift


# ---------------- loudness ----------------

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


def _duration(path: Path) -> float:
    info = subprocess.run([find_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", info)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0


# ---------------- the tag ----------------

def _shape(settings: dict, shift: int) -> list[str]:
    """Filters for pitch, tone and reverb (everything but the level, which needs a measurement)."""
    f = [f"aresample={SR}", "aformat=channel_layouts=stereo"]
    if shift:
        r = 2.0 ** (shift / 12.0)
        # pitch by resampling, then undo the speed change so the tag keeps its length
        f += [f"asetrate={SR * r:.3f}", f"aresample={SR}", f"atempo={1 / r:.6f}"]
    if settings.get("tone_hz"):
        f.append(f"lowpass=f={int(settings['tone_hz'])}")
    amount = float(settings.get("reverb", 0)) / 100.0
    if amount > 0:
        f += ["apad=pad_dur=1.5",
              f"aecho=0.85:0.9:40|75|120|190:{0.55 * amount:.3f}|{0.45 * amount:.3f}|{0.35 * amount:.3f}|{0.25 * amount:.3f}"]
    return f


def process_tag(tag: Path, out: Path, settings: dict, song_key: str | None, music_lufs: float | None) -> dict:
    """Write the tag as it should sound for this song to ``out`` (stereo wav). Returns what was done."""
    settings = clean_settings(settings)
    shift = semitones(song_key, settings)
    work = Path(tempfile.mkdtemp(prefix="tag_"))
    shaped = work / "shaped.wav"
    ffmpeg = find_ffmpeg()
    try:
        subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-y", "-i", str(tag), "-vn", "-af",
                        ",".join(_shape(settings, shift)), str(shaped)], check=True, capture_output=True)
        own = measure_lufs(shaped)
        if settings["auto_level"]:
            gain = music_lufs + settings["level_db"] - own if music_lufs is not None and own is not None else 0.0
        else:
            gain = settings["level_db"]
        gain = min(18.0, max(-30.0, gain))
        dur = _duration(shaped)
        chain = [f"volume={gain:.2f}dB"]
        fade = min(settings["fade_out"], dur)
        if fade > 0:
            chain.append(f"afade=t=out:st={max(0.0, dur - fade):.3f}:d={fade:.3f}")
        chain.append("alimiter=limit=0.95")
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-y", "-i", str(shaped), "-af", ",".join(chain),
                        "-ar", str(SR), "-ac", "2", str(out)], check=True, capture_output=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"semitones": shift, "gain_db": round(gain, 1), "seconds": round(_duration(out), 2),
            "target": target_note(song_key)}


def tag_info(tag: Path) -> dict:
    return {"name": tag.name, "seconds": round(_duration(tag), 2), "lufs": measure_lufs(tag)}


# ---------------- logo cards around a clip ----------------

def write_card(png: Path, build, logo: Path | None, width: int, height: int, text: str) -> Path:
    """Render a logo card (``build`` is ``snippets.build_end_card``) to a PNG."""
    cv2.imwrite(str(png), build(width, height, logo, text))
    return png


def wrap_clip(clip: Path, out: Path, *, width: int, height: int, fps: float, seconds: float, has_audio: bool,
              intro_png: Path | None, outro_png: Path | None, tag_wav: Path | None, tag_at: str = "start",
              intro_min: float = 1.5, outro_min: float = 2.0) -> dict:
    """``clip`` with a logo card before and/or after it, the tag sounding on the start and/or end card.
    Re-encodes the whole video (the pieces would otherwise need identical stream parameters)."""
    tag_len = _duration(tag_wav) if tag_wav else 0.0
    on_start = bool(tag_wav) and tag_at in ("start", "both")
    on_end = bool(tag_wav) and tag_at in ("end", "both")
    # a card lasts as long as the tag on it (plus a breath); the tag may spill onto a card-less side
    d_in = max(intro_min, tag_len + 0.3) if on_start else intro_min
    d_out = max(outro_min, tag_len + 0.3) if on_end else outro_min
    cmd = [find_ffmpeg(), "-hide_banner", "-v", "error", "-y"]
    n = 0
    parts: list[str] = []
    graph: list[str] = []

    def add_card(png: Path, dur: float, with_tag: bool, fade: str) -> None:
        nonlocal n
        cmd.extend(["-loop", "1", "-framerate", f"{fps:g}", "-t", f"{dur:.3f}", "-i", str(png)])
        v = n
        n += 1
        if with_tag and tag_wav:
            cmd.extend(["-i", str(tag_wav)])
            a_src = f"[{n}:a]apad,atrim=0:{dur:.3f},"
        else:
            cmd.extend(["-f", "lavfi", "-t", f"{dur:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"])
            a_src = f"[{n}:a]"
        n += 1
        i = len(parts)
        graph.append(f"[{v}:v]fps={fps:g},scale={width}:{height},setsar=1,format=yuv420p,{fade}[v{i}]")
        graph.append(f"{a_src}aresample={SR},aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
        parts.append(f"[v{i}][a{i}]")

    def add_main() -> None:
        nonlocal n
        cmd.extend(["-i", str(clip)])
        v = n
        n += 1
        a = f"[{v}:a]"
        if not has_audio:
            cmd.extend(["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"])
            a = f"[{n}:a]"
            n += 1
        i = len(parts)
        graph.append(f"[{v}:v]fps={fps:g},scale={width}:{height},setsar=1,format=yuv420p[v{i}]")
        graph.append(f"{a}aresample={SR},aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
        parts.append(f"[v{i}][a{i}]")

    if intro_png:
        add_card(intro_png, d_in, on_start, "fade=t=in:st=0:d=0.3")
    add_main()
    if outro_png:
        add_card(outro_png, d_out, on_end, f"fade=t=out:st={max(0.0, d_out - 0.5):.3f}:d=0.5")
    graph.append(f"{''.join(parts)}concat=n={len(parts)}:v=1:a=1[v][a]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
            *(video_encode_args("youtube") or []), *YOUTUBE_AUDIO_ARGS, "-movflags", "+faststart", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Adding the logo failed: {res.stderr[-300:]}")
    return {"intro": d_in if intro_png else 0.0, "outro": d_out if outro_png else 0.0}
