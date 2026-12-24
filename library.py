"""The song library: one folder per song under ``<project>/songs/``.

Layout (``song.json`` says which file plays which part, so no guessing from names)::

    songs/<name>/song.json
                 <name>.wav|.mp3          master
                 <name>.txt               lyrics
                 <name> - timings.json    lyric timings (+ .bak)
                 footage/                 phone / YouTube versions, Oto pieces (oto/), recordings
                 exports/<format>/        lyric videos (+ snippets/), exports/mobile/edits/
    inbox/                                files not yet assigned to a song
    .content_tools/                       presets, preview cache, preview copies, migration logs
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path

SONGS_DIRNAME = "songs"
INBOX_DIRNAME = "inbox"
DATA_DIRNAME = ".content_tools"
SONG_FILE = "song.json"
SCHEMA_VERSION = 2
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}
AUDIO_EXTS = {".wav", ".mp3", ".flac", ".m4a"}
FORMAT_IDS = ("mobile", "youtube")


def safe_name(name: str) -> str:
    """A song/folder name that is safe on every OS (no path separators or control characters)."""
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(name)).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if not cleaned:
        raise ValueError("The name is empty.")
    return cleaned[:120]


def write_json_atomic(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name(f"{path.name}.part.{uuid.uuid4().hex[:6]}")
    scratch.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(scratch, path)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def default_song_data(name: str) -> dict:
    return {
        "version": SCHEMA_VERSION,
        "name": name,
        "aliases": [],
        "release_text": None,
        "master": None,
        "lyrics": None,
        "timings": None,
        "videos": [],
        "versions": [],
        "formats": {},
        "clips": [],
        "snippet": {},
    }


def slug_tag(text: str) -> str:
    """A video tag: lowercase letters, digits and dashes (``"FL Studio take 2"`` -> ``fl-studio-take-2``)."""
    tag = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")[:40].strip("-")
    return tag or "video"


def video_id(fmt: str, tag: str) -> str:
    return f"{fmt}-{tag}"


def _look_from_edit(edit: dict) -> dict:
    """The look an old (schema 1) edit clip carried inside its settings."""
    old = edit.get("look") if isinstance(edit.get("look"), dict) else {}
    aesthetics = dict(old.get("aesthetics") or {})
    aesthetics["enabled"] = bool(edit.get("fx"))
    return {
        "style": old.get("style"),
        "aesthetics": aesthetics,
        "captions": bool(edit.get("captions")),
        "safe_area": bool(edit.get("safe_area")),
        "preset": old.get("preset") or None,
    }


def upgrade_song_data(data: dict) -> tuple[dict, bool]:
    """Schema 1 (one ``compose`` file per format, edits stored on clips) -> schema 2 (``videos``).

    Pure data: no file is moved. Returns ``(data, changed)``."""
    if isinstance(data.get("videos"), list):
        return data, False
    data = json.loads(json.dumps(data))  # never mutate the caller's copy
    videos: list[dict] = []
    formats = data.get("formats") or {}
    for fmt in FORMAT_IDS:
        rel = (data.get("compose") or {}).get(fmt)
        if not rel:
            continue
        try:
            offset = float((formats.get(fmt) or {}).get("time_offset", 0.0))
        except (TypeError, ValueError):
            offset = 0.0
        videos.append({"id": video_id(fmt, "main"), "tag": "main", "format": fmt, "kind": "lyric",
                       "source": rel, "time_offset": round(offset, 3), "look": None, "edit": None})
    used = {v["id"] for v in videos}
    for clip in data.get("clips") or []:
        edit = clip.get("edit")
        if not isinstance(edit, dict):
            continue
        tag = base = slug_tag(clip.get("label") or Path(clip.get("file") or "edit").stem)
        n = 2
        while video_id("mobile", tag) in used:
            tag, n = f"{base}-{n}", n + 1
        used.add(video_id("mobile", tag))
        settings = {k: v for k, v in edit.items() if k not in ("look", "fx", "captions", "safe_area")}
        if clip.get("song_position"):
            settings["song_position"] = clip["song_position"]
        videos.append({"id": video_id("mobile", tag), "tag": tag, "format": "mobile", "kind": "edit",
                       "source": clip.get("file"), "time_offset": 0.0, "look": _look_from_edit(edit),
                       "edit": settings})
        clip.pop("edit", None)
        clip.pop("song_position", None)
    data["videos"] = videos
    data.pop("compose", None)
    for fmt in list(formats):
        if isinstance(formats[fmt], dict):
            formats[fmt].pop("time_offset", None)
    data["version"] = SCHEMA_VERSION
    return data, True


class Song:
    """One song folder. Paths in ``song.json`` are relative to the folder and may never leave it."""

    def __init__(self, folder: Path, data: dict | None = None):
        self.folder = Path(folder)
        loaded = data if data is not None else read_json(self.folder / SONG_FILE, {})
        loaded, self.upgraded = upgrade_song_data(loaded) if loaded else (loaded, False)
        self.data = {**default_song_data(self.folder.name), **loaded}

    # ---- identity ----
    @property
    def id(self) -> str:
        return self.folder.name

    @property
    def name(self) -> str:
        return self.data.get("name") or self.folder.name

    # ---- paths ----
    def path(self, rel: str | None) -> Path | None:
        """``rel`` resolved inside the song folder (``None`` for empty); refuses anything outside."""
        if not rel:
            return None
        root = self.folder.resolve()
        target = (root / rel).resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"Path leaves the song folder: {rel}")
        return target

    def rel(self, path: Path) -> str:
        return str(Path(path).resolve().relative_to(self.folder.resolve()))

    def _existing(self, key: str) -> Path | None:
        try:
            p = self.path(self.data.get(key))
        except ValueError:
            return None
        return p if p and p.is_file() else None

    @property
    def master(self) -> Path | None:
        return self._existing("master")

    @property
    def vocals(self) -> Path | None:
        """Optional: the song's vocals without the music, cut like the master (same start, same length)."""
        return self._existing("vocals")

    def _master_stamp(self) -> str | None:
        m = self.master
        if not m:
            return None
        st = m.stat()
        return f"{m.name}|{st.st_size}|{st.st_mtime_ns}"

    @property
    def analysis(self) -> dict | None:
        """Tempo / key / length of the master, when computed and the master has not changed since. ``bpm`` and
        ``key`` are what to use: the hand-corrected value when there is one, else the detected one."""
        a = self.data.get("analysis")
        if isinstance(a, dict) and a.get("stamp") and a.get("stamp") == self._master_stamp():
            out = {k: v for k, v in a.items() if k != "stamp"}
            ov = self.data.get("analysis_override") or {}
            out["bpm_detected"], out["key_detected"] = out.get("bpm"), out.get("key")
            for k in ("bpm", "key"):
                if ov.get(k):
                    out[k] = ov[k]
            out["override"] = {"bpm": bool(ov.get("bpm")), "key": bool(ov.get("key"))}
            return out
        return None

    def set_override(self, **values) -> None:
        """Hand-correct the tempo / key (``None`` clears one); kept when the master is analysed again."""
        ov = dict(self.data.get("analysis_override") or {})
        for k in ("bpm", "key"):
            if k in values:
                if values[k] is None:
                    ov.pop(k, None)
                else:
                    ov[k] = values[k]
        if ov:
            self.data["analysis_override"] = ov
        else:
            self.data.pop("analysis_override", None)
        self.save()

    @property
    def sound(self) -> dict:
        """This song's own settings for the fades around the logo cards (see ``brand.SOUND_KEYS``); empty = project defaults."""
        s = self.data.get("sound")  # absent until set: a song that was never set up still gets its tempo-based start
        return dict(s) if isinstance(s, dict) else {}

    def set_sound(self, values: dict) -> None:
        self.data["sound"] = dict(values)
        self.save()

    def set_analysis(self, result: dict) -> None:
        self.data["analysis"] = {**result, "stamp": self._master_stamp()}
        self.save()

    @property
    def lyrics(self) -> Path | None:
        return self._existing("lyrics")

    @property
    def timings(self) -> Path | None:
        return self._existing("timings")

    @property
    def timings_path(self) -> Path:
        """Where the lyric timings are (or will be) written."""
        try:
            p = self.path(self.data.get("timings"))
        except ValueError:
            p = None
        return p or self.folder / f"{self.name} - timings.json"

    # ---- videos (schema 2): each is a source + a format + its own look and exports ----
    def videos(self) -> list[dict]:
        return self.data.setdefault("videos", [])

    def video(self, vid: str | None) -> dict | None:
        return next((v for v in self.videos() if v.get("id") == vid), None) if vid else None

    def default_video(self, fmt: str, kind: str = "lyric") -> dict | None:
        """The first video of that format and kind (what a request without ``video`` means)."""
        return next((v for v in self.videos() if v.get("format") == fmt and v.get("kind") == kind), None)

    def add_video(self, fmt: str, tag: str, source: str | None = None, kind: str = "lyric",
                  look: dict | None = None, edit: dict | None = None) -> dict:
        if fmt not in FORMAT_IDS:
            raise ValueError(f"Unknown format {fmt!r}")
        if kind not in ("lyric", "edit"):
            raise ValueError(f"Unknown kind {kind!r}")
        if source:
            self.path(source)  # refuses anything outside the song folder
        tag = base = slug_tag(tag)
        n = 2
        while self.video(video_id(fmt, tag)):
            tag, n = f"{base}-{n}", n + 1
        v = {"id": video_id(fmt, tag), "tag": tag, "format": fmt, "kind": kind, "source": source or None,
             "time_offset": 0.0, "look": look, "edit": edit if kind == "edit" else None}
        self.videos().append(v)
        return v

    def remove_video(self, vid: str) -> bool:
        before = len(self.videos())
        self.data["videos"] = [v for v in self.videos() if v.get("id") != vid]
        return len(self.videos()) != before

    def is_reference(self, v: dict) -> bool:
        """Is this the video the lyric timings were measured on (so it needs no offset detection)?"""
        ref = self.data.get("timings_ref")
        if ref:
            return ref == v.get("id")
        main = self.default_video("mobile") or self.default_video("youtube")
        return bool(main) and main.get("id") == v.get("id")

    def video_source(self, v: dict | None) -> Path | None:
        try:
            p = self.path((v or {}).get("source"))
        except ValueError:
            return None
        return p if p and p.is_file() else None

    def lyric_output(self, v: dict) -> Path:
        """Where a lyric video's render goes (``main`` keeps the old ``<song> - lyrics.mp4`` name)."""
        tail = "lyrics" if v.get("tag") == "main" else f"{v.get('tag')} - lyrics"
        return self.exports_dir(v.get("format") or "mobile") / f"{self.name} - {tail}.mp4"

    def edit_output(self, v: dict) -> Path:
        return self.edits_dir / f"{self.name} - {v.get('tag')}.mp4"

    def video_export(self, v: dict | None) -> Path | None:
        """The rendered result of a video, if there is one."""
        if not v:
            return None
        p = self.edit_output(v) if v.get("kind") == "edit" else self.lyric_output(v)
        return p if p.is_file() else None

    def ensure_default_video(self, fmt: str) -> dict:
        """The format's default lyric video, made (tag ``main``, no source yet) when there is none."""
        return self.default_video(fmt) or self.add_video(fmt, "main")

    def set_video_source(self, v: dict, rel: str | None) -> None:
        """Point a video at a file of the song (``None`` clears it)."""
        if rel is not None:
            self.path(rel)  # refuses anything outside the song folder
        v["source"] = rel

    @property
    def footage_dir(self) -> Path:
        return self.folder / "footage"

    @property
    def oto_dir(self) -> Path:
        return self.footage_dir / "oto"

    def exports_dir(self, fmt: str) -> Path:
        return self.folder / "exports" / fmt

    def snippets_dir(self, fmt: str) -> Path:
        return self.exports_dir(fmt) / "snippets"

    @property
    def edits_dir(self) -> Path:
        return self.exports_dir("mobile") / "edits"

    def lyric_video(self, fmt: str) -> Path | None:
        """The rendered lyric video of the format's default video."""
        v = self.default_video(fmt)
        p = self.lyric_output(v) if v else self.exports_dir(fmt) / f"{self.name} - lyrics.mp4"
        return p if p.is_file() else None

    # ---- settings ----
    @staticmethod
    def video_offset(v: dict | None) -> float:
        """The subtitle timing offset of a video (0 when there is none)."""
        try:
            return float((v or {}).get("time_offset", 0.0) or 0.0)
        except (TypeError, ValueError):
            return 0.0

    @staticmethod
    def set_video_offset(v: dict, value: float) -> None:
        v["time_offset"] = round(float(value), 3)

    # ---- versions: the master sped up / slowed down / transposed ----
    def versions(self) -> list[dict]:
        return self.data.setdefault("versions", [])

    def version(self, vid: str | None) -> dict | None:
        return next((x for x in self.versions() if x.get("id") == vid), None) if vid else None

    def add_version(self, rel: str, label: str, bpm: float, semitones: int = 0, **extra) -> dict:
        self.path(rel)  # refuses anything outside the song folder
        base = slug_tag(label)
        vid, n = base, 2
        while self.version(vid):
            vid, n = f"{base}-{n}", n + 1
        v = {"id": vid, "label": str(label).strip()[:60] or vid, "file": rel, "bpm": float(bpm),
             "semitones": int(semitones), **extra}
        self.versions().append(v)
        return v

    def remove_version(self, vid: str) -> bool:
        before = len(self.versions())
        self.data["versions"] = [x for x in self.versions() if x.get("id") != vid]
        for v in self.videos():  # a video that used it goes back to the original
            if self.video_version_id(v) == vid:
                self.set_video_version(v, None)
        return len(self.versions()) != before

    def version_file(self, ver: dict | None) -> Path | None:
        try:
            p = self.path((ver or {}).get("file"))
        except ValueError:
            return None
        return p if p and p.is_file() else None

    def version_info(self, vid: str | None) -> dict | None:
        """What a video needs from its version: ``{id, label, file, bpm, semitones, ratio, key}``. ``None`` for
        the original, a missing file or an unknown original tempo."""
        ver = self.version(vid)
        a = self.analysis or {}
        f = self.version_file(ver)
        if not ver or f is None or not a.get("bpm"):
            return None
        from audio_analysis import transpose_key
        from warp import ratio_of

        ratio = ratio_of(ver.get("bpm"), a["bpm"])
        if ratio is None:
            return None
        return {"id": ver["id"], "label": ver.get("label"), "file": f, "bpm": float(ver["bpm"]),
                "semitones": int(ver.get("semitones") or 0), "ratio": ratio,
                "key": transpose_key(a.get("key"), int(ver.get("semitones") or 0))}

    @staticmethod
    def video_version_id(v: dict | None) -> str | None:
        """The version id of a video: edit videos keep it in their ``edit`` block (the Edit tab saves it
        there), lyric videos on the video itself."""
        if not v:
            return None
        return ((v.get("edit") or {}).get("version") if v.get("kind") == "edit" else v.get("version")) or None

    @staticmethod
    def set_video_version(v: dict, vid: str | None) -> None:
        if v.get("kind") == "edit":
            v.setdefault("edit", {})["version"] = vid
        else:
            v["version"] = vid
            if not vid:
                v.pop("version_baked", None)

    @staticmethod
    def video_version_baked(v: dict | None) -> bool:
        """A lyric video whose picture was already sped up to its version outside the app (the Oto stitch of
        pieces that are already at the new tempo): the version names its tempo and sound, but the picture must
        not be warped again. Its lyrics still are, because they are timed on the original-speed vocals."""
        return bool(v and v.get("kind") != "edit" and v.get("version") and v.get("version_baked"))

    def video_version(self, v: dict | None) -> dict | None:
        """The version a video plays (``None`` = the original master)."""
        return self.version_info(self.video_version_id(v))

    def version_summary(self, ver: dict) -> dict:
        from warp import ratio_of

        a = self.analysis or {}
        f = self.version_file(ver)
        ratio = ratio_of(ver.get("bpm"), a.get("bpm"))
        expected = (a.get("duration") / ratio) if (ratio and a.get("duration")) else None
        actual = ver.get("duration")
        from audio_analysis import transpose_key

        return {**{k: ver.get(k) for k in ("id", "label", "file", "bpm", "semitones", "duration", "lufs")},
                "key": transpose_key(a.get("key"), int(ver.get("semitones") or 0)),
                "exists": f is not None, "ratio": round(ratio, 4) if ratio else None,
                "expected_duration": round(expected, 2) if expected else None,
                "length_ok": (abs(actual - expected) <= 0.01 * expected) if (expected and actual) else None}

    # ---- clips ----
    def clips(self) -> list[dict]:
        return self.data.setdefault("clips", [])

    def clip(self, clip_id: str) -> dict | None:
        return next((c for c in self.clips() if c.get("id") == clip_id), None)

    def clip_for_file(self, rel: str) -> dict | None:
        return next((c for c in self.clips() if c.get("file") == rel), None)

    def add_clip(self, rel: str, kind: str = "recording", label: str | None = None, **extra) -> dict:
        existing = self.clip_for_file(rel)
        if existing:
            return existing
        clip = {"id": uuid.uuid4().hex[:6], "file": rel, "kind": kind, "label": label or Path(rel).stem, **extra}
        self.clips().append(clip)
        return clip

    def untracked_footage(self) -> list[Path]:
        """Videos in ``footage/`` that no clip, compose slot or Oto group accounts for."""
        known = {c.get("file") for c in self.clips()} | {v.get("source") for v in self.videos()}
        found = []
        if self.footage_dir.is_dir():
            for p in sorted(self.footage_dir.iterdir()):
                if (p.is_file() and p.suffix.lower() in VIDEO_EXTS and not p.name.startswith(".")
                        and ".part." not in p.name and self.rel(p) not in known):
                    found.append(p)
        return found

    # ---- persistence ----
    def save(self) -> None:
        target = self.folder / SONG_FILE
        if self.upgraded:  # keep the schema-1 file once, so the upgrade can be undone by hand
            backup = target.with_name(f"{SONG_FILE}.v1.bak")
            if target.is_file() and not backup.exists():
                shutil.copyfile(target, backup)
            self.upgraded = False
        write_json_atomic(target, self.data)

    def summary(self) -> dict:
        oto = sorted(self.oto_dir.glob("*.mp4")) if self.oto_dir.is_dir() else []

        def count(folder: Path, pattern: str) -> int:
            return len([p for p in folder.glob(pattern) if ".part." not in p.name]) if folder.is_dir() else 0

        return {
            "id": self.id,
            "name": self.name,
            "release_text": self.data.get("release_text"),
            "master": bool(self.master),
            "analysis": self.analysis,
            "versions": [self.version_summary(x) for x in self.versions()],
            "lyrics": bool(self.lyrics),
            "timings": bool(self.timings),
            "compose": {f: bool(self.video_source(self.default_video(f))) for f in FORMAT_IDS},
            "lyric_videos": {f: bool(self.lyric_video(f)) for f in FORMAT_IDS},
            "snippets": sum(count(self.snippets_dir(f), "*.mp4") for f in FORMAT_IDS),
            "edits": count(self.edits_dir, "*.mp4"),
            "oto_pieces": len(oto),
            "clips": len(self.clips()),
            "videos": [{"id": v.get("id"), "tag": v.get("tag"), "format": v.get("format"), "kind": v.get("kind"),
                        "source": bool(self.video_source(v)), "rendered": bool(self.video_export(v)),
                        "has_look": bool(v.get("look")), "version": self.video_version_id(v),
                        "version_baked": self.video_version_baked(v), "reference": self.is_reference(v),
                        "path": v.get("source")}
                       for v in self.videos()],
            "untracked": len(self.untracked_footage()),
        }


