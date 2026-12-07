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
SCHEMA_VERSION = 1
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
        "compose": {},
        "formats": {},
        "clips": [],
        "snippet": {},
    }


class Song:
    """One song folder. Paths in ``song.json`` are relative to the folder and may never leave it."""

    def __init__(self, folder: Path, data: dict | None = None):
        self.folder = Path(folder)
        loaded = data if data is not None else read_json(self.folder / SONG_FILE, {})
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

    def compose(self, fmt: str) -> Path | None:
        rel = (self.data.get("compose") or {}).get(fmt)
        try:
            p = self.path(rel)
        except ValueError:
            return None
        return p if p and p.is_file() else None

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
        p = self.exports_dir(fmt) / f"{self.name} - lyrics.mp4"
        return p if p.is_file() else None

    # ---- settings ----
    def time_offset(self, fmt: str) -> float:
        try:
            return float(((self.data.get("formats") or {}).get(fmt) or {}).get("time_offset", 0.0))
        except (TypeError, ValueError):
            return 0.0

    def set_time_offset(self, fmt: str, value: float) -> None:
        self.data.setdefault("formats", {}).setdefault(fmt, {})["time_offset"] = round(float(value), 3)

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
        known = {c.get("file") for c in self.clips()} | set((self.data.get("compose") or {}).values())
        found = []
        if self.footage_dir.is_dir():
            for p in sorted(self.footage_dir.iterdir()):
                if (p.is_file() and p.suffix.lower() in VIDEO_EXTS and not p.name.startswith(".")
                        and ".part." not in p.name and self.rel(p) not in known):
                    found.append(p)
        return found

    # ---- persistence ----
    def save(self) -> None:
        write_json_atomic(self.folder / SONG_FILE, self.data)

    def summary(self) -> dict:
        oto = sorted(self.oto_dir.glob("*.mp4")) if self.oto_dir.is_dir() else []

        def count(folder: Path, pattern: str) -> int:
            return len([p for p in folder.glob(pattern) if ".part." not in p.name]) if folder.is_dir() else 0

        return {
            "id": self.id,
            "name": self.name,
            "release_text": self.data.get("release_text"),
            "master": bool(self.master),
            "lyrics": bool(self.lyrics),
            "timings": bool(self.timings),
            "compose": {f: bool(self.compose(f)) for f in FORMAT_IDS},
            "lyric_videos": {f: bool(self.lyric_video(f)) for f in FORMAT_IDS},
            "snippets": sum(count(self.snippets_dir(f), "*.mp4") for f in FORMAT_IDS),
            "edits": count(self.edits_dir, "*.mp4"),
            "oto_pieces": len(oto),
            "clips": len(self.clips()),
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
        song = Song(folder, {"name": folder_name, **fields})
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
