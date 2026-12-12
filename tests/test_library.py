"""Tests for library.py (song folders) and migrate_library.py (old layout -> songs/)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import library
import migrate_library


def touch(path: Path, content: bytes = b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def old_layout(root: Path):
    """A miniature of the real project before the migration."""
    touch(root / "wav_files" / "ruido blanco.wav", b"wav")
    touch(root / "ruido blanco.mp3", b"mp3")
    touch(root / "lyrics" / "rudio blanco.txt", b"[Verse]\nhola")
    touch(root / "lyrics" / "otra (2am).txt", b"[Verse]\nx")
    touch(root / "wav_files" / "otra (2am).wav", b"wav2")
    touch(root / "sm_content" / "ruido blanco - Compose.mp4", b"phone")
    touch(root / "sm_content" / "ruido blanco - lyrics.mp4", b"lyr")
    touch(root / "sm_content" / "ruido blanco - lyrics.ass", b"ass")
    touch(root / "sm_content" / "ruido blanco - lyrics.json", b"{}")
    touch(root / "sm_content" / "ruido blanco - lyrics.json.bak", b"{}")
    touch(root / "sm_content" / "youtube" / "ruido blanco - lyrics.mp4", b"yt")
    touch(root / "sm_content" / "snippets" / "ruido blanco - snippet 00m10.00s-00m20.00s.mp4", b"s" * 100)
    touch(root / "sm_content" / "ruido blanco - snippet 00m10.00s-00m20.00s.mp4", b"s" * 100)  # duplicate
    touch(root / "sm_content" / "ruido blanco - snippet 00m30.00s-00m40.00s.mp4", b"a" * 100)  # different content
    touch(root / "sm_content" / "snippets" / "ruido blanco - snippet 00m30.00s-00m40.00s.mp4", b"b" * 100)
    touch(root / "sm_content" / "edits" / "fl-test.mp4", b"edit")
    touch(root / "sm_content" / "previews" / "abc.mp4", b"p")
    touch(root / "oto_generated_clips" / "ruido blanco - Compose.mp4", b"o1")
    touch(root / "oto_generated_clips" / "ruido blanco - Compose_2.mp4", b"o2")
    touch(root / "oto_generated_clips" / "joined" / "ruido blanco - Compose.mp4", b"4k")
    touch(root / "recordings" / "take.mp4", b"rec")
    touch(root / "sm_content" / "mystery.mp4", b"??")
    touch(root / ".lyrics_sync" / "presets.json", b"{}")
    (root / ".lyrics_sync" / "song_settings.json").write_text(json.dumps(
        {"ruido blanco": {"time_offset": 0.1, "formats": {"youtube": {"time_offset": -0.04}}}}))


def snapshot(root: Path):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class TestLibrary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lib = library.Library(self.root)

    def test_create_get_and_alias(self):
        s = self.lib.create("my song (v2)", aliases=["old name"])
        self.assertTrue((s.folder / "song.json").is_file())
        self.assertEqual(self.lib.get("my song (v2)").id, "my song (v2)")
        self.assertEqual(self.lib.get("OLD NAME").id, "my song (v2)")
        self.assertIsNone(self.lib.get("nope"))
        with self.assertRaises(FileExistsError):
            self.lib.create("my song (v2)")

    def test_names_cannot_escape_the_songs_folder(self):
        self.assertEqual(library.safe_name("../../etc/passwd"), "etc passwd")
        with self.assertRaises(ValueError):
            library.safe_name("///")
        self.assertIsNone(self.lib.get("../outside"))
        s = self.lib.create("a")
        with self.assertRaises(ValueError):
            s.path("../../secret")
        s.data["master"] = "../../secret.wav"
        self.assertIsNone(s.master)

    def test_paths_and_settings(self):
        s = self.lib.create("a")
        touch(s.folder / "a.wav")
        s.data["master"] = "a.wav"
        self.assertEqual(s.master, (s.folder / "a.wav").resolve())
        s.set_video_offset(s.ensure_default_video("youtube"), -0.04)
        s.save()
        again = self.lib.get("a")
        self.assertEqual(again.video_offset(again.default_video("youtube")), -0.04)
        self.assertEqual(again.video_offset(again.default_video("mobile")), 0.0)
        self.assertEqual(again.timings_path, s.folder / "a - timings.json")

    def test_clips_and_untracked_footage(self):
        s = self.lib.create("a")
        touch(s.footage_dir / "x.mp4")
        touch(s.footage_dir / "y.mp4")
        self.assertEqual([p.name for p in s.untracked_footage()], ["x.mp4", "y.mp4"])
        clip = s.add_clip("footage/x.mp4", "recording")
        self.assertIs(s.add_clip("footage/x.mp4"), clip)  # no duplicates
        self.assertEqual([p.name for p in s.untracked_footage()], ["y.mp4"])
        self.assertEqual(s.summary()["clips"], 1)

    def test_move_into_song_never_overwrites(self):
        s = self.lib.create("a")
        touch(self.lib.inbox_dir / "r.mp4", b"1")
        dst = self.lib.move_into_song(self.lib.inbox_dir / "r.mp4", s)
        self.assertEqual(dst.read_bytes(), b"1")
        touch(self.lib.inbox_dir / "r.mp4", b"2")
        with self.assertRaises(FileExistsError):
            self.lib.move_into_song(self.lib.inbox_dir / "r.mp4", s)
        self.assertEqual(dst.read_bytes(), b"1")

    def test_classify_video(self):
        self.assertEqual(library.classify_video(1080, 1920), "mobile")
        self.assertEqual(library.classify_video(3840, 2160), "youtube")
        self.assertEqual(library.classify_video(1920, 1080), "recording")
        self.assertEqual(library.classify_video(3840, 2160, "x - Compose_2.mp4"), "oto")


class TestMigration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        old_layout(self.root)

    def test_dry_run_changes_nothing(self):
        before = snapshot(self.root)
        plan = migrate_library.plan_migration(self.root)
        self.assertGreater(len(plan.moves), 10)
        self.assertEqual(snapshot(self.root), before)

    def test_plan_assigns_every_file_to_the_right_place(self):
        plan = migrate_library.plan_migration(self.root)
        dst = {str(m.src.relative_to(self.root)): str(m.dst.relative_to(self.root)) for m in plan.moves}
        self.assertEqual(dst["wav_files/ruido blanco.wav"], "songs/ruido blanco/ruido blanco.wav")
        self.assertEqual(dst["ruido blanco.mp3"], "songs/ruido blanco/ruido blanco.mp3")
        # the misspelled lyrics file is filed under the real song, its old name kept as an alias
        self.assertEqual(dst["lyrics/rudio blanco.txt"], "songs/ruido blanco/ruido blanco.txt")
        self.assertEqual(plan.songs["ruido blanco"]["aliases"], ["rudio blanco"])
        self.assertEqual(dst["sm_content/ruido blanco - lyrics.json"], "songs/ruido blanco/ruido blanco - timings.json")
        self.assertEqual(dst["sm_content/ruido blanco - lyrics.mp4"], "songs/ruido blanco/exports/mobile/ruido blanco - lyrics.mp4")
        self.assertEqual(dst["sm_content/youtube/ruido blanco - lyrics.mp4"],
                         "songs/ruido blanco/exports/youtube/ruido blanco - lyrics.mp4")
        self.assertEqual(dst["oto_generated_clips/joined/ruido blanco - Compose.mp4"],
                         "songs/ruido blanco/footage/ruido blanco - Compose 4K.mp4")
        self.assertEqual(dst["oto_generated_clips/ruido blanco - Compose_2.mp4"],
                         "songs/ruido blanco/footage/oto/ruido blanco - Compose_2.mp4")
        self.assertEqual(dst["recordings/take.mp4"], "inbox/recordings/take.mp4")
        self.assertEqual(dst["sm_content/previews"], ".content_tools/previews")
        data = plan.songs["ruido blanco"]
        self.assertEqual(data["compose"], {"mobile": "footage/ruido blanco - Compose.mp4",
                                           "youtube": "footage/ruido blanco - Compose 4K.mp4"})
        self.assertEqual(data["master"], "ruido blanco.wav")
        self.assertEqual(data["formats"], {"mobile": {"time_offset": 0.1}, "youtube": {"time_offset": -0.04}})
        self.assertIn(self.root / "sm_content" / "mystery.mp4", plan.unrecognised)

    def test_duplicates_are_set_aside_but_different_files_are_not(self):
        plan = migrate_library.plan_migration(self.root)
        dup = "sm_content/ruido blanco - snippet 00m10.00s-00m20.00s.mp4"
        diff = "sm_content/ruido blanco - snippet 00m30.00s-00m40.00s.mp4"
        moved = {str(m.src.relative_to(self.root)): m for m in plan.moves}
        self.assertTrue(str(moved[dup].dst.relative_to(self.root)).startswith("inbox/_duplicates/"))
        self.assertNotIn(diff, moved)
        self.assertTrue(any("differs" in w for w in plan.warnings))

    def test_apply_then_library_reads_it_then_undo_restores_everything(self):
        before = snapshot(self.root)
        plan = migrate_library.plan_migration(self.root)
        log = migrate_library.apply_plan(plan)
        lib = library.Library(self.root)
        self.assertEqual(lib.song_ids(), ["otra (2am)", "ruido blanco"])
        s = lib.get("rudio blanco")  # the alias finds it
        self.assertEqual(s.name, "ruido blanco")
        self.assertTrue(s.master and s.lyrics and s.timings)
        self.assertTrue(s.video_source(s.default_video("mobile")) and s.video_source(s.default_video("youtube")))
        self.assertEqual(s.video_offset(s.default_video("youtube")), -0.04)
        self.assertFalse((self.root / "wav_files").exists())
        self.assertTrue((self.root / "sm_content" / "mystery.mp4").is_file())  # unrecognised stays
        # every original file is somewhere new, none lost
        after = snapshot(self.root)
        old_bytes = sorted(before.values())
        new_bytes = sorted(v for k, v in after.items() if not k.endswith("song.json") and "migrations" not in k)
        self.assertEqual(old_bytes, new_bytes)

        notes = migrate_library.undo(log)
        self.assertEqual(notes, [])
        restored = {k: v for k, v in snapshot(self.root).items() if "migrations" not in k}
        self.assertEqual(restored, before)
        self.assertFalse((self.root / "songs").exists())

    def test_never_overwrites_existing_files(self):
        touch(self.root / "songs" / "ruido blanco" / "ruido blanco.wav", b"already here")
        plan = migrate_library.plan_migration(self.root)
        migrate_library.apply_plan(plan)
        self.assertEqual((self.root / "songs" / "ruido blanco" / "ruido blanco.wav").read_bytes(), b"already here")
        self.assertTrue((self.root / "wav_files" / "ruido blanco.wav").is_file())


if __name__ == "__main__":
    unittest.main()
