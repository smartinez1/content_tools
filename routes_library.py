"""routes_library: routes of the content_tools web studio (registered by lyrics_sync_ui)."""

import functools
import os
import re
import shutil
import sys
import uuid
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Request
from send2trash import send2trash

sys.path.insert(0, str(Path(__file__).resolve().parent))

import library
import media
from lyrics_sync import (
    FORMATS,
    parse_lyrics,
)

router = APIRouter()
DEFAULT_LANGUAGE = "es"
ui = None  # the lyrics_sync_ui module, set by bind() (it may be running as __main__)


def bind(module) -> None:
    global ui
    ui = module


MEDIA_TYPES = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/mp4", ".webm": "video/webm",
               ".mkv": "video/mp4", ".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac",
               ".m4a": "audio/mp4"}


def _video_row(song: library.Song, v: dict) -> dict:
    src = song.video_source(v)
    out = song.video_export(v)
    return {
        "id": v["id"], "tag": v["tag"], "format": v["format"], "kind": v.get("kind", "lyric"),
        "source": v.get("source"), "source_ok": src is not None,
        "label": f"{song.name} · {FORMATS[v['format']]['label'].split()[0].lower()} · {v['tag']}",
        "look": ui.look_of(v, v["format"]), "has_look": bool(v.get("look")),
        "time_offset": v.get("time_offset", 0.0), "version": song.video_version_id(v),
        "version_baked": song.video_version_baked(v),
        "export": ui._file_row(song, out) if out else None,
    }


@router.get("/api/library/songs/{song_id}/videos")
def list_song_videos(song_id: str):
    song = ui.song_or_404(song_id)
    return {"videos": [_video_row(song, v) for v in song.videos()]}


