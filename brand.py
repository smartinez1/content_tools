"""The producer tag and the logo cards that open and close an edit.

The tag is one audio file for the whole project (every song uses it). For a song it is
  * repitched up so it is in the song's key (the signature is recorded in C),
  * shaped with a few basic effects (tone, reverb, fade),
  * and set to a loudness relative to the music it sits next to.
The logo cards are the static logo picture (the Snippets end card) before and after the clip.
"""

from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from lyrics_sync import find_ffmpeg, video_encode_args
from snippets import TRANSITIONS, apply_transitions, card_frame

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
    "fade_in": 0.15,       # seconds, a soft attack
    "fade_out": 0.6,       # seconds
    "placement": "start",  # start | end | both
    "tag_bpm": 140.0,      # the tempo the signature was made at
    "match_tempo": True,   # stretch it (pitch kept) to the song's tempo
    # logo card effects (the Snippets transitions): how each card appears and goes away. Gentle by default.
    "fx_seconds": 0.8,
    "start_in": ["fade"], "start_out": [],
    "end_in": [], "end_out": ["fade"],
    "blend_seconds": 0.8,  # the cards cross-fade with the clip (picture and sound); 0 = hard cut
}
LIMITS = {"level_db": (-24.0, 12.0), "reverb": (0, 100), "tone_hz": (0, 20000), "fade_out": (0.0, 3.0), "fade_in": (0.0, 2.0), "blend_seconds": (0.0, 2.0),
          "tag_bpm": (40.0, 300.0), "fx_seconds": (0.2, 1.5)}
FX_LISTS = ("start_in", "start_out", "end_in", "end_out")


def clean_settings(raw: dict | None, base: dict | None = None) -> dict:
    """Validated settings (never trusts the browser); missing keys come from ``base`` / the defaults."""
    out = {**DEFAULTS, **(base or {})}
    raw = raw if isinstance(raw, dict) else {}
    if raw.get("tag_note") in NOTES:
        out["tag_note"] = raw["tag_note"]
    for key in FX_LISTS:
        if isinstance(raw.get(key), list):
            chosen = set(raw[key])
            out[key] = [t for t in TRANSITIONS if t in chosen]  # the Snippets order
    for key in ("repitch", "closest", "auto_level", "match_tempo"):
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


def tempo_ratio(song_bpm: float | None, tag_bpm: float | None) -> float:
    """How much faster the tag must play to sit on the song's tempo. Half and double time count as the
    same tempo (a 70 BPM song is a 140 BPM song), so the stretch stays small."""
    if not song_bpm or not tag_bpm:
        return 1.0
    nearest = min((song_bpm * k for k in (0.5, 1.0, 2.0)), key=lambda b: abs(math.log(b / tag_bpm)))
    return nearest / tag_bpm


def _atempo(factor: float) -> list[str]:
    """``atempo`` stages for any factor (each stage only takes 0.5 to 2)."""
    out = []
    while factor > 2.0:
        out.append("atempo=2.0")
        factor /= 2.0
    while factor < 0.5:
        out.append("atempo=0.5")
        factor *= 2.0
    out.append(f"atempo={factor:.6f}")
    return out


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

def _shape(settings: dict, shift: int, speed: float = 1.0) -> list[str]:
    """Filters for pitch, tempo, tone and reverb (everything but the level, which needs a measurement).
    ``speed`` > 1 plays the tag faster without changing its pitch."""
    f = [f"aresample={SR}", "aformat=channel_layouts=stereo"]
    r = 2.0 ** (shift / 12.0)
    if shift:
        f += [f"asetrate={SR * r:.3f}", f"aresample={SR}"]  # pitch by resampling (this also changes the speed)
    if shift or abs(speed - 1.0) > 0.005:
        f += _atempo(speed / r)  # undo that speed change and apply the tempo match
    if settings.get("tone_hz"):
        f.append(f"lowpass=f={int(settings['tone_hz'])}")
    amount = float(settings.get("reverb", 0)) / 100.0
    if amount > 0:
        f += ["apad=pad_dur=1.5",
              f"aecho=0.85:0.9:40|75|120|190:{0.55 * amount:.3f}|{0.45 * amount:.3f}|{0.35 * amount:.3f}|{0.25 * amount:.3f}"]
    return f


