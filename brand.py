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

import audio_fx
import intro as hook
from lyrics_sync import video_encode_args
from media import decode_stereo, duration, fade_filters, find_ffmpeg, measure_lufs
from snippets import TRANSITIONS, card_frame_at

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
    "delay": 0,            # 0-100 %: echoes synced to the song's tempo (a dotted eighth)
    "fade_in": 0.15,       # seconds, a soft attack
    "fade_out": 0.6,       # seconds
    "trim_start": 0.0,     # seconds cut from the start of the recording
    "trim_end": 0.0,       # where the recording ends (seconds into it), 0 = keep it to the end
    "placement": "start",  # start | end | both
    "tag_bpm": 140.0,      # the tempo the signature was made at
    "match_tempo": True,   # stretch it (pitch kept) to the song's tempo
    # logo card effects (the Snippets transitions): how each card appears and goes away. Gentle by default.
    "fx_seconds": 0.8,
    "start_in": ["fade"], "start_out": [],
    "end_in": [], "end_out": ["fade"],
    "blend_seconds": 0.8,  # the cards cross-fade with the clip (picture and sound); 0 = hard cut
    # the song around the cards (Edit exports and Snippets); a song's own values (song.json "sound") override these
    "swell_seconds": 3.6,  # fade in: how far ahead of the clip the reverse-reverb swell starts; 0 = off
    "swell_source": 4.0,   # seconds of the clip's start that are played backwards to make it
    "swell_reverb": 40,    # 0-100 %
    "swell_delay": 30,     # 0-100 %
    "swell_level_db": -4.0,  # against the clip's own level
    "outro_sweep": True,   # fade out: the song sinks under the end card through a low-pass sweep
    "outro_seconds": 2.0,  # shortest the end card lasts (the sweep runs across it)
    "outro_from_hz": 20000.0,
    "outro_to_hz": 20.0,
    "outro_reverb": 35,    # 0-100 %
    "outro_delay": 25,     # 0-100 %
    # the "hook" intro (intro.py), the busy alternative to the start logo card
    "hook_seconds": 1.5,   # rounded to whole beats
    "hook_shots": 3,       # cuts in it; never more than three a second
    "hook_punch": 45,      # 0-100 %: how hard the VHS tear hits on each cut
    "hook_teaser": True,   # flash moments from later in the clip
    "hook_countdown": False,  # small dots, one going out per beat
    "hook_progress": False,   # a hairline filling up
    "hook_logo": True,
}
INTRO_STYLES = ("logo", "hook")
HOOK_BLEND = 0.05  # the hook lands on the clip's first frame, so it is all but a hard cut
LIMITS = {"level_db": (-24.0, 12.0), "reverb": (0, 100), "tone_hz": (0, 20000), "fade_out": (0.0, 3.0), "fade_in": (0.0, 2.0), "blend_seconds": (0.0, 2.0),
          "trim_start": (0.0, 600.0), "trim_end": (0.0, 600.0), "delay": (0, 100), "swell_seconds": (0.0, 8.0), "swell_source": (1.0, 10.0), "swell_reverb": (0, 100), "swell_delay": (0, 100),
          "swell_level_db": (-20.0, 6.0), "outro_seconds": (1.0, 8.0), "outro_from_hz": (1000.0, 22000.0), "outro_to_hz": (20.0, 2000.0),
          "outro_reverb": (0, 100), "outro_delay": (0, 100), "hook_seconds": (1.0, 4.0), "hook_shots": (1, 8), "hook_punch": (0, 100), "tag_bpm": (40.0, 300.0), "fx_seconds": (0.2, 1.5)}
FX_LISTS = ("start_in", "start_out", "end_in", "end_out")


# the song's own sound settings (song.json "sound") may override these; everything else is project-wide
SOUND_KEYS = ("swell_seconds", "swell_source", "swell_reverb", "swell_delay", "swell_level_db", "outro_sweep", "outro_seconds",
              "outro_from_hz", "outro_to_hz", "outro_reverb", "outro_delay")
_LEGACY = {"song_reverb": ("swell_reverb", "outro_reverb"), "song_delay": ("swell_delay", "outro_delay")}


