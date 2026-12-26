"""routes_brand: routes of the content_tools web studio (registered by lyrics_sync_ui)."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import FileResponse

sys.path.insert(0, str(Path(__file__).resolve().parent))

import audio_analysis
import audio_fx
import brand
import editor
import intro as hook
import library
import media
from snippets import (
    TRANSITION_LABELS,
    TRANSITIONS,
    build_end_card,
)

router = APIRouter()
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)


def bind(module) -> None:
    global ui
    ui = module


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
            _init_sound(owner, cached)
    return cached


@router.get("/api/library/songs/{song_id}/analysis")
def song_analysis(song_id: str, refresh: bool = False):
    """Tempo, key and length of the song's master. Computed on first request, then kept in song.json."""
    owner = ui.song_or_404(song_id)
    if not owner.master:
        raise HTTPException(status_code=404, detail="This song has no master yet.")
    return _song_analysis(owner, refresh)


@router.put("/api/library/songs/{song_id}/analysis")
def set_song_analysis(song_id: str, payload: dict = Body(...)):
    """Correct the detected tempo and/or key by hand (``null`` goes back to the detected value)."""
    owner = ui.song_or_404(song_id)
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


def _sound_settings(owner: library.Song) -> dict:
    """The project's brand settings with this song's own fade settings on top."""
    return brand.song_settings(_brand_state()["settings"], owner.sound)


def _init_sound(owner: library.Song, analysis: dict | None) -> None:
    """Give a song its starting fade settings from its tempo, once (never over values it already has)."""
    if "sound" in owner.data or not analysis:  # set up already (an empty block means: use the project defaults)
        return
    start = brand.suggest_sound(analysis.get("bpm"))
    if start:
        owner.set_sound(start)


def _sound_state(owner: library.Song) -> dict:
    effective = _sound_settings(owner)
    a = owner.analysis or {}
    return {"values": {k: effective[k] for k in brand.SOUND_KEYS}, "own": owner.sound,
            "suggested": brand.suggest_sound(a.get("bpm")), "bpm": a.get("bpm")}


@router.get("/api/library/songs/{song_id}/sound")
def get_song_sound(song_id: str):
    """The fades around the logo cards for this song: the values in use, and what the song itself has set."""
    owner = ui.song_or_404(song_id)
    _init_sound(owner, owner.analysis)  # an analysed song that has none yet gets its tempo-based start
    return _sound_state(owner)


@router.put("/api/library/songs/{song_id}/sound")
def put_song_sound(song_id: str, payload: dict = Body(...)):
    owner = ui.song_or_404(song_id)
    given = payload.get("values")
    if not isinstance(given, dict):
        raise HTTPException(status_code=400, detail="values must be an object")
    cleaned = brand.clean_settings({k: v for k, v in given.items() if k in brand.SOUND_KEYS}, _sound_settings(owner))
    owner.set_sound({k: cleaned[k] for k in brand.SOUND_KEYS})
    return _sound_state(owner)


@router.post("/api/library/songs/{song_id}/sound/reset")
def reset_song_sound(song_id: str, payload: dict = Body(default={})):
    """``mode`` "song": start again from the song's tempo; "defaults": no values of its own (the project's apply)."""
    owner = ui.song_or_404(song_id)
    mode = payload.get("mode")
    if mode not in ("song", "defaults"):
        raise HTTPException(status_code=400, detail='mode must be "song" or "defaults"')
    owner.set_sound(brand.suggest_sound((owner.analysis or {}).get("bpm")) if mode == "song" else {})
    return _sound_state(owner)


def brand_dir() -> Path:
    d = ui.data_dir() / "brand"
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
    ui._write_json_atomic(_brand_file(), {"tag": tag_name, "settings": settings})