@router.post("/api/library/songs/{song_id}/videos")
def add_song_video(song_id: str, payload: dict = Body(...)):
    """A new tagged video: ``format``, ``tag``, optional ``source`` (a file of the song's footage),
    ``kind`` (lyric | edit) and ``look_from`` (default | preset:<name> | video:<id>)."""
    song = ui.song_or_404(song_id)
    fmt = ui._format_id(payload.get("format"))
    kind = payload.get("kind") or "lyric"
    if kind not in ("lyric", "edit"):
        raise HTTPException(status_code=400, detail="kind must be lyric or edit")
    source = payload.get("source")
    if source:
        try:
            target = song.path(source)
        except ValueError:
            raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
        if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
            raise HTTPException(status_code=404, detail="Video not found in the song.")
        source = song.rel(target)
    tag = library.slug_tag(payload.get("tag") or ("main" if kind == "lyric" else Path(source or "edit").stem))
    base = ui.default_look(fmt)
    origin = str(payload.get("look_from") or "default")
    if origin.startswith("preset:"):
        preset = ui._all_presets().get(origin[7:])
        if preset is None:
            raise HTTPException(status_code=404, detail=f"No preset called {origin[7:]!r}.")
        base = {**base, "style": preset.get("style") or base["style"], "aesthetics": preset.get("aesthetics"),
                "preset": origin[7:]}
    elif origin.startswith("video:"):
        other = song.video(origin[6:])
        if other is None:
            raise HTTPException(status_code=404, detail="That video is not in this song.")
        base = {**base, **ui.look_of(other, other["format"])}
    if kind == "edit":
        base = {**base, "captions": False, "safe_area": False}
    wanted = payload.get("version") or None
    if wanted and song.version(wanted) is None:
        raise HTTPException(status_code=404, detail="That song version does not exist.")
    try:
        v = song.add_video(fmt, tag, source, kind, look=base, edit={} if kind == "edit" else None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    song.set_video_version(v, wanted)
    song.save()
    return {"video": _video_row(song, v), **_song_detail(song)}


@router.patch("/api/library/songs/{song_id}/videos/{vid}")
def patch_song_video(song_id: str, vid: str, payload: dict = Body(...)):
    song = ui.song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    if "source" in payload:
        rel = payload.get("source")
        if rel:
            try:
                target = song.path(rel)
            except ValueError:
                raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
            if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
                raise HTTPException(status_code=404, detail="Video not found in the song.")
            v["source"] = song.rel(target)
        else:
            v["source"] = None
    if "version" in payload:
        wanted = payload.get("version") or None
        if wanted and song.version(wanted) is None:
            raise HTTPException(status_code=404, detail="That song version does not exist.")
        song.set_video_version(v, wanted)
    if "version_baked" in payload:
        baked = bool(payload.get("version_baked"))
        if baked and v.get("kind") == "edit":
            raise HTTPException(status_code=400, detail="Only lyric videos can be flagged as already sped up.")
        if baked and not song.video_version_id(v):
            raise HTTPException(status_code=400, detail="Pick the song version first.")
        if baked:
            v["version_baked"] = True
        else:
            v.pop("version_baked", None)
    if payload.get("tag") and library.slug_tag(payload["tag"]) != v["tag"]:
        new_tag = library.slug_tag(payload["tag"])
        if song.video_export(v):
            raise HTTPException(status_code=409, detail="This video has an export; its tag can't change.")
        if song.video(library.video_id(v["format"], new_tag)):
            raise HTTPException(status_code=409, detail=f"There is already a video tagged {new_tag!r}.")
        if song.data.get("timings_ref") == v["id"]:
            song.data["timings_ref"] = library.video_id(v["format"], new_tag)
        v["tag"], v["id"] = new_tag, library.video_id(v["format"], new_tag)
    song.save()
    return {"video": _video_row(song, v), **_song_detail(song)}


@router.get("/api/library/songs/{song_id}/videos/{vid}/look")
def get_video_look(song_id: str, vid: str):
    song = ui.song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    return {"look": ui.look_of(v, v["format"]), "saved": bool(v.get("look")), "format": v["format"]}


@router.put("/api/library/songs/{song_id}/videos/{vid}/look")
def put_video_look(song_id: str, vid: str, payload: dict = Body(...)):
    """Save (part of) a video's look. Missing keys keep what the video has."""
    song = ui.song_or_404(song_id)
    v = song.video(vid)
    if v is None:
        raise HTTPException(status_code=404, detail="Video not found.")
    v["look"] = {**(v.get("look") or {}), **ui._clean_look(payload, v["format"])}
    song.save()
    return {"look": ui.look_of(v, v["format"]), "saved": True}


@router.delete("/api/library/songs/{song_id}/videos/{vid}")
def remove_song_video(song_id: str, vid: str):
    """Forget a video. Its files (source, exports) stay where they are."""
    song = ui.song_or_404(song_id)
    if not song.remove_video(vid):
        raise HTTPException(status_code=404, detail="Video not found.")
    if song.data.get("timings_ref") == vid:
        song.data.pop("timings_ref", None)
    song.save()
    return _song_detail(song)


def _vocals_note(song: library.Song) -> str | None:
    """A warning when the vocals can't line up with the master (it should start together and last as long)."""
    vocals, master = song.vocals, song.master
    if not vocals or not master:
        return None
    a, b = _length_of(vocals), _length_of(master)
    if a and b and abs(a - b) > 1.0:
        return (f"The vocals last {a:.1f} s but the master {b:.1f} s. Export both from the same start (0:00) "
                "and length, or the lyrics will land in the wrong place.")
    return None


@functools.lru_cache(maxsize=64)
def _length_cached(path: str, size: int, mtime: int) -> float:
    return media.duration(Path(path))


def _length_of(path: Path) -> float:
    st = path.stat()
    return _length_cached(str(path), st.st_size, st.st_mtime_ns)


def _song_detail(song: library.Song) -> dict:
    footage = [ui._file_row(song, p) for p in sorted(song.footage_dir.glob("*"))
               if p.is_file() and p.suffix.lower() in library.VIDEO_EXTS and ".part." not in p.name
               and not p.name.startswith(".")] if song.footage_dir.is_dir() else []
    oto = [ui._file_row(song, p) for p in sorted(song.oto_dir.glob("*.mp4"))] if song.oto_dir.is_dir() else []
    compose = {f: song.rel(ui._source_of_format(song, f)) if ui._source_of_format(song, f) else None for f in FORMATS}
    by_source = {v.get("source"): v for v in song.videos() if v.get("source")}
    clip_files = {c.get("file"): c for c in song.clips()}
    for row in footage:
        owner_video = by_source.get(row["path"])
        row["role"] = ("video:" + owner_video["id"]) if owner_video \
            else ("clip" if row["path"] in clip_files else "untracked")
        row["clip"] = clip_files.get(row["path"])
    exports = {}
    for fmt in FORMATS:
        rows = []
        for folder, kind in ((song.exports_dir(fmt), "lyrics"), (song.snippets_dir(fmt), "snippet"),
                             (song.edits_dir if fmt == "mobile" else None, "edit")):
            if folder and folder.is_dir():
                rows += [{**ui._file_row(song, p), "kind": kind} for p in sorted(folder.glob("*.mp4"))
                         if ".part." not in p.name]
        exports[fmt] = rows
    lyrics_text = song.lyrics.read_text(encoding="utf-8") if song.lyrics else ""
    return {
        **song.summary(),
        "aliases": song.data.get("aliases") or [],
        "master_file": ui._file_row(song, song.master) if song.master else None,
        "lyrics_text": lyrics_text,
        "vocals": bool(song.vocals),
        "vocals_file": ui._file_row(song, song.vocals) if song.vocals else None,
        "vocals_note": _vocals_note(song),
        "language": song.data.get("language") or DEFAULT_LANGUAGE,
        "footage": footage,
        "oto": oto,
        "compose": compose,
        "videos": [_video_row(song, v) for v in song.videos()],
        "exports": exports,
        "offsets": {f: ui._offset_of(song, f) for f in FORMATS},
    }


def _inbox_rows(probe: bool = True) -> list[dict]:
    """The inbox. With ``probe`` False a video ffmpeg has not looked at yet comes back with ``pending: True`` and no
    size / length, so the list is instant; ``GET /api/library/inbox`` fills those in."""
    root = ui.lib().inbox_dir
    rows = []
    for p in ui.lib().inbox_files():
        row = {"name": p.name, "path": str(p.relative_to(root)), "size_mb": round(p.stat().st_size / 1e6, 1),
               "folder": str(p.parent.relative_to(root)) if p.parent != root else ""}
        if p.suffix.lower() in library.VIDEO_EXTS:
            info = ui._cached_media_info(p) or (ui._media_info(p) if probe else None)
            if info is None:
                row["pending"] = True
                rows.append(row)
                continue
            row.update(width=info["width"], height=info["height"], duration=round(info["duration"], 2),
                       guess=library.classify_video(info["width"], info["height"], p.name))
        rows.append(row)
    return rows


@router.get("/api/library/inbox")
def get_inbox():
    """The inbox with every video's size and length (this is the slow part of listing a big inbox)."""
    return {"inbox": _inbox_rows()}


@router.get("/api/library")
def get_library():
    return {"songs": [s.summary() for s in ui.lib().songs()], "inbox": _inbox_rows(probe=False),
            "formats": [{"id": k, "label": v["label"]} for k, v in FORMATS.items()]}


@router.get("/api/library/songs/{song_id}")
def get_library_song(song_id: str):
    return _song_detail(ui.song_or_404(song_id))


@router.post("/api/library/songs")
def create_library_song(payload: dict = Body(...)):
    try:
        song = ui.lib().create(str(payload.get("name") or ""))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileExistsError as e:
        raise HTTPException(status_code=409, detail=str(e))
    release = (payload.get("release_text") or "").strip()
    if release:
        song.data["release_text"] = release[:40]
    text = payload.get("lyrics")
    if isinstance(text, str) and text.strip():
        (song.folder / f"{song.name}.txt").write_text(text, encoding="utf-8")
        song.data["lyrics"] = f"{song.name}.txt"
    song.save()
    return _song_detail(song)


@router.patch("/api/library/songs/{song_id}")
def patch_library_song(song_id: str, payload: dict = Body(...)):
    song = ui.song_or_404(song_id)
    if "release_text" in payload:
        song.data["release_text"] = (str(payload["release_text"] or "").strip()[:40]) or None
    if "language" in payload:  # the language Whisper listens for when it aligns or writes this song's lyrics
        lang = str(payload["language"] or "").strip().lower()
        if lang and lang != "auto" and not re.fullmatch(r"[a-z]{2,3}", lang):
            raise HTTPException(status_code=400, detail="Use a two-letter language code (es, en, ja...) or auto.")
        song.data["language"] = lang or None
    if isinstance(payload.get("aliases"), list):
        song.data["aliases"] = [str(a).strip() for a in payload["aliases"] if str(a).strip()][:10]
    song.save()
    return _song_detail(song)


@router.delete("/api/library/songs/{song_id}")
def delete_library_song(song_id: str):
    """Moves the whole song folder to .content_tools/trash/ (nothing is erased)."""
    song = ui.song_or_404(song_id)
    return {"trashed": str(ui._trash(song.folder))}


@router.put("/api/library/songs/{song_id}/lyrics")
def put_song_lyrics(song_id: str, payload: dict = Body(...)):
    song = ui.song_or_404(song_id)
    text = payload.get("text")
    if not isinstance(text, str):
        raise HTTPException(status_code=400, detail="text required")
    target = song.lyrics or song.folder / f"{song.name}.txt"
    scratch = target.with_name(target.name + ".part")
    scratch.write_text(text, encoding="utf-8")
    try:
        lines = parse_lyrics(scratch)
    except Exception as e:
        scratch.unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail=f"Could not read the lyrics: {e}")
    os.replace(scratch, target)
    song.data["lyrics"] = song.rel(target)
    song.save()
    return {"lines": len(lines), "warning": None if lines else "No lyric lines found: lines go under a [Section] header."}