def process_tag(tag: Path, out: Path, settings: dict, song_key: str | None, music_lufs: float | None,
                song_bpm: float | None = None) -> dict:
    """Write the tag as it should sound for this song to ``out`` (stereo wav). Returns what was done."""
    settings = clean_settings(settings)
    shift = semitones(song_key, settings)
    speed = tempo_ratio(song_bpm, settings["tag_bpm"]) if settings["match_tempo"] else 1.0
    work = Path(tempfile.mkdtemp(prefix="tag_"))
    shaped = work / "shaped.wav"
    ffmpeg = find_ffmpeg()
    try:
        subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-y", "-i", str(tag), "-vn", "-af",
                        ",".join(_shape(settings, shift, speed)), str(shaped)], check=True, capture_output=True)
        own = measure_lufs(shaped)
        if settings["auto_level"]:
            gain = music_lufs + settings["level_db"] - own if music_lufs is not None and own is not None else 0.0
        else:
            gain = settings["level_db"]
        gain = min(18.0, max(-30.0, gain))
        dur = _duration(shaped)
        chain = [f"volume={gain:.2f}dB"]
        fin = min(settings["fade_in"], dur / 2)
        if fin > 0:
            chain.append(f"afade=t=in:st=0:d={fin:.3f}")
        fade = min(settings["fade_out"], dur)
        if fade > 0:
            chain.append(f"afade=t=out:st={max(0.0, dur - fade):.3f}:d={fade:.3f}")
        chain.append("alimiter=limit=0.95")
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-y", "-i", str(shaped), "-af", ",".join(chain),
                        "-ar", str(SR), "-ac", "2", str(out)], check=True, capture_output=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"semitones": shift, "speed": round(speed, 3), "gain_db": round(gain, 1), "seconds": round(_duration(out), 2),
            "target": target_note(song_key)}


def tag_info(tag: Path) -> dict:
    return {"name": tag.name, "seconds": round(_duration(tag), 2), "lufs": measure_lufs(tag)}


# ---------------- logo cards around a clip ----------------

def card_seconds(settings: dict, tag_len: float, tag_at: str, intro: bool, outro: bool,
                 intro_min: float = 1.5, outro_min: float = 2.0) -> tuple[float, float]:
    """How long each card lasts: long enough for its effects, the blend into the clip and the tag on it
    (the tag may end halfway through the blend, so it fades into the song)."""
    fx = float(settings["fx_seconds"])
    blend = float(settings["blend_seconds"])
    on_start = tag_len > 0 and tag_at in ("start", "both")
    on_end = tag_len > 0 and tag_at in ("end", "both")
    d_in = max(intro_min, (tag_len + blend / 2) if on_start else 0.0,
               fx * (bool(settings["start_in"]) + bool(settings["start_out"])) + blend + 0.4)
    d_out = max(outro_min, (tag_len + blend / 2) if on_end else 0.0,
                fx * (bool(settings["end_in"]) + bool(settings["end_out"])) + blend + 0.4)
    return (d_in if intro else 0.0), (d_out if outro else 0.0)