def _brand_for_song(owner: library.Song | None, version: dict | None = None) -> dict:
    """What the tag does for this song: the key it moves to and the loudness it aims for. A song ``version``
    (``Song.version_info``) brings its own transposed key and tempo."""
    st = _brand_state()
    a = _song_analysis(owner) if owner is not None and owner.master else None
    key = (version or a or {}).get("key")
    bpm = (version or a or {}).get("bpm")
    speed = brand.tempo_ratio(bpm, st["settings"]["tag_bpm"]) if st["settings"]["match_tempo"] else 1.0
    return {"state": st, "key": key, "lufs": (a or {}).get("lufs"), "shift": brand.semitones(key, st["settings"]),
            "target": brand.target_note(key), "bpm": bpm, "speed": speed}


@router.get("/api/transitions")
def get_transitions():
    """The Snippets transitions, shared by the Snippets tab and the logo card effects."""
    return {"transitions": [{"id": t, "label": TRANSITION_LABELS[t]} for t in TRANSITIONS]}


@router.get("/api/brand")
def get_brand(song: str | None = None):
    owner = ui.song_or_404(song) if song else None
    plan = _brand_for_song(owner)
    st = plan["state"]
    logo = ui._logo()
    return {
        "logo": logo.name if logo else None,
        "tag": {**brand.tag_info(st["tag"]), "url": "/api/brand/tag-audio"} if st["tag"] else None,
        "settings": st["settings"],
        "notes": list(brand.NOTES),
        "song": {"key": plan["key"], "target": plan["target"], "shift": plan["shift"], "lufs": plan["lufs"],
                 "bpm": plan["bpm"], "speed": round(plan["speed"], 3)} if owner else None,
    }


@router.put("/api/brand/tag")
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
                ui._trash(stale)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    _save_brand(name, _brand_state()["settings"])
    return get_brand()


@router.delete("/api/brand/tag")
def delete_brand_tag():
    st = _brand_state()
    if st["tag"]:
        ui._trash(st["tag"])
    _save_brand(None, st["settings"])
    return get_brand()


@router.put("/api/brand/settings")
def put_brand_settings(payload: dict = Body(...)):
    st = _brand_state()
    _save_brand(st["name"], brand.clean_settings(payload.get("settings"), st["settings"]))
    return get_brand(payload.get("song"))


def _tag_for_song(plan: dict, dest: Path, music_lufs: float | None = None) -> dict:
    st = plan["state"]
    return brand.process_tag(st["tag"], dest, st["settings"], plan["key"],
                             music_lufs if music_lufs is not None else plan["lufs"], plan["bpm"])


@router.get("/api/brand/tag-audio")
def brand_tag_audio(song: str | None = None, processed: bool = False):
    """The tag as uploaded, or (``processed``) as it will sound for ``song``: its key, effects and level."""
    st = _brand_state()
    if not st["tag"]:
        raise HTTPException(status_code=404, detail="No producer tag yet.")
    if not processed:
        return FileResponse(st["tag"])
    owner = ui.song_or_404(song) if song else None
    plan = _brand_for_song(owner)
    stamp = st["tag"].stat()
    digest = hashlib.sha1(json.dumps([st["name"], stamp.st_mtime_ns, st["settings"], plan["key"], plan["lufs"], plan["bpm"]],
                                     sort_keys=True).encode()).hexdigest()[:16]
    out = brand_dir() / "preview" / f"{digest}.wav"
    if not out.is_file():
        for old in out.parent.glob("*.wav") if out.parent.is_dir() else []:
            old.unlink(missing_ok=True)
        try:
            _tag_for_song(plan, out)
        except (subprocess.CalledProcessError, RuntimeError) as e:
            raise HTTPException(status_code=422, detail=f"Could not process the tag: {e}")
    return FileResponse(out, media_type="audio/wav")


@router.get("/api/brand/card-preview")
def brand_card_preview(which: str = "start", song: str | None = None):
    """A small clip of the start or end logo card with its effects (and the tag for ``song`` when it sounds there)."""
    if which not in ("start", "end"):
        raise HTTPException(status_code=400, detail="which must be start or end")
    st = _brand_state()
    logo = ui._logo()
    if logo is None and not st["tag"]:
        raise HTTPException(status_code=404, detail="No logo picture and no tag to show.")
    owner = ui.song_or_404(song) if song else None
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
                _tag_for_song(plan, tag_wav)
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