def _unique_target(song: library.Song, role: str, filename: str, label: str | None = None) -> Path:
    name = Path(filename or "").name.strip()
    if not name or name.startswith("."):
        raise HTTPException(status_code=400, detail="A file name is required.")
    ext = Path(name).suffix.lower()
    if role == "version":
        if ext not in library.AUDIO_EXTS:
            raise HTTPException(status_code=400, detail="A song version must be an audio file (wav, mp3, flac, m4a).")
        return song.folder / "versions" / f"{song.name} - {library.slug_tag(label or Path(name).stem)}{ext}"
    if role == "master":
        if ext not in library.AUDIO_EXTS:
            raise HTTPException(status_code=400, detail="The master must be an audio file (wav, mp3, flac, m4a).")
        return song.folder / f"{song.name}{ext}"
    if role == "vocals":
        if ext not in library.AUDIO_EXTS:
            raise HTTPException(status_code=400, detail="The vocals must be an audio file (wav, mp3, flac, m4a).")
        return song.folder / f"{song.name} - vocals{ext}"
    if ext not in library.VIDEO_EXTS:
        raise HTTPException(status_code=400, detail="That is not a video file.")
    if role == "oto":
        return song.oto_dir / name
    if role == "footage":
        return song.footage_dir / name
    raise HTTPException(status_code=400, detail="role must be master, vocals, version, footage or oto")