def render_card(out: Path, card: np.ndarray, *, fps: float, seconds: float, fx_in, fx_out, fx_seconds: float,
                audio: Path | None = None, seed: int = 7) -> Path:
    """The logo card as a finished mp4 piece (picture + sound): grain and flicker like the Snippets end card,
    ``fx_in`` effects as it appears (first ``fx_seconds``), ``fx_out`` as it goes (last ``fx_seconds``), the
    ``audio`` file (the tag) from the start or silence. Encoded like an edit export so it can be joined to one
    without re-encoding that."""
    h, w = card.shape[:2]
    n = max(1, round(seconds * fps))
    rng = np.random.default_rng(seed)
    cmd = [find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
           "-r", f"{fps:g}", "-i", "-"]
    cmd += ["-i", str(audio)] if audio else ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"]
    cmd += ["-vf", "scale=out_color_matrix=bt709", "-af", "apad,aresample=48000" if audio else "aresample=48000",
            "-t", f"{n / fps:.4f}", *(video_encode_args("youtube") or []), "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
            "-ac", "2", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for i in range(n):
            t = i / fps
            frame = card_frame(card, rng)
            if fx_in and t < fx_seconds:
                frame = apply_transitions(frame, fx_in, 1.0 - t / fx_seconds, rng)
            left = seconds - t
            if fx_out and left < fx_seconds:
                frame = apply_transitions(frame, fx_out, 1.0 - left / fx_seconds, rng)
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait() != 0:
            raise RuntimeError(f"Could not render the logo card: {err[-300:]}")
    except BrokenPipeError:
        raise RuntimeError(f"Could not render the logo card: {proc.stderr.read().decode(errors='replace')[-300:]}")
    finally:
        if proc.poll() is None:
            proc.kill()
        if proc.stderr:
            proc.stderr.close()
    return out


def _streams(path: Path) -> dict:
    """Codec facts from ffmpeg's banner: what a copy-join needs to compare."""
    info = subprocess.run([find_ffmpeg(), "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    line = next((ln for ln in info.splitlines() if "Video:" in ln), "")
    codec, pix = re.search(r"Video: (\w+)", line), re.search(r", (yuv\w+)", line)
    size, rate = re.search(r", (\d{2,5})x(\d{2,5})", line), re.search(r"([\d.]+) fps", line)
    v = (codec.group(1), pix.group(1), int(size.group(1)), int(size.group(2)), float(rate.group(1))) if codec and pix and size and rate else None
    a = re.search(r"Audio: (\w+).*?, (\d+) Hz, (\w+)", info)
    return {"v": v,
            "a": (a.group(1), int(a.group(2)), a.group(3)) if a else None}


def wrap_clip(clip: Path, out: Path, *, width: int, height: int, fps: float, seconds: float,
              intro_video: Path | None, outro_video: Path | None, blend: float = 0.0) -> str:
    """``clip`` with the finished card pieces before and/or after it. With ``blend`` > 0 the pieces cross-fade
    (picture and sound) over that many seconds, which needs one re-encode. With a hard cut (``blend`` 0) pieces
    that match the clip's streams (they are made to) are joined by copying, so a long, grainy clip is not
    encoded again. Returns ``"copy"`` or ``"re-encode"``."""
    pieces = [x for x in (intro_video, clip, outro_video) if x]
    want_v = ("h264", "yuv420p", width, height)
    got = [_streams(x) for x in pieces]
    same = blend <= 0 and all(g["v"] and g["v"][:4] == want_v and abs(g["v"][4] - fps) < 0.05 and g["a"] == ("aac", 48000, "stereo")
               for g in got)
    if same:
        listing = out.with_suffix(".txt")
        listing.write_text("".join(f"file '{str(x).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n" for x in pieces),
                           encoding="utf-8")
        try:
            res = subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                                  "-i", str(listing), "-c", "copy", "-movflags", "+faststart", str(out)],
                                 capture_output=True, text=True)
        finally:
            listing.unlink(missing_ok=True)
        if res.returncode == 0:
            return "copy"
    cmd = [find_ffmpeg(), "-hide_banner", "-v", "error", "-y"]
    graph: list[str] = []
    labels = []
    n = 0
    for i, piece in enumerate(pieces):
        cmd.extend(["-i", str(piece)])
        v = n
        n += 1
        a = f"[{v}:a]"
        if not got[i]["a"]:  # a clip without sound gets silence of its length
            cmd.extend(["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"])
            a = f"[{n}:a]"
            n += 1
        graph.append(f"[{v}:v]fps={fps:g},scale={width}:{height},setsar=1,format=yuv420p,setpts=PTS-STARTPTS,settb=AVTB[v{i}]")
        graph.append(f"{a}aresample={SR},aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
        labels.append((f"[v{i}]", f"[a{i}]"))
    if blend > 0 and len(pieces) > 1:
        lengths = [_duration(x) for x in pieces]
        b = max(0.05, min(blend, *(d / 2 for d in lengths)))
        vcur, acur, total = labels[0][0], labels[0][1], lengths[0]
        for i in range(1, len(pieces)):
            graph.append(f"{vcur}{labels[i][0]}xfade=transition=fade:duration={b:.3f}:offset={max(0.0, total - b):.3f}[x{i}]")
            graph.append(f"{acur}{labels[i][1]}acrossfade=d={b:.3f}[y{i}]")
            vcur, acur, total = f"[x{i}]", f"[y{i}]", total + lengths[i] - b
        graph.append(f"{vcur}null[v]")
        graph.append(f"{acur}anull[a]")
    else:
        graph.append(f"{''.join(v + a for v, a in labels)}concat=n={len(labels)}:v=1:a=1[v][a]")
    cmd += ["-filter_complex", ";".join(graph), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "320k",
            "-ar", "48000", "-movflags", "+faststart", str(out)]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"Adding the logo failed: {res.stderr[-300:]}")
    return "re-encode"