class Library:
    def __init__(self, root: Path):
        self.root = Path(root)

    @property
    def songs_dir(self) -> Path:
        return self.root / SONGS_DIRNAME

    @property
    def inbox_dir(self) -> Path:
        return self.root / INBOX_DIRNAME

    @property
    def data_dir(self) -> Path:
        return self.root / DATA_DIRNAME

    def ensure_layout(self) -> list[Path]:
        """Create the folders a project needs (``songs/``, ``inbox/``, ``.content_tools/brand/``) when missing, so an
        empty folder, or one just filled from Google Drive, is a valid project. Returns what it created."""
        made = []
        for folder in (self.songs_dir, self.inbox_dir, self.data_dir / "brand"):
            if not folder.is_dir():
                folder.mkdir(parents=True, exist_ok=True)
                made.append(folder)
        return made

    def song_ids(self) -> list[str]:
        if not self.songs_dir.is_dir():
            return []
        return sorted(
            (p.name for p in self.songs_dir.iterdir() if p.is_dir() and not p.name.startswith(".")),
            key=str.lower,
        )

    def songs(self) -> list[Song]:
        return [Song(self.songs_dir / i) for i in self.song_ids()]

    def get(self, song_id: str | None) -> Song | None:
        """The song with this id, or by name/alias (case-insensitive); never leaves ``songs/``."""
        if not song_id or Path(song_id).name != song_id:
            return None  # names never contain a path separator
        direct = self.songs_dir / Path(song_id).name
        if direct.is_dir() and not Path(song_id).name.startswith("."):
            return Song(direct)
        wanted = song_id.strip().lower()
        for s in self.songs():
            if wanted in {s.name.lower(), *(a.lower() for a in s.data.get("aliases") or [])}:
                return s
        return None

    def create(self, name: str, **fields) -> Song:
        folder_name = safe_name(name)
        folder = self.songs_dir / folder_name
        if folder.exists():
            raise FileExistsError(f"A song called {folder_name!r} already exists.")
        folder.mkdir(parents=True)
        (folder / "footage").mkdir()
        song = Song(folder, {**default_song_data(folder_name), "name": folder_name, **fields})
        song.save()
        return song

    def inbox_files(self) -> list[Path]:
        if not self.inbox_dir.is_dir():
            return []
        return sorted(
            (p for p in self.inbox_dir.rglob("*") if p.is_file() and not p.name.startswith(".") and ".part." not in p.name),
            key=lambda p: str(p).lower(),
        )

    def move_into_song(self, src: Path, song: Song, subdir: str = "footage") -> Path:
        """Move a file (typically from the inbox) into a song folder without overwriting anything."""
        dst = song.path(f"{subdir}/{Path(src).name}")
        if dst.exists():
            raise FileExistsError(f"{dst.name} already exists in {subdir}/")
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        return dst


def classify_video(width: int, height: int, name: str = "") -> str:
    """Best guess for what a video is, from its size and name: ``mobile``, ``youtube``, ``oto`` or
    ``recording``. Only a suggestion for the UI; nothing depends on it."""
    if re.search(r"_\d+\.\w+$", name):
        return "oto"
    if height > width:
        return "mobile"
    if width >= 3000:
        return "youtube"
    return "recording"
