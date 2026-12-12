"""Shared fixtures: a throw-away project root holding a song library.

    root = Path(tmp.name)
    stop = use_project(root)               # points lyrics_sync_ui at it (call stop() in tearDown)
    add_song(root, "song", lyrics="[Verse]\\nhola\\n", compose={"mobile": "108x192", "youtube": "192x108"},
             master=True, timings=[{...}])
"""

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import library
from lyrics_sync import find_ffmpeg

DEFAULT_LINES = [{"text": "hola", "start": 0.2, "end": 1.5, "words": [{"text": "hola", "start": 0.2, "end": 1.5}]}]


def make_video(path: Path, size: str = "108x192", seconds: float = 2, rate: int = 15, freq: int = 440):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [find_ffmpeg(), "-hide_banner", "-v", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc=size={size}:rate={rate}:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=22050:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )
    return path


def make_wav(path: Path, seconds: float = 3, freq: int = 440):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
         f"sine=frequency={freq}:sample_rate=22050:duration={seconds}", str(path)],
        check=True,
    )
    return path


def add_song(root: Path, name: str, *, lyrics: str | None = None, master: bool = False,
             compose: dict | None = None, timings: list | None = None, lyric_videos: dict | None = None,
             **fields) -> library.Song:
    """Create ``songs/<name>/`` with the given parts.

    ``compose`` maps a format id to a video size (e.g. ``{"mobile": "108x192"}``); the file is
    ``footage/<name> - Compose.mp4`` (mobile) or ``footage/<name> - Compose 4K.mp4`` (others) and is
    registered in song.json. ``lyric_videos`` does the same for ``exports/<format>/<name> - lyrics.mp4``.
    """
    song = library.Library(root).create(name, **fields)
    if lyrics is not None:
        (song.folder / f"{name}.txt").write_text(lyrics, encoding="utf-8")
        song.data["lyrics"] = f"{name}.txt"
    if master:
        make_wav(song.folder / f"{name}.wav")
        song.data["master"] = f"{name}.wav"
    for fmt, size in (compose or {}).items():
        rel = f"footage/{name} - Compose.mp4" if fmt == "mobile" else f"footage/{name} - Compose 4K.mp4"
        make_video(song.folder / rel, size)
        song.set_video_source(song.ensure_default_video(fmt), rel)
    for fmt, size in (lyric_videos or {}).items():
        make_video(song.exports_dir(fmt) / f"{name} - lyrics.mp4", size)
    if timings is not None:
        song.timings_path.write_text(json.dumps(timings), encoding="utf-8")
        song.data["timings"] = song.rel(song.timings_path)
    song.save()
    return song


def use_project(root: Path):
    """Point ``lyrics_sync_ui`` at ``root``; returns the function that undoes it."""
    import lyrics_sync_ui

    patcher = mock.patch.object(lyrics_sync_ui, "PROJECT_ROOT", Path(root))
    no_logo = mock.patch.object(lyrics_sync_ui, "LOGO_FILE", None)  # a test project has no logo unless it adds one
    patcher.start()
    no_logo.start()

    def stop():
        no_logo.stop()
        patcher.stop()

    return stop