def _brand_plan(owner: library.Song, raw: dict) -> dict | None:
    """What to add around an edit: logo cards and the producer tag (all on unless the video says no).
    The tag needs a card to sound on, so a wanted tag brings its card along. ``None`` = nothing to add."""
    st = _brand_state()
    want_tag = bool(st["tag"]) and raw.get("brand_tag", True) is not False
    place = st["settings"]["placement"]
    logo = ui._logo()
    style = raw.get("intro_style") if raw.get("intro_style") in brand.INTRO_STYLES else "logo"
    wanted_in = raw.get("brand_logo_in", True) is not False
    # the hook is made of the clip itself, so it needs no logo picture
    intro = (wanted_in and (logo is not None or style == "hook")) or (want_tag and place in ("start", "both"))
    outro = (raw.get("brand_logo_out", True) is not False and logo is not None) or (want_tag and place in ("end", "both"))
    if not intro and not outro:
        return None
    return {"intro": intro, "outro": outro, "tag": want_tag, "style": style if wanted_in else "logo",
            "text": str(raw.get("intro_text") or "").strip()[:60]}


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


def _tail_audio(tail_src: tuple[Path, float] | None, seconds: float) -> np.ndarray | None:
    """The song carried on for ``seconds`` past the clip's end: ``tail_src`` = (file, where it continues)."""
    if tail_src is None or seconds <= 0:
        return None
    sound = media.decode_stereo(tail_src[0], audio_fx.SR, max(0.0, tail_src[1]), seconds)
    return sound if len(sound) else None


def _apply_brand(owner: library.Song, scratch: Path, result: dict, plan: dict, work: Path, job,
                 version: dict | None = None, tail_src: tuple[Path, float] | None = None,
                 teaser: tuple[Path, float, float] | None = None) -> str:
    """Wrap the finished edit in ``scratch`` with the logo cards and the song's version of the tag."""
    job.progress = 95.0
    job.message = "Preparing the tag..."
    info = editor.probe(scratch)
    w, h = info["width"], info["height"]
    settings = _sound_settings(owner)
    hooked = bool(plan["intro"]) and plan.get("style") == "hook"
    bpm = (version or _brand_for_song(owner)).get("bpm")
    tag_wav, note = None, ""
    if plan["tag"]:
        bp = _brand_for_song(owner, version)
        music = media.measure_lufs(scratch) if info["has_audio"] else None  # the clip as it ends up
        tag_wav = work / "tag.wav"
        done = _tag_for_song(bp, tag_wav, music)
        note = (f" Tag {done['semitones']:+d} semitones"
                + (f" for {bp['key']}" if bp["key"] else "")
                + (f", tempo x{done['speed']:.2f}" if abs(done["speed"] - 1) > 0.005 else "")
                + f", {done['gain_db']:+.1f} dB.")
    d_in, d_out = brand.card_seconds(settings, media.duration(tag_wav) if tag_wav else 0.0, settings["placement"],
                                     plan["intro"], plan["outro"], outro_min=settings["outro_seconds"])
    if hooked:  # its own length, whatever the tag lasts
        d_in = hook.hook_seconds(settings, bpm)
        settings = {**settings, "swell_seconds": min(settings["swell_seconds"], d_in)}
    job.progress = 96.0
    job.message = "Rendering the intro and logo cards..."
    intro, outro = _render_cards(settings, ui._logo(), owner.data.get("release_text") or "", w, h, info["fps"],
                                 0.0 if hooked else d_in, d_out, work, tag_wav)
    if hooked:
        intro = brand.render_hook(work / "intro.mp4", clip=scratch, teaser=teaser or (scratch, 0.0, info["duration"]),
                                  settings=settings, text=plan["text"] or owner.name, logo=ui._logo(), width=w, height=h,
                                  fps=info["fps"], seconds=d_in, bpm=bpm,
                                  audio=tag_wav if settings["placement"] in ("start", "both") else None)
    intro_blend = brand.HOOK_BLEND if hooked else None
    job.progress = 98.0
    job.message = "Joining the logo cards to the clip..."
    wrapped = work / "wrapped.mp4"
    brand.wrap_clip(scratch, wrapped, width=w, height=h, fps=info["fps"], seconds=info["duration"],
                    intro_video=intro, outro_video=outro, blend=settings["blend_seconds"], intro_blend=intro_blend)
    tail = None
    if outro:  # the song carries on for as long as the end card is on screen (less the part that overlaps the clip)
        lengths = [media.duration(x) for x in (intro, scratch, outro) if x]
        blends = [settings["blend_seconds"]] * (len(lengths) - 1)
        overlap = brand.piece_layout(lengths, blends)[0][-1]
        tail = _tail_audio(tail_src, media.duration(outro) - overlap)
    sound_note = ""
    if brand.sound_effects_wanted(settings, bool(intro), bool(outro), tail is not None):
        job.message = "Fading the song in and out..."
        finished = work / "finished.mp4"
        brand.finish_sound(wrapped, finished, clip=scratch, intro=intro, outro=outro, blend=settings["blend_seconds"],
                           settings=settings, bpm=bpm, tail=tail, intro_blend=intro_blend)
        os.replace(finished, wrapped)
        parts = []
        if intro and settings["swell_seconds"] > 0:
            parts.append("fades in on a reverse swell")
        if outro and settings["outro_sweep"] and tail is not None:
            parts.append("sinks under the end card")
        sound_note = f" The song {' and '.join(parts)}." if parts else ""
    os.replace(wrapped, scratch)
    overlaps = (brand.HOOK_BLEND if hooked else settings["blend_seconds"]) * bool(d_in) + settings["blend_seconds"] * bool(d_out)
    result["seconds"] = result["seconds"] + d_in + d_out - (overlaps if settings["blend_seconds"] > 0 else 0)
    result["brand"] = {"intro": d_in, "outro": d_out}
    return (" With the hook intro" if hooked else " With the logo") + (" and tag" if tag_wav else "") + "." + note + sound_note