def _upgraded(d: dict | None) -> dict:
    """Settings saved before the swell and the outro had their own reverb and delay: the shared value goes to both."""
    d = dict(d) if isinstance(d, dict) else {}
    for old, news in _LEGACY.items():
        if old in d:
            for k in news:
                d.setdefault(k, d[old])
            del d[old]
    return d


def clean_settings(raw: dict | None, base: dict | None = None) -> dict:
    """Validated settings (never trusts the browser); missing keys come from ``base`` / the defaults."""
    out = {**DEFAULTS, **_upgraded(base)}
    raw = _upgraded(raw)
    if raw.get("tag_note") in NOTES:
        out["tag_note"] = raw["tag_note"]
    for key in FX_LISTS:
        if isinstance(raw.get(key), list):
            chosen = set(raw[key])
            out[key] = [t for t in TRANSITIONS if t in chosen]  # the Snippets order
    for key in ("repitch", "closest", "auto_level", "match_tempo", "outro_sweep", "hook_teaser", "hook_countdown",
                "hook_progress", "hook_logo"):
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

def song_settings(settings: dict, sound: dict | None) -> dict:
    """The project's ``settings`` with one song's own sound values (``Song.sound``) on top."""
    own = {k: v for k, v in (sound or {}).items() if k in SOUND_KEYS}
    return clean_settings(own, settings)


def suggest_sound(bpm: float | None) -> dict:
    """A song's starting sound settings from its tempo: the swell is the default length (3.6 s) rounded to whole beats,
    so it starts on a beat, and the end card lasts six beats, both kept in a musical range. ``{}`` when the tempo is
    unknown."""
    if not bpm or bpm <= 0:
        return {}
    beat = 60.0 / float(bpm)
    swell = max(1, round(DEFAULTS["swell_seconds"] / beat)) * beat
    return {"swell_seconds": round(min(6.0, max(2.0, swell)), 1), "outro_seconds": round(min(4.0, max(2.0, 6 * beat)), 1)}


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
    return f


def delay_seconds(bpm: float | None) -> float:
    """The echo spacing: a dotted eighth note at ``bpm`` (so the repeats dance around the beat), kept in a usable range."""
    return min(0.7, max(0.15, 0.75 * 60.0 / bpm)) if bpm and bpm > 0 else 0.375


def _with_effects(shaped: Path, settings: dict, bpm: float | None) -> Path:
    """``shaped`` plus the settings' reverb and delay (a real reverb tail, echoes synced to ``bpm``), written beside
    it; the same file when both are off. The tails make the tag longer."""
    rev = float(settings.get("reverb", 0)) / 100.0
    dly = float(settings.get("delay", 0)) / 100.0
    if rev <= 0 and dly <= 0:
        return shaped
    import soundfile as sf

    x = decode_stereo(shaped, SR)
    out = np.zeros((len(x) + int(4.0 * SR), 2), np.float32)
    out[:len(x)] += x
    if rev > 0:
        r = audio_fx.reverb_wet(x, SR, seconds=0.8 + 1.7 * rev) * (0.9 * rev)
        out[:min(len(r), len(out))] += r[:len(out)]
    if dly > 0:
        d = audio_fx.delay_wet(x, SR, time=delay_seconds(bpm)) * (0.8 * dly)
        out[:min(len(d), len(out))] += d[:len(out)]
    keep = int(np.nonzero(np.abs(out).max(axis=1) > 1e-4)[0][-1]) + 1 if np.abs(out).max() > 0 else len(x)
    done = shaped.with_name("effects.wav")
    sf.write(str(done), out[:keep], SR, subtype="FLOAT")
    return done