def _version_fields(label, bpm, semitones) -> tuple[str, float, int]:
    """Validated label / tempo / transposition of a song version (-12..+12 semitones)."""
    try:
        bpm = float(bpm)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="A version needs its BPM (a number).")
    if not 30 <= bpm <= 300:
        raise HTTPException(status_code=400, detail="bpm must be between 30 and 300")
    try:
        semis = int(semitones if semitones not in (None, "") else 0)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="semitones must be a whole number")
    if not -12 <= semis <= 12:
        raise HTTPException(status_code=400, detail="semitones must be between -12 and +12")
    label = str(label or "").strip()
    if not label:
        raise HTTPException(status_code=400, detail="A version needs a label (e.g. 'sped up').")
    return label[:60], bpm, semis


def _register_version(song: library.Song, target: Path, label: str, bpm: float, semis: int) -> dict:
    """Add (or refresh, when the same file is uploaded again) the version entry for ``target``."""
    rel = song.rel(target)
    extra = {"duration": round(media.duration(target), 2), "lufs": media.measure_lufs(target)}
    existing = next((x for x in song.versions() if x.get("file") == rel), None)
    if existing:
        existing.update(label=label, bpm=bpm, semitones=semis, **extra)
        return existing
    return song.add_version(rel, label, bpm, semis, **extra)