def _finish_snippet(owner: library.Song, video: Path, clip_seconds: float, version: dict | None = None) -> str:
    """The shared ending for a rendered snippet: the song sinks under the end card (low-pass sweep with reverb and
    delay) and the producer tag plays on it, as in an Edit export. Returns a note; the file is replaced in place."""
    st = _brand_state()
    settings = _sound_settings(owner)
    want_tag = bool(st["tag"]) and settings["placement"] in ("end", "both")
    if not (settings["outro_sweep"] or want_tag):
        return ""
    work = Path(tempfile.mkdtemp(prefix="snippet_sound_"))
    try:
        bp = _brand_for_song(owner, version)
        tag = None
        if want_tag:
            tag_wav = work / "tag.wav"
            _tag_for_song(bp, tag_wav, media.measure_lufs(video))
            tag = media.decode_stereo(tag_wav, audio_fx.SR)
        finished = work / "snippet.mp4"
        if not brand.finish_snippet_sound(video, finished, clip_seconds=clip_seconds, settings=settings, bpm=bp["bpm"], tag=tag):
            return ""
        os.replace(finished, video)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return " The song sinks under the end card" * bool(settings["outro_sweep"]) + (" with the producer tag" if want_tag else "") + "."


def _add_intro(owner: library.Song, video: Path, job, style: str, text: str, teaser: tuple[Path, float, float] | None,
               version: dict | None = None) -> str:
    """Put the same intro an Edit export gets (logo card or hook, the swell and the tag) in front of ``video``, in
    place. Used by Snippets, whose end card is already on."""
    st = _brand_state()
    place = st["settings"]["placement"]
    plan = {"intro": True, "outro": False, "tag": bool(st["tag"]) and place in ("start", "both"), "style": style,
            "text": text}
    if style == "logo" and ui._logo() is None and not plan["tag"]:
        return ""
    work = Path(tempfile.mkdtemp(prefix="intro_"))
    scratch = video.with_name(f"{video.stem}.intro.part.mp4")
    try:
        shutil.copyfile(video, scratch)
        note = _apply_brand(owner, scratch, {"seconds": media.duration(video)}, plan, work, job, version, teaser=teaser)
        os.replace(scratch, video)
    finally:
        scratch.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
    return note