def trim_filter(settings: dict, total: float) -> list[str]:
    """``atrim`` for the part of a ``total``-second recording to keep, or nothing when the whole of it is kept
    (a start past the end or an end before the start is ignored, so a stale setting never empties the tag)."""
    start = float(settings.get("trim_start") or 0.0)
    end = float(settings.get("trim_end") or 0.0)
    if start <= 0.005 or start >= total - 0.05:
        start = 0.0
    if end <= start + 0.05 or end >= total - 0.005:
        end = 0.0
    if not start and not end:
        return []
    parts = [f"start={start:.3f}"] + ([f"end={end:.3f}"] if end else [])
    return [f"atrim={':'.join(parts)}", "asetpts=PTS-STARTPTS"]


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
                        ",".join(trim_filter(settings, duration(tag)) + _shape(settings, shift, speed)), str(shaped)], check=True, capture_output=True)
        shaped = _with_effects(shaped, settings, settings["tag_bpm"] * speed)  # the tempo it plays at
        own = measure_lufs(shaped)
        if settings["auto_level"]:
            gain = music_lufs + settings["level_db"] - own if music_lufs is not None and own is not None else 0.0
        else:
            gain = settings["level_db"]
        gain = min(18.0, max(-30.0, gain))
        dur = duration(shaped)
        chain = [f"volume={gain:.2f}dB", *fade_filters(dur, min(settings["fade_in"], dur / 2), settings["fade_out"])]
        chain.append("alimiter=limit=0.95")
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ffmpeg, "-hide_banner", "-v", "error", "-y", "-i", str(shaped), "-af", ",".join(chain),
                        "-ar", str(SR), "-ac", "2", str(out)], check=True, capture_output=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return {"semitones": shift, "speed": round(speed, 3), "gain_db": round(gain, 1), "seconds": round(duration(out), 2),
            "target": target_note(song_key)}


def tag_info(tag: Path) -> dict:
    return {"name": tag.name, "seconds": round(duration(tag), 2), "lufs": measure_lufs(tag)}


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
    ``audio`` file (the tag) from the start or silence."""
    h, w = card.shape[:2]
    rng = np.random.default_rng(seed)
    n = max(1, round(seconds * fps))
    frames = (card_frame_at(card, i / fps, seconds, fx_in, fx_out, fx_seconds, rng) for i in range(n))
    return encode_piece(out, frames, width=w, height=h, fps=fps, frames_count=n, audio=audio)


def render_hook(out: Path, *, clip: Path, teaser: tuple[Path, float, float] | None, settings: dict, text: str,
                logo: Path | None, width: int, height: int, fps: float, seconds: float, bpm: float | None,
                audio: Path | None = None) -> Path:
    """The hook intro (``intro.hook_frames``) as a finished mp4 piece, made to sit in front of ``clip``."""
    frames = hook.hook_frames(clip=clip, teaser=teaser, settings=settings, text=text, logo=logo, width=width,
                              height=height, fps=fps, seconds=seconds, bpm=bpm)
    return encode_piece(out, frames, width=width, height=height, fps=fps, frames_count=max(1, round(seconds * fps)),
                        audio=audio)


def encode_piece(out: Path, frames, *, width: int, height: int, fps: float, frames_count: int,
                 audio: Path | None = None) -> Path:
    """BGR ``frames`` as an mp4 piece, encoded like an edit export so it can be joined to one without re-encoding
    that."""
    seconds = frames_count / fps
    cmd = [find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{width}x{height}", "-r", f"{fps:g}", "-i", "-"]
    cmd += ["-i", str(audio)] if audio else ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={SR}:cl=stereo"]
    cmd += ["-vf", "scale=out_color_matrix=bt709", "-af", "apad,aresample=48000" if audio else "aresample=48000",
            "-t", f"{seconds:.4f}", *(video_encode_args("youtube") or []), "-c:a", "aac", "-b:a", "320k", "-ar", "48000",
            "-ac", "2", "-movflags", "+faststart", str(out)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for frame in frames:
            proc.stdin.write(frame.tobytes())
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace")
        if proc.wait() != 0:
            raise RuntimeError(f"Could not render the intro / logo card: {err[-300:]}")
    except BrokenPipeError:
        raise RuntimeError(f"Could not render the intro / logo card: {proc.stderr.read().decode(errors='replace')[-300:]}")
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
              intro_video: Path | None, outro_video: Path | None, blend: float = 0.0,
              intro_blend: float | None = None) -> str:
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
        graph.append(f"[{v}:v]scale={width}:{height},setsar=1,format=yuv420p,setpts=PTS-STARTPTS,settb=AVTB,fps={fps:g}[v{i}]")
        graph.append(f"{a}aresample={SR},aformat=channel_layouts=stereo,asetpts=PTS-STARTPTS[a{i}]")
        labels.append((f"[v{i}]", f"[a{i}]"))
    if blend > 0 and len(pieces) > 1:
        lengths = [duration(x) for x in pieces]
        joins, _ = piece_layout(lengths, _join_blends(blend, intro_blend if intro_video else None, len(pieces)))
        vcur, acur, total = labels[0][0], labels[0][1], lengths[0]
        for i in range(1, len(pieces)):
            b = joins[i - 1]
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


# ---------------- the song's sound around the cards ----------------

def _join_blends(blend: float, intro_blend: float | None, pieces: int) -> list[float]:
    """The wanted cross-fade of every join between ``pieces`` pieces; the first may differ (``intro_blend``)."""
    joins = [blend] * max(0, pieces - 1)
    if joins and intro_blend is not None and blend > 0:
        joins[0] = intro_blend
    return joins


def piece_layout(lengths: list[float], blends: list[float]) -> tuple[list[float], list[float]]:
    """How ``wrap_clip`` overlaps its pieces: the cross-fade actually used at each join (0 for a hard cut) and each
    piece's start."""
    joins = [0.0 if b <= 0 else max(0.05, min(b, lengths[i] / 2, lengths[i + 1] / 2)) for i, b in enumerate(blends)]
    starts, at = [], 0.0
    for i, d in enumerate(lengths):
        starts.append(at)
        at += d - (joins[i] if i < len(joins) else 0.0)
    return joins, starts