def _place(song: library.Song, role: str, target: Path, version: tuple | None = None) -> None:
    """Common bookkeeping once a file sits at ``target``."""
    if role == "master":
        song.data["master"] = song.rel(target)
    elif role == "vocals":
        song.data["vocals"] = song.rel(target)
    elif role == "version" and version:
        _register_version(song, target, *version)
    song.save()


@router.put("/api/library/songs/{song_id}/upload")
async def upload_to_song(song_id: str, request: Request, role: str, filename: str, overwrite: bool = False,
                         label: str | None = None, bpm: str | None = None, semitones: str | None = None):
    """Stream a file straight to disk (no multipart needed; works for multi-GB videos). ``role=version`` also
    takes ``label``, ``bpm`` and ``semitones`` (-12..+12): the master sped up / slowed down / transposed."""
    song = ui.song_or_404(song_id)
    version = _version_fields(label, bpm, semitones) if role == "version" else None
    target = _unique_target(song, role, filename, version[0] if version else None)
    if target.exists() and not overwrite:
        raise HTTPException(status_code=409, detail=f"{target.name} already exists here.")
    target.parent.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(f"{target.stem}.part{target.suffix}")
    size = 0
    try:
        with scratch.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The upload was empty.")
        if target.exists():
            ui._trash(target)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    _place(song, role, target, version)
    return _song_detail(song)


