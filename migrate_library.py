"""Move the old flat layout (wav_files/, lyrics/, sm_content/, oto_generated_clips/, recordings/) into
the song library (``songs/<name>/``, see ``library.py``).

    python3 migrate_library.py                    # dry run: prints every planned move, changes nothing
    python3 migrate_library.py --apply            # do it (logged, so it can be undone)
    python3 migrate_library.py --undo <log.json>  # put everything back

Nothing is ever deleted or overwritten: a move whose target exists is skipped with a warning, and
only folders that end up empty are removed.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import library
from lyrics_sync import normalise_name

VIDEO = {".mp4", ".mov", ".m4v"}
COMPOSE_RE = re.compile(r"^(?P<song>.+?) - Compose(?:_\d+)?$")
OUTPUT_RE = re.compile(r"^(?P<song>.+?) - (?:lyrics|snippet\b.*)$")


@dataclass
class Move:
    src: Path
    dst: Path
    note: str = ""


@dataclass
class Plan:
    root: Path
    moves: list[Move] = field(default_factory=list)
    songs: dict[str, dict] = field(default_factory=dict)  # song name -> song.json data
    warnings: list[str] = field(default_factory=list)
    unrecognised: list[Path] = field(default_factory=list)
    _targets: set[Path] = field(default_factory=set)
    _sources: set[Path] = field(default_factory=set)

    def add(self, src: Path, dst: Path, note: str = "") -> bool:
        if src in self._sources:  # already planned by a more specific rule
            return False
        self._sources.add(src)
        if dst in self._targets or dst.exists():
            self.warnings.append(f"skipped {src.name}: {dst} already exists")
            return False
        self._targets.add(dst)
        self.moves.append(Move(src, dst, note))
        return True


def _files(folder: Path, suffixes: set[str] | None = None) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(
        p for p in folder.iterdir()
        if p.is_file() and not p.name.startswith(".") and (suffixes is None or p.suffix.lower() in suffixes)
    )


def _fingerprint(path: Path) -> tuple:
    """Size plus a hash of the first and last MB: enough to tell a copy from a different render."""
    size = path.stat().st_size
    h = hashlib.sha1()
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if size > (2 << 20):
            f.seek(-(1 << 20), 2)
            h.update(f.read(1 << 20))
    return size, h.hexdigest()


class _Names:
    """song name <-> normalised key, so 'Ruido Blanco' and 'ruido  blanco' are one song."""

    def __init__(self):
        self.by_key: dict[str, str] = {}

    def add(self, name: str) -> str:
        return self.by_key.setdefault(normalise_name(name), name.strip())

    def find(self, name: str) -> str | None:
        return self.by_key.get(normalise_name(name))

    def fuzzy(self, name: str, threshold: float = 0.75) -> str | None:
        target = normalise_name(name)
        best, score = None, 0.0
        for key, display in self.by_key.items():
            r = difflib.SequenceMatcher(None, target, key).ratio()
            if r > score:
                best, score = display, r
        return best if score >= threshold else None


def plan_migration(root: Path) -> Plan:
    root = Path(root)
    plan = Plan(root)
    lib = library.Library(root)
    songs_dir = lib.songs_dir
    wav_dir, lyr_dir = root / "wav_files", root / "lyrics"
    sm, oto, rec = root / "sm_content", root / "oto_generated_clips", root / "recordings"
    old_cfg = root / ".lyrics_sync"

    # ---- 1. which songs exist (audio first, then videos) ----
    names = _Names()
    for p in _files(wav_dir, {".wav", ".mp3"}) + _files(root, {".mp3", ".wav"}):
        names.add(p.stem)
    for folder in (sm, oto / "joined", oto):
        for p in _files(folder, VIDEO):
            m = COMPOSE_RE.match(p.stem)
            if m:
                names.add(m.group("song"))
    for folder in (sm, sm / "youtube"):
        for p in _files(folder, VIDEO | {".ass", ".json"}):
            m = OUTPUT_RE.match(p.stem.removesuffix(".json")) if p.suffix == ".json" else OUTPUT_RE.match(p.stem)
            if m:
                names.add(m.group("song"))

    lyrics_files = _files(lyr_dir, {".txt"}) + _files(root, {".txt"})
    aliases: dict[str, list[str]] = {}
    lyric_owner: dict[Path, str] = {}
    for p in lyrics_files:
        owner = names.find(p.stem)
        if owner is None:
            owner = names.fuzzy(p.stem)
            if owner is not None:
                aliases.setdefault(owner, []).append(p.stem)
                plan.warnings.append(f"lyrics '{p.name}' looks like a misspelling of '{owner}': filed there "
                                     f"(old name kept as an alias)")
        if owner is None:
            owner = names.add(p.stem)  # a lyrics-only song
        lyric_owner[p] = owner

    for display in names.by_key.values():
        data = library.default_song_data(display)
        data.pop("videos")  # filled by the schema-1 -> 2 upgrade below
        data["compose"] = {}
        data["aliases"] = aliases.get(display, [])
        plan.songs[display] = data

    def folder_of(name: str) -> Path:
        return songs_dir / library.safe_name(name)

    def owner_of(stem: str) -> str | None:
        return names.find(stem)

    # ---- 2. audio and lyrics ----
    masters: dict[str, list[Path]] = {}
    for p in _files(wav_dir, {".wav", ".mp3"}) + _files(root, {".mp3", ".wav"}):
        owner = owner_of(p.stem)
        if owner:
            masters.setdefault(owner, []).append(p)
    for owner, files in masters.items():
        files.sort(key=lambda p: (p.suffix.lower() != ".wav", str(p)))  # wav is the master
        for p in files:
            if plan.add(p, folder_of(owner) / f"{owner}{p.suffix.lower()}", "master" if p is files[0] else "audio copy"):
                if p is files[0]:
                    plan.songs[owner]["master"] = f"{owner}{p.suffix.lower()}"
    for p, owner in lyric_owner.items():
        if plan.add(p, folder_of(owner) / f"{owner}.txt", "lyrics"):
            plan.songs[owner]["lyrics"] = f"{owner}.txt"

    # ---- 3. timings ----
    for p in _files(sm):
        if p.name.endswith(" - lyrics.json") or p.name.endswith(" - lyrics.json.bak"):
            owner = owner_of(p.name.split(" - lyrics.json")[0])
            if owner:
                tail = ".bak" if p.name.endswith(".bak") else ""
                if plan.add(p, folder_of(owner) / f"{owner} - timings.json{tail}", "timings") and not tail:
                    plan.songs[owner]["timings"] = f"{owner} - timings.json"

    # ---- 4. footage ----
    for p in _files(sm, VIDEO):
        m = COMPOSE_RE.match(p.stem)
        if m and owner_of(m.group("song")) and "_" not in p.stem.rsplit(" - Compose", 1)[-1]:
            owner = owner_of(m.group("song"))
            if plan.add(p, folder_of(owner) / "footage" / p.name, "phone version"):
                plan.songs[owner]["compose"]["mobile"] = f"footage/{p.name}"
    for p in _files(oto / "joined", VIDEO):
        m = COMPOSE_RE.match(p.stem)
        owner = owner_of(m.group("song")) if m else None
        if owner:
            rel = f"footage/{owner} - Compose 4K{p.suffix.lower()}"
            if plan.add(p, folder_of(owner) / rel, "YouTube version (joined)"):
                plan.songs[owner]["compose"]["youtube"] = rel
    for p in _files(oto, VIDEO):
        m = COMPOSE_RE.match(p.stem)
        owner = owner_of(m.group("song")) if m else None
        if owner:
            plan.add(p, folder_of(owner) / "footage" / "oto" / p.name, "Oto piece")

    # ---- 5. exports ----
    for fmt, folder in (("mobile", sm), ("youtube", sm / "youtube")):
        for p in _files(folder):
            m = OUTPUT_RE.match(p.stem)
            if not m or not owner_of(m.group("song")):
                continue
            owner = owner_of(m.group("song"))
            sub = "snippets" if " - snippet" in p.name else ""
            if fmt == "mobile" and sub:  # loose copies in the root: only moved if not a duplicate
                twin = sm / "snippets" / p.name
                if twin.is_file():
                    if _fingerprint(twin) == _fingerprint(p):
                        plan.add(p, root / library.INBOX_DIRNAME / "_duplicates" / p.name, "duplicate of snippets/")
                    else:
                        plan.warnings.append(f"{p.name} differs from snippets/{p.name}: left in place")
                    continue
            dst = folder_of(owner) / "exports" / fmt / sub / p.name if sub else folder_of(owner) / "exports" / fmt / p.name
            plan.add(p, dst, f"{fmt} export")
    for fmt, folder in (("mobile", sm / "snippets"), ("youtube", sm / "youtube" / "snippets")):
        for p in _files(folder, VIDEO):
            m = OUTPUT_RE.match(p.stem)
            owner = owner_of(m.group("song")) if m else None
            if owner:
                plan.add(p, folder_of(owner) / "exports" / fmt / "snippets" / p.name, f"{fmt} snippet")

    # ---- 6. unassigned recordings and edits -> inbox ----
    for p in _files(rec):
        plan.add(p, root / library.INBOX_DIRNAME / "recordings" / p.name, "recording (assign it to a song)")
    for p in _files(sm / "edits"):
        plan.add(p, root / library.INBOX_DIRNAME / "edits" / p.name, "edit (assign it to a song)")

    # ---- 7. app data ----
    data_dir = lib.data_dir
    if (sm / "previews").is_dir():
        plan.add(sm / "previews", data_dir / "previews", "preview cache")
    if (old_cfg / "presets.json").is_file():
        plan.add(old_cfg / "presets.json", data_dir / "presets.json", "presets")
    if (old_cfg / "proxies").is_dir():
        plan.add(old_cfg / "proxies", data_dir / "proxies", "preview copies")
    for name in ("song_settings.json", "edit_settings.json"):
        if (old_cfg / name).is_file():
            plan.add(old_cfg / name, data_dir / "legacy" / name, "old settings (merged into song.json)")
    settings = library.read_json(old_cfg / "song_settings.json", {})
    for key, entry in settings.items():
        owner = owner_of(key)
        if not owner or not isinstance(entry, dict):
            plan.warnings.append(f"settings for unknown song {key!r} kept only in legacy/song_settings.json")
            continue
        formats = plan.songs[owner].setdefault("formats", {})
        if "time_offset" in entry:
            formats.setdefault("mobile", {})["time_offset"] = entry["time_offset"]
        for fid, fe in (entry.get("formats") or {}).items():
            if isinstance(fe, dict) and "time_offset" in fe:
                formats.setdefault(fid, {})["time_offset"] = fe["time_offset"]
    if (old_cfg / "edit_settings.json").is_file():
        plan.warnings.append("per-recording edit settings stay in legacy/edit_settings.json (clips are re-added from the inbox)")

    # ---- 8. anything left behind ----
    moved = {m.src for m in plan.moves}
    for folder in (wav_dir, lyr_dir, sm, sm / "youtube", sm / "snippets", oto, oto / "joined", rec):
        for p in _files(folder):
            if p not in moved:
                plan.unrecognised.append(p)
    return plan


# ---------------------------------------------------------------------------


def _log_path(root: Path) -> Path:
    return root / library.DATA_DIRNAME / "migrations" / f"{time.strftime('%Y%m%d-%H%M%S')}.json"


def apply_plan(plan: Plan) -> Path:
    """Execute the plan. The log is rewritten after every step so a crash can still be undone."""
    log_file = _log_path(plan.root)
    entries: list[dict] = []

    def flush():
        library.write_json_atomic(log_file, {"root": str(plan.root), "entries": entries})

    flush()
    for mv in plan.moves:
        if not mv.src.exists() or mv.dst.exists():
            plan.warnings.append(f"skipped {mv.src}: source gone or target exists")
            continue
        mv.dst.parent.mkdir(parents=True, exist_ok=True)
        entries.append({"op": "move", "src": str(mv.src), "dst": str(mv.dst), "done": False})
        flush()
        shutil.move(str(mv.src), str(mv.dst))
        entries[-1]["done"] = True
        flush()
    for name, data in plan.songs.items():
        target = plan.root / library.SONGS_DIRNAME / library.safe_name(name) / library.SONG_FILE
        if target.exists():
            plan.warnings.append(f"{target} already exists, left as it was")
            continue
        entries.append({"op": "create", "path": str(target)})
        flush()
        library.write_json_atomic(target, library.upgrade_song_data(data)[0])
    # tidy: remove old folders that are now empty (a lone .DS_Store counts as empty)
    for folder in (plan.root / "wav_files", plan.root / "lyrics", plan.root / "recordings",
                   plan.root / "oto_generated_clips" / "joined", plan.root / "oto_generated_clips",
                   plan.root / "sm_content" / "youtube", plan.root / "sm_content" / "snippets",
                   plan.root / "sm_content" / "edits", plan.root / "sm_content", plan.root / ".lyrics_sync"):
        if folder.is_dir():
            leftovers = [p for p in folder.iterdir() if p.name != ".DS_Store"]
            if not leftovers:
                (folder / ".DS_Store").unlink(missing_ok=True)
                folder.rmdir()
                entries.append({"op": "rmdir", "path": str(folder)})
                flush()
    return log_file


def undo(log_file: Path) -> list[str]:
    log = json.loads(Path(log_file).read_text(encoding="utf-8"))
    notes = []
    for e in reversed(log["entries"]):
        if e["op"] == "rmdir":
            Path(e["path"]).mkdir(parents=True, exist_ok=True)
        elif e["op"] == "create":
            p = Path(e["path"])
            p.unlink(missing_ok=True)
            try:
                p.parent.rmdir()
            except OSError:
                pass
        elif e["op"] == "move":
            src, dst = Path(e["src"]), Path(e["dst"])
            if dst.exists() and not src.exists():
                src.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(dst), str(src))
            else:
                notes.append(f"not restored: {dst} -> {src}")
    # empty song folders the migration created
    root = Path(log["root"])
    songs = root / library.SONGS_DIRNAME
    for folder in sorted(songs.rglob("*"), key=lambda p: len(p.parts), reverse=True) if songs.is_dir() else []:
        if folder.is_dir():
            try:
                folder.rmdir()
            except OSError:
                pass
    try:
        songs.rmdir()
    except OSError:
        pass
    return notes


def describe(plan: Plan) -> str:
    out = []
    root = plan.root

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(root))
        except ValueError:
            return str(p)

    for mv in plan.moves:
        out.append(f"  {rel(mv.src)}\n      -> {rel(mv.dst)}   [{mv.note}]")
    out.append(f"\n{len(plan.moves)} move(s), {len(plan.songs)} song(s): " + ", ".join(sorted(plan.songs)))
    if plan.warnings:
        out.append("\nWarnings:")
        out += [f"  - {w}" for w in plan.warnings]
    if plan.unrecognised:
        out.append("\nNot recognised, left where they are:")
        out += [f"  - {rel(p)}" for p in plan.unrecognised]
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project-root", type=Path, default=Path(__file__).resolve().parent.parent)
    ap.add_argument("--apply", action="store_true", help="really move the files")
    ap.add_argument("--undo", type=Path, metavar="LOG", help="restore a previous migration from its log")
    args = ap.parse_args(argv)
    root = args.project_root.expanduser().resolve()
    if args.undo:
        notes = undo(args.undo)
        print("\n".join(notes) or "Restored.")
        return 0
    plan = plan_migration(root)
    print(describe(plan))
    if not args.apply:
        print("\nDry run: nothing was changed. Run again with --apply to move the files.")
        return 0
    log = apply_plan(plan)
    print(f"\nDone. Undo with: python3 migrate_library.py --project-root '{root}' --undo '{log}'")
    return 0


if __name__ == "__main__":
    sys.exit(main())