def sound_effects_wanted(settings: dict, has_intro: bool, has_outro: bool, has_tail: bool) -> bool:
    return bool((has_intro and settings["swell_seconds"] > 0) or (has_outro and settings["outro_sweep"] and has_tail))


def finish_sound(wrapped: Path, out: Path, *, clip: Path, intro: Path | None, outro: Path | None, blend: float,
                 settings: dict, bpm: float | None, tail: np.ndarray | None, intro_blend: float | None = None) -> None:
    """Rebuild the sound of ``wrapped`` (the clip joined to its cards) and write the result, with the picture
    copied, to ``out``. The song comes in on a reverse-reverb swell of its own first seconds (during the start
    card) and leaves through a low-pass sweep with reverb and delay under the end card, instead of the plain
    cross-fade. ``tail`` is the song carried on past the clip's last frame (``None``: it just ends)."""

    sr = audio_fx.SR
    pieces = [x for x in (intro, clip, outro) if x]
    lengths = [duration(x) for x in pieces]
    joins, starts = piece_layout(lengths, _join_blends(blend, intro_blend if intro else None, len(pieces)))
    total = starts[-1] + lengths[-1]
    n_total = int(round(total * sr))
    nb = int(round(joins[0] * sr)) if intro else 0  # overlap after the intro / before the end card
    nb_out = int(round(joins[-1] * sr)) if outro else 0
    y = np.zeros((n_total, 2), np.float32)
    at = {id(p): int(round(s * sr)) for p, s in zip(pieces, starts)}
    ramp_up = np.linspace(0.0, 1.0, nb, dtype=np.float32) if nb else None
    out_up = np.linspace(0.0, 1.0, nb_out, dtype=np.float32) if nb_out else None

    def sound_of(piece: Path, length: float) -> np.ndarray:
        a = decode_stereo(piece, sr)
        want = int(round(length * sr))
        return a[:want] if len(a) >= want else np.concatenate([a, np.zeros((want - len(a), 2), np.float32)])

    time = delay_seconds(bpm)
    out_rev, out_del = settings["outro_reverb"] / 100.0, settings["outro_delay"] / 100.0
    if intro:
        a = sound_of(intro, lengths[0])
        g = np.ones(len(a), np.float32)
        if nb:
            g[-nb:] = 1.0 - ramp_up
        audio_fx.mix_at(y, a, at[id(intro)], g)
    a = sound_of(clip, lengths[pieces.index(clip)])
    g = np.ones(len(a), np.float32)
    swelling = bool(intro) and settings["swell_seconds"] > 0
    if intro and nb:
        # with the swell the song starts at full level right where the swell ends (only a few ms against a click)
        quick = min(nb, int(0.02 * sr))
        g[:nb] = ramp_up if not swelling else np.concatenate([np.linspace(0.0, 1.0, quick, dtype=np.float32), np.ones(nb - quick, np.float32)])
    sweep = bool(outro) and settings["outro_sweep"] and tail is not None
    if sweep:
        body, last = a[:len(a) - nb_out], a[len(a) - nb_out:]
        n_out = int(round(lengths[-1] * sr))
        rest = tail[:max(0, n_out - len(last))]
        rest = np.concatenate([rest, np.zeros((max(0, n_out - len(last) - len(rest)), 2), np.float32)])
        ending = audio_fx.fade_out_sweep(np.concatenate([last, rest]), sr, reverb=out_rev, delay=out_del, delay_time=time,
                                         f_start=settings["outro_from_hz"], f_end=settings["outro_to_hz"])
        audio_fx.mix_at(y, body, at[id(clip)], g[:len(body)])
        audio_fx.mix_at(y, ending, at[id(outro)])
    else:
        if outro and nb_out:
            g[-nb_out:] = 1.0 - out_up
        audio_fx.mix_at(y, a, at[id(clip)], g)
    if outro:
        ao = sound_of(outro, lengths[-1])
        go = np.ones(len(ao), np.float32)
        if nb_out:
            go[:nb_out] = out_up
        audio_fx.mix_at(y, ao, at[id(outro)], go)
    if intro and settings["swell_seconds"] > 0:
        pre = audio_fx.reverse_swell(a, sr, source_seconds=float(settings["swell_source"]),
                                     tail_seconds=float(settings["swell_seconds"]), reverb=settings["swell_reverb"] / 100.0,
                                     delay=settings["swell_delay"] / 100.0, delay_time=time, level_db=float(settings["swell_level_db"]))
        audio_fx.mix_at(y, pre, at[id(clip)] - len(pre))
    mux_sound(wrapped, y, out, total)