@router.put("/api/library/inbox/upload")
async def upload_to_inbox(request: Request, filename: str, overwrite: bool = False):
    """Stream a file into ``inbox/`` (drag and drop in the Songs tab). The song it belongs to is chosen afterwards."""
    name = Path(filename).name
    if not name or name.startswith(".") or ".part." in name:
        raise HTTPException(status_code=400, detail="That file name is not allowed.")
    inbox = ui.lib().inbox_dir
    target = inbox / name
    if target.exists() and not overwrite:
        raise HTTPException(status_code=409, detail=f"{name} is already in the inbox.")
    inbox.mkdir(parents=True, exist_ok=True)
    scratch = target.with_name(f"{target.stem}.part{target.suffix}")
    size = 0
    try:
        with scratch.open("wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
                size += len(chunk)
        if size == 0:
            raise HTTPException(status_code=400, detail="The upload was empty.")
        if target.exists():
            ui._trash(target)
        os.replace(scratch, target)
    finally:
        scratch.unlink(missing_ok=True)
    return {"name": name, "size_mb": round(size / 1e6, 1)}


@router.post("/api/library/songs/{song_id}/import")
def import_from_inbox(song_id: str, payload: dict = Body(...)):
    """Move a file from the inbox into the song (role: footage, oto or master)."""
    song = ui.song_or_404(song_id)
    role = payload.get("role") or "footage"
    src = ui._inbox_file(payload.get("path"))
    version = _version_fields(payload.get("label"), payload.get("bpm"), payload.get("semitones")) \
        if role == "version" else None
    target = _unique_target(song, role, src.name, version[0] if version else None)
    if target.exists():
        if not payload.get("overwrite"):
            raise HTTPException(status_code=409, detail=f"{target.name} already exists in the song.")
        ui._trash(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(target))
    _place(song, role, target, version)
    return _song_detail(song)


@router.put("/api/library/songs/{song_id}/compose")
def set_song_compose(song_id: str, payload: dict = Body(...)):
    """Say which footage file is the phone / YouTube version of the song (null clears it)."""
    song = ui.song_or_404(song_id)
    fmt = ui._format_id(payload.get("format"))
    rel = payload.get("path")
    if rel:
        try:
            target = song.path(rel)
        except ValueError:
            raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
        if not target or not target.is_file() or target.suffix.lower() not in library.VIDEO_EXTS:
            raise HTTPException(status_code=404, detail="Video not found in the song.")
        song.set_video_source(song.ensure_default_video(fmt), song.rel(target))
    elif song.default_video(fmt):
        song.set_video_source(song.default_video(fmt), None)
    song.save()
    return _song_detail(song)


@router.post("/api/library/songs/{song_id}/clips")
def add_song_clip(song_id: str, payload: dict = Body(...)):
    song = ui.song_or_404(song_id)
    try:
        target = song.path(payload.get("file"))
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    if not target or not target.is_file():
        raise HTTPException(status_code=404, detail="File not found in the song.")
    clip = song.add_clip(song.rel(target), str(payload.get("kind") or "recording")[:20],
                         (str(payload["label"]).strip()[:80] if payload.get("label") else None))
    if payload.get("label"):
        clip["label"] = str(payload["label"]).strip()[:80]
    song.save()
    return _song_detail(song)


@router.delete("/api/library/songs/{song_id}/clips/{clip_id}")
def remove_song_clip(song_id: str, clip_id: str):
    """Unlink: the file goes back to the inbox, the clip entry disappears."""
    song = ui.song_or_404(song_id)
    clip = song.clip(clip_id)
    if clip is None:
        raise HTTPException(status_code=404, detail="Clip not found.")
    file = song.path(clip.get("file"))
    if file and file.is_file():
        dst = ui.lib().inbox_dir / file.name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(f"{dst.stem} ({uuid.uuid4().hex[:4]}){dst.suffix}")
        shutil.move(str(file), str(dst))
    song.data["clips"] = [c for c in song.clips() if c is not clip]
    for v in song.videos():
        if v.get("source") == clip.get("file"):
            v["source"] = None
    song.save()
    return _song_detail(song)


@router.delete("/api/library/songs/{song_id}/files")
def trash_song_file(song_id: str, path: str):
    song = ui.song_or_404(song_id)
    try:
        target = song.path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    if (not target or not target.is_file() or target.name == library.SONG_FILE
            or song.folder.resolve() not in target.parents):
        raise HTTPException(status_code=404, detail="File not found in the song.")
    rel = song.rel(target)
    ui._trash(target)
    for key in ("master", "vocals", "lyrics", "timings"):
        if song.data.get(key) == rel:
            song.data[key] = None
    for v in song.videos():
        if v.get("source") == rel:
            v["source"] = None
    song.data["clips"] = [c for c in song.clips() if c.get("file") != rel]
    for ver in [x for x in song.versions() if x.get("file") == rel]:
        song.remove_version(ver["id"])
    song.save()
    return _song_detail(song)


@router.patch("/api/library/songs/{song_id}/versions/{vid}")
def patch_song_version(song_id: str, vid: str, payload: dict = Body(...)):
    song = ui.song_or_404(song_id)
    ver = song.version(vid)
    if ver is None:
        raise HTTPException(status_code=404, detail="Version not found.")
    label, bpm, semis = _version_fields(payload.get("label", ver.get("label")), payload.get("bpm", ver.get("bpm")),
                                        payload.get("semitones", ver.get("semitones")))
    ver.update(label=label, bpm=bpm, semitones=semis)
    song.save()
    return _song_detail(song)


@router.delete("/api/library/songs/{song_id}/versions/{vid}")
def delete_song_version(song_id: str, vid: str):
    """Drop a version (its file goes to the trash); videos that used it go back to the original."""
    song = ui.song_or_404(song_id)
    ver = song.version(vid)
    if ver is None:
        raise HTTPException(status_code=404, detail="Version not found.")
    f = song.version_file(ver)
    if f is not None:
        ui._trash(f)
    song.remove_version(vid)
    song.save()
    return _song_detail(song)


@router.get("/api/library/media")
def stream_library_media(song: str, path: str, request: Request):
    owner = ui.song_or_404(song)
    try:
        target = owner.path(path)
    except ValueError:
        raise HTTPException(status_code=400, detail="Path must be inside the song folder.")
    media = MEDIA_TYPES.get(target.suffix.lower()) if target else None
    if not target or not target.is_file() or not media or ".part." in target.name:
        raise HTTPException(status_code=404, detail="File not found.")
    return ui.range_streaming_response(request, target, media)


@router.get("/api/library/inbox-media")
def stream_inbox_media(path: str, request: Request):
    target = ui._inbox_file(path)
    media = MEDIA_TYPES.get(target.suffix.lower())
    if not media:
        raise HTTPException(status_code=404, detail="Not a media file.")
    return ui.range_streaming_response(request, target, media)


# ---- clear cache -----------------------------------------------------------------------------------------------------
# Things nobody uses any more: caches the app rebuilds, what was removed in the app (the trash), the inbox duplicates
# left by the library migration and unfinished ".part" files. Songs, footage, exports and the inbox are never touched.
# Everything goes to the system Trash, never deleted outright, so a mistake here can still be undone.

def _cleanup_items() -> list[dict]:
    data, lib = ui.data_dir(), ui.lib()
    folders = [
        ("previews", "Preview clips", data / "previews"),
        ("proxies", "Editing proxies", data / "proxies"),
        ("beats", "Beat caches", data / "beats"),
        ("trash", "Trash (files removed in the app, kept until now)", data / "trash"),
        ("duplicates", "Inbox duplicates", lib.inbox_dir / "_duplicates"),
    ]
    items = []
    for key, label, folder in folders:
        files = [p for p in folder.rglob("*") if p.is_file()] if folder.is_dir() else []
        items.append({"key": key, "label": label, "files": len(files), "bytes": sum(p.stat().st_size for p in files),
                      "folder": folder, "paths": [folder]})
    parts = [p for base in (lib.songs_dir, lib.inbox_dir) if base.is_dir()
             for p in base.rglob("*") if p.is_file() and ".part" in p.name]
    items.append({"key": "partial", "label": "Unfinished downloads and renders (.part)", "files": len(parts),
                  "bytes": sum(p.stat().st_size for p in parts), "folder": None, "paths": parts})
    return items


def _jobs_running() -> bool:
    with ui.jobs_lock:
        return any(j.status in ("queued", "running") for j in ui.jobs.values())


@router.get("/api/cleanup")
def cleanup_preview():
    items = _cleanup_items()
    return {"busy": _jobs_running(), "total_bytes": sum(i["bytes"] for i in items),
            "items": [{k: i[k] for k in ("key", "label", "files", "bytes")} for i in items]}


@router.post("/api/cleanup")
def cleanup_run(payload: dict = Body(default={})):
    """Move the chosen groups (default: all) to the system Trash. Refused while any job is running."""
    if _jobs_running():
        raise HTTPException(status_code=409, detail="A job is running; wait for it to finish before clearing.")
    items = _cleanup_items()
    keys = payload.get("keys")
    if keys is not None and not set(keys) <= {i["key"] for i in items}:
        raise HTTPException(status_code=400, detail="Unknown group.")
    moved = removed = 0
    for item in items:
        if keys is not None and item["key"] not in keys:
            continue
        if item["folder"] is not None:
            paths = list(item["folder"].iterdir()) if item["folder"].is_dir() else []
        else:
            paths = item["paths"]
        for p in paths:
            try:
                send2trash(p)
            except OSError as e:
                raise HTTPException(status_code=500, detail=f"Could not move {p.name} to the Trash: {e}")
        moved += item["bytes"]
        removed += item["files"]
    return {"moved_bytes": moved, "files": removed}
