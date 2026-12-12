"""Studio asset discovery: songs and snippet sources from the library, and the end-card logo."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import add_song, use_project

import lyrics_sync_ui as ui
import routes_snippets


class LibraryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(use_project(self.root))


class TestSongList(LibraryCase):
    def setUp(self):
        super().setUp()
        add_song(self.root, "song", lyrics="[Verse]\nhola\n", master=True, compose={"mobile": "108x192"},
                 lyric_videos={"mobile": "108x192"}, timings=[{"text": "hola", "start": 0, "end": 1, "words": []}])
        add_song(self.root, "other", compose={"mobile": "108x192"})
        # stray files in the root or in the songs folder are not songs
        (self.root / "Untitled.jpg").write_bytes(b"")
        (self.root / "songs" / "notes.txt").write_text("x")

    def test_a_song_is_listed_iff_its_folder_exists(self):
        names = [s["name"] for s in ui.get_songs()["songs"]]
        self.assertEqual(names, ["other", "song"])

    def test_paths_follow_song_json(self):
        songs = {s["name"]: s for s in ui.get_songs()["songs"]}
        song = songs["song"]
        self.assertEqual(Path(song["video_path"]).name, "song - Compose.mp4")
        self.assertEqual(Path(song["rendered_path"]).name, "song - lyrics.mp4")
        self.assertEqual(Path(song["lyrics_path"]).name, "song.txt")
        self.assertEqual(Path(song["wav_path"]).name, "song.wav")
        self.assertTrue(song["has_timings"])
        self.assertTrue(song["ready_to_preview"])

    def test_compose_video_is_not_reported_as_rendered(self):
        other = {s["name"]: s for s in ui.get_songs()["songs"]}["other"]
        self.assertIsNone(other["rendered_path"])
        self.assertFalse(other["has_timings"])
        self.assertFalse(other["ready_to_preview"])  # no lyrics yet

    def test_formats_see_their_own_video(self):
        add_song(self.root, "wide", compose={"youtube": "192x108"})
        songs = {s["name"]: s for s in ui.get_songs("youtube")["songs"]}
        self.assertEqual(Path(songs["wide"]["video_path"]).name, "wide - Compose 4K.mp4")
        self.assertIsNone(songs["song"]["video_path"])
        mobile = {s["name"]: s for s in ui.get_songs()["songs"]}
        self.assertIsNone(mobile["wide"]["video_path"])

    def test_song_json_pointing_at_a_missing_file_reports_none(self):
        song = ui.lib().get("other")
        song.set_video_source(song.ensure_default_video("mobile"), "footage/gone.mp4")
        song.save()
        other = {s["name"]: s for s in ui.get_songs()["songs"]}["other"]
        self.assertIsNone(other["video_path"])


class TestSnippetSources(LibraryCase):
    def setUp(self):
        super().setUp()
        add_song(self.root, "song", lyric_videos={"mobile": "108x192"})
        add_song(self.root, "other", compose={"mobile": "108x192"})
        patcher = mock.patch.object(ui, "get_duration", return_value=42.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_rendered_lyric_videos_are_sources(self):
        data = routes_snippets.snippet_sources()
        self.assertEqual([s["name"] for s in data["songs"]], ["song"])
        self.assertEqual(data["songs"][0]["duration"], 42.0)

    def test_sources_follow_the_format(self):
        self.assertEqual(routes_snippets.snippet_sources("youtube")["songs"], [])


class TestDefaultLogo(unittest.TestCase):
    def test_prefers_any_known_extension(self):
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                folder = root / "gemini_gens"
                folder.mkdir()
                (folder / f"{ui.DEFAULT_LOGO_STEM}{ext}").write_bytes(b"")
                self.assertEqual(ui.default_logo(root).suffix, ext)

    def test_missing_logo_falls_back_to_jpg_path(self):
        with tempfile.TemporaryDirectory() as td:
            logo = ui.default_logo(Path(td))
            self.assertEqual(logo.name, f"{ui.DEFAULT_LOGO_STEM}.jpg")
            self.assertFalse(logo.is_file())


if __name__ == "__main__":
    unittest.main()