def mux_sound(video: Path, sound: np.ndarray, out: Path, seconds: float, sr: int = audio_fx.SR) -> None:
    """``video``'s picture (copied) with ``sound`` as its audio, ``seconds`` long, written to ``out``."""
    import soundfile as sf

    peak = float(np.abs(sound).max())
    if peak > 0.98:
        sound = sound * (0.98 / peak)
    work = out.with_suffix(".final.wav")
    try:
        sf.write(str(work), sound, sr, subtype="FLOAT")
        res = subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-i", str(video), "-i", str(work),
                              "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-ar", str(sr),
                              "-t", f"{seconds:.3f}", "-movflags", "+faststart", str(out)], capture_output=True, text=True)
    finally:
        work.unlink(missing_ok=True)
    if res.returncode != 0:
        raise RuntimeError(f"Finishing the sound failed: {res.stderr[-300:]}")


def finish_snippet_sound(video: Path, out: Path, *, clip_seconds: float, settings: dict, bpm: float | None,
                         tag: np.ndarray | None) -> bool:
    """A finished snippet (clip then end card, its song playing on whole under the card) with the shared ending: the
    song sinks through the low-pass sweep with reverb and delay across the card, and the producer ``tag`` (already
    processed for the song) plays on the card. ``False`` when there was nothing to do (no sound)."""
    sr = audio_fx.SR
    sound = decode_stereo(video, sr)
    if not len(sound):
        return False
    total = duration(video)
    want = int(round(total * sr))
    sound = sound[:want] if len(sound) >= want else np.concatenate([sound, np.zeros((want - len(sound), 2), np.float32)])
    at = min(len(sound), int(round(clip_seconds * sr)))
    if settings["outro_sweep"] and len(sound) - at > 16:
        sound[at:] = audio_fx.fade_out_sweep(sound[at:], sr, reverb=settings["outro_reverb"] / 100.0,
                                             delay=settings["outro_delay"] / 100.0, delay_time=delay_seconds(bpm),
                                             f_start=settings["outro_from_hz"], f_end=settings["outro_to_hz"])
    if tag is not None and len(tag):
        audio_fx.mix_at(sound, tag, at)
    mux_sound(video, sound, out, total, sr)
    return True
