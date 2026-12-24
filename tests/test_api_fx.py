"""API tests for the FX knob schema, style+FX presets and the single-frame FX preview."""

import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import add_song, use_project

try:
    import cv2
    import numpy as np
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
    from video_fx import AestheticConfig
except Exception:  # fastapi/httpx or heavy deps not installed
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestAlignValidation(unittest.TestCase):
    def test_missing_audio_is_reported_up_front_and_precisely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_song(root, "song", lyrics="[Verse]\nhola\n")
            stop = use_project(root)
            try:
                res = TestClient(lyrics_sync_ui.app).post("/api/align", json={"song_name": "song"})
            finally:
                stop()
        self.assertEqual(res.status_code, 422)
        detail = res.json()["detail"]
        self.assertIn("no audio to listen to", detail)
        self.assertNotIn("no lyrics yet", detail)


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestAlignWithoutLyrics(unittest.TestCase):
    """Lyrics are optional: with them Whisper aligns that text, without them it listens and writes them."""

    def _run(self, root, **body):
        client = TestClient(lyrics_sync_ui.app)
        res = client.post("/api/align", json={"song_name": "song", **body})
        self.assertEqual(res.status_code, 200, res.text)
        job = lyrics_sync_ui.jobs[res.json()["job_id"]]
        for _ in range(100):
            if job.status in ("completed", "failed"):
                break
            time.sleep(0.05)
        return job

    def test_a_song_without_lyrics_is_transcribed_and_the_lyrics_are_kept(self):
        heard = [{"text": "hola mundo", "start": 1.0, "end": 2.0, "words": [
            {"text": "hola", "start": 1.0, "end": 1.4}, {"text": "mundo", "start": 1.5, "end": 2.0}]}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            song = add_song(root, "song", master=True, compose={"mobile": "108x192"})
            stop = use_project(root)
            try:
                with mock.patch.object(lyrics_sync_ui, "transcribe_lyrics", return_value=heard) as heard_it, \
                        mock.patch.object(lyrics_sync_ui, "align_lyrics") as aligned:
                    job = self._run(root, language="ja")
                self.assertEqual(job.status, "completed", job.error)
                aligned.assert_not_called()
                self.assertEqual(heard_it.call_args.kwargs["language"], "ja")
                saved = lyrics_sync_ui.song_or_404("song")
                self.assertEqual(json.loads(saved.timings_path.read_text(encoding="utf-8"))[0]["text"], "hola mundo")
                self.assertEqual(saved.lyrics.read_text(encoding="utf-8"), "hola mundo\n")
            finally:
                stop()
        self.assertTrue(song)

    def test_a_song_with_lyrics_is_aligned_to_exactly_that_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_song(root, "song", lyrics="just a line\n", master=True, compose={"mobile": "108x192"})
            stop = use_project(root)
            try:
                with mock.patch.object(lyrics_sync_ui, "transcribe_lyrics") as heard_it, \
                        mock.patch.object(lyrics_sync_ui, "align_lyrics", return_value=[{"text": "just a line", "start": 0, "end": 1, "words": []}]) as aligned:
                    job = self._run(root)
                self.assertEqual(job.status, "completed", job.error)
                heard_it.assert_not_called()
                self.assertEqual(aligned.call_args.args[1], ["just a line"])
                self.assertEqual(aligned.call_args.kwargs["language"], "es")  # nothing chosen: Spanish
                # the language chosen for the song (Songs tab) is what Whisper is told
                client = TestClient(lyrics_sync_ui.app)
                self.assertEqual(client.get("/api/library/songs/song").json()["language"], "es")
                self.assertEqual(client.patch("/api/library/songs/song", json={"language": "ja"}).json()["language"], "ja")
                self.assertEqual(client.patch("/api/library/songs/song", json={"language": "xx1"}).status_code, 400)
                with mock.patch.object(lyrics_sync_ui, "align_lyrics", return_value=[{"text": "x", "start": 0, "end": 1, "words": []}]) as again:
                    self.assertEqual(self._run(root).status, "completed")
                self.assertEqual(again.call_args.kwargs["language"], "ja")
            finally:
                stop()


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestAlignOnVocals(unittest.TestCase):
    """An optional vocals-only file: Whisper listens to it instead of the video's sound."""

    def test_vocals_are_uploaded_used_for_alignment_and_the_timings_follow_the_video(self):
        line = {"text": "hola", "start": 10.0, "end": 11.0, "words": [{"text": "hola", "start": 10.0, "end": 11.0}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_song(root, "song", lyrics="hola\n", master=True, compose={"mobile": "108x192"})
            stop = use_project(root)
            try:
                client = TestClient(lyrics_sync_ui.app)
                self.assertIsNone(client.get("/api/library/songs/song").json()["vocals_file"])
                res = client.put("/api/library/songs/song/upload", params={"role": "vocals", "filename": "any name.wav"},
                                 content=(root / "songs" / "song" / "song.wav").read_bytes())
                self.assertEqual(res.status_code, 200, res.text)
                detail = res.json()
                self.assertEqual(detail["vocals_file"]["name"], "song - vocals.wav")
                self.assertTrue(detail["vocals"])
                self.assertIsNone(detail["vocals_note"])  # same length as the master
                self.assertEqual(client.put("/api/library/songs/song/upload", params={"role": "vocals", "filename": "x.mp4"},
                                            content=b"x").status_code, 400)
                with mock.patch.object(lyrics_sync_ui, "align_lyrics", return_value=[line]) as aligned, \
                        mock.patch.object(lyrics_sync_ui.routes_edit, "_master_lag", return_value=0.5):
                    res = client.post("/api/align", json={"song_name": "song"})
                    job = lyrics_sync_ui.jobs[res.json()["job_id"]]
                    for _ in range(100):
                        if job.status in ("completed", "failed"):
                            break
                        time.sleep(0.05)
                self.assertEqual(job.status, "completed", job.error)
                self.assertEqual(Path(aligned.call_args.args[0]).name, "song - vocals.wav")
                saved = json.loads(lyrics_sync_ui.song_or_404("song").timings_path.read_text(encoding="utf-8"))
                self.assertEqual(saved[0]["start"], 9.5)  # master time 10.0 is 9.5 s into the video
                # removing the file sends Whisper back to the full mix
                client.delete("/api/library/songs/song/files", params={"path": "song - vocals.wav"})
                self.assertIsNone(client.get("/api/library/songs/song").json()["vocals_file"])
            finally:
                stop()

    def test_alignment_needs_audio_not_a_video(self):
        line = {"text": "hola", "start": 10.0, "end": 11.0, "words": [{"text": "hola", "start": 10.0, "end": 11.0}]}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            add_song(root, "bare", lyrics="hola\n")          # no master, no video, no vocals
            add_song(root, "song", lyrics="hola\n", master=True)  # a master but no video
            stop = use_project(root)
            try:
                client = TestClient(lyrics_sync_ui.app)
                res = client.post("/api/align", json={"song_name": "bare"})
                self.assertEqual(res.status_code, 422)
                self.assertIn("no audio", res.json()["detail"])
                client.put("/api/library/songs/song/upload", params={"role": "vocals", "filename": "v.wav"},
                           content=(root / "songs" / "song" / "song.wav").read_bytes())
                for turn in range(2):  # the vocals alone, then the master alone
                    with mock.patch.object(lyrics_sync_ui, "align_lyrics", return_value=[line]) as aligned:
                        res = client.post("/api/align", json={"song_name": "song"})
                        self.assertEqual(res.status_code, 200, res.text)
                        job = lyrics_sync_ui.jobs[res.json()["job_id"]]
                        for _ in range(100):
                            if job.status in ("completed", "failed"):
                                break
                            time.sleep(0.05)
                    self.assertEqual(job.status, "completed", job.error)
                    saved = json.loads(lyrics_sync_ui.song_or_404("song").timings_path.read_text(encoding="utf-8"))
                    self.assertEqual(saved[0]["start"], 10.0)  # no video, so nothing to shift onto
                    self.assertEqual(Path(aligned.call_args.args[0]).name, "song - vocals.wav" if turn == 0 else "song.wav")
                    client.delete("/api/library/songs/song/files", params={"path": "song - vocals.wav"})
            finally:
                stop()

    def test_vocals_that_do_not_match_the_master_length_are_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            song = add_song(root, "song", master=True)
            stop = use_project(root)
            try:
                import routes_library
                with mock.patch.object(routes_library, "_length_of", side_effect=lambda p: 200.0 if "vocals" in p.name else 60.0):
                    (song.folder / "song - vocals.wav").write_bytes(b"x")
                    song.data["vocals"] = "song - vocals.wav"
                    song.save()
                    note = TestClient(lyrics_sync_ui.app).get("/api/library/songs/song").json()["vocals_note"]
                self.assertIn("200.0 s", note)
            finally:
                stop()


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestAestheticsSchema(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(lyrics_sync_ui.app)

    def test_schema_describes_every_field(self):
        data = self.client.get("/api/aesthetics").json()
        self.assertEqual(data["defaults"], AestheticConfig().to_dict())
        group_ids = {g["id"] for g in data["groups"]}
        self.assertTrue(group_ids >= {"wash", "zoom", "fog", "chroma", "glitch", "scanlines", "noise", "fps", "audio"})
        for name, spec in data["fields"].items():
            self.assertIn(spec["group"], group_ids, name)
            self.assertLess(spec["min"], spec["max"], name)
            self.assertTrue(spec["min"] <= spec["default"] <= spec["max"], name)
        # every group toggle is a real boolean field
        for group in data["groups"]:
            if group["toggle"]:
                self.assertIsInstance(data["defaults"][group["toggle"]], bool)


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestPresets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(use_project(self.root))
        self.presets = self.root / ".content_tools" / "presets.json"
        self.client = TestClient(lyrics_sync_ui.app)

    def test_defaults_include_style_presets_and_fx_looks(self):
        presets = self.client.get("/api/presets").json()
        self.assertIn("Narrow Blocky Column", presets)
        self.assertIsNone(presets["Narrow Blocky Column"]["aesthetics"])
        look = presets["FX · Heavy Lo-Fi"]
        self.assertIsNone(look["style"])
        self.assertEqual(look["aesthetics"]["target_fps"], 12)

    def test_save_style_and_fx_round_trip(self):
        body = {"style": {"font_size": 51}, "aesthetics": {"zoom_amount": 0.05, "ca_shift_px": 99}}
        self.assertEqual(self.client.post("/api/presets/mine", json=body).status_code, 200)
        saved = self.client.get("/api/presets").json()["mine"]
        self.assertEqual(saved["style"]["font_size"], 51)
        self.assertEqual(saved["aesthetics"]["zoom_amount"], 0.05)
        self.assertEqual(saved["aesthetics"]["ca_shift_px"], 12)  # clamped to the schema range

    def test_legacy_flat_preset_file_still_loads_as_style_only(self):
        path = self.presets
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"old": {"font_size": 40, "bold": False}}), encoding="utf-8")
        old = self.client.get("/api/presets").json()["old"]
        self.assertEqual(old["style"]["font_size"], 40)
        self.assertIsNone(old["aesthetics"])

    def test_builtins_are_flagged_and_protected(self):
        presets = self.client.get("/api/presets").json()
        self.assertTrue(presets["Narrow Blocky Column"]["builtin"])
        self.assertTrue(presets["FX · Subtle"]["builtin"])
        body = {"style": {"font_size": 50}}
        self.assertEqual(self.client.post("/api/presets/FX · Subtle", json=body).status_code, 400)
        self.assertEqual(self.client.delete("/api/presets/Narrow Blocky Column").status_code, 400)
        self.assertEqual(self.client.post("/api/presets/mine", json=body).status_code, 200)
        self.assertFalse(self.client.get("/api/presets").json()["mine"]["builtin"])
        self.assertEqual(
            self.client.post("/api/presets/mine/rename", json={"new_name": "FX · Subtle"}).status_code, 400
        )
        # only user presets are written to disk
        stored = json.loads(self.presets.read_text(encoding="utf-8"))
        self.assertEqual(list(stored), ["mine"])

    def test_old_file_copies_of_builtins_are_ignored(self):
        path = self.presets
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({
            "Narrow Blocky Column": {"style": {"font_size": 99}, "aesthetics": None},
            "keep": {"style": {"font_size": 41}, "aesthetics": None},
        }), encoding="utf-8")
        presets = self.client.get("/api/presets").json()
        self.assertNotEqual(presets["Narrow Blocky Column"]["style"]["font_size"], 99)
        self.assertEqual(presets["keep"]["style"]["font_size"], 41)

    def test_overwrite_delete_and_rename(self):
        post = lambda name, size: self.client.post(f"/api/presets/{name}", json={"style": {"font_size": size}})  # noqa: E731
        post("a", 40)
        post("b", 42)
        post("a", 55)  # overwrite keeps one entry
        user = {n: p for n, p in self.client.get("/api/presets").json().items() if not p["builtin"]}
        self.assertEqual(list(user), ["a", "b"])
        self.assertEqual(user["a"]["style"]["font_size"], 55)

        res = self.client.post("/api/presets/a/rename", json={"new_name": "  renamed "})
        self.assertEqual(res.status_code, 200, res.text)
        names = [n for n, p in res.json()["presets"].items() if not p["builtin"]]
        self.assertEqual(names, ["renamed", "b"])  # order kept
        self.assertEqual(res.json()["presets"]["renamed"]["style"]["font_size"], 55)
        self.assertEqual(self.client.post("/api/presets/renamed/rename", json={"new_name": "b"}).status_code, 409)
        self.assertEqual(self.client.post("/api/presets/ghost/rename", json={"new_name": "x"}).status_code, 404)
        self.assertEqual(self.client.post("/api/presets/b/rename", json={"new_name": "  "}).status_code, 400)

        self.assertEqual(self.client.delete("/api/presets/renamed").status_code, 200)
        self.assertEqual(self.client.delete("/api/presets/renamed").status_code, 404)
        self.assertNotIn("renamed", self.client.get("/api/presets").json())

    def test_blank_or_huge_names_rejected(self):
        self.assertEqual(self.client.post("/api/presets/%20", json={"style": {}}).status_code, 400)
        self.assertEqual(self.client.post("/api/presets/" + "x" * 81, json={"style": {}}).status_code, 400)

    def test_song_offset_is_saved_per_song_and_clamped(self):
        add_song(self.root, "my song")
        add_song(self.root, "other")
        url = "/api/song-settings/my song"
        self.assertEqual(self.client.get(url).json(), {"time_offset": 0.0})
        self.assertEqual(self.client.put(url, json={"time_offset": 1.234}).json(), {"time_offset": 1.23})
        self.assertEqual(self.client.get(url).json(), {"time_offset": 1.23})
        self.assertEqual(self.client.get("/api/song-settings/other").json(), {"time_offset": 0.0})
        self.assertEqual(self.client.put(url, json={"time_offset": 99}).json(), {"time_offset": 5.0})
        self.assertEqual(self.client.put(url, json={"time_offset": "x"}).status_code, 400)
        self.client.put(url, json={"time_offset": 0})
        self.assertEqual(self.client.get(url).json(), {"time_offset": 0.0})
        self.assertEqual(self.client.get("/api/song-settings/ghost").status_code, 404)

    def test_legacy_flat_body_is_accepted(self):
        self.assertEqual(self.client.post("/api/presets/flat", json={"font_size": 44}).status_code, 200)
        flat = self.client.get("/api/presets").json()["flat"]
        self.assertEqual(flat["style"]["font_size"], 44)


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestFxFrameEndpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        add_song(cls.dir, "song", compose={"mobile": "160x240"})

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.addCleanup(use_project(self.dir))
        self.client = TestClient(lyrics_sync_ui.app)

    def _frame(self, aesthetics):
        res = self.client.post(
            "/api/fx-frame", json={"song_name": "song", "time_sec": 1.0, "aesthetics": aesthetics}
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.headers["content-type"], "image/jpeg")
        img = cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape, (240, 160, 3))
        return img.astype(np.int32)

    def test_returns_a_jpeg_and_knobs_change_it(self):
        on = self._frame({})
        off = self._frame({"enabled": False})
        self.assertGreater(np.abs(on - off).mean(), 1.0)
        # same knobs twice -> identical frame (fixed seed), so slider comparisons are meaningful
        np.testing.assert_array_equal(on, self._frame({}))

    def test_safe_area_shrinks_the_picture_into_the_margins(self):
        res = self.client.post(
            "/api/fx-frame",
            json={
                "song_name": "song", "time_sec": 1.0, "apply_fx": False,
                "safe_area": {"top": 40, "bottom": 80, "sides": 20},
            },
        )
        self.assertEqual(res.status_code, 200, res.text)
        img = cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape, (240, 160, 3))
        plain = self.client.post("/api/fx-frame", json={"song_name": "song", "time_sec": 1.0, "apply_fx": False})
        plain = cv2.imdecode(np.frombuffer(plain.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertGreater(np.abs(img.astype(int) - plain.astype(int)).mean(), 5.0)
        # no safe_area in the request means the full frame (the studio always sends its setting)
        np.testing.assert_array_equal(
            plain,
            cv2.imdecode(
                np.frombuffer(
                    self.client.post(
                        "/api/fx-frame",
                        json={"song_name": "song", "time_sec": 1.0, "apply_fx": False, "safe_area": False},
                    ).content,
                    np.uint8,
                ),
                cv2.IMREAD_COLOR,
            ),
        )

    def test_safe_area_validation_and_defaults_endpoint(self):
        bad = self.client.post(
            "/api/fx-frame", json={"song_name": "song", "time_sec": 1.0, "safe_area": {"top": "abc"}}
        )
        self.assertEqual(bad.status_code, 400)
        d = self.client.get("/api/safe-area").json()
        self.assertEqual(set(d["default"]), {"top", "bottom", "sides"})
        self.assertEqual(set(d["limits"]), {"top", "bottom", "sides"})

    def test_errors(self):
        res = self.client.post("/api/fx-frame", json={"song_name": "nope", "time_sec": 0})
        self.assertEqual(res.status_code, 404)
        res = self.client.post("/api/fx-frame", json={"song_name": "song", "time_sec": "abc"})
        self.assertEqual(res.status_code, 400)

    def test_clip_is_a_small_animation(self):
        from PIL import Image

        res = self.client.post(
            "/api/fx-clip", json={"song_name": "song", "time_sec": 0.5, "duration": 1.0, "aesthetics": {}}
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertIn(res.headers["content-type"], {"image/webp", "image/gif"})
        anim = Image.open(io.BytesIO(res.content))
        self.assertGreaterEqual(anim.n_frames, 8)
        self.assertLessEqual(anim.size[0], 270)
        self.assertLess(len(res.content), 2_000_000)

    def test_clip_errors_name_the_missing_file(self):
        res = self.client.post("/api/fx-clip", json={"song_name": "nope"})
        self.assertEqual(res.status_code, 404)
        self.assertIn("nope", res.json()["detail"])  # the song isn't in the library
        res = self.client.post("/api/fx-clip", json={"song_name": "song", "video": "mobile-nope"})
        self.assertEqual(res.status_code, 404)  # a video id that doesn't exist
        res = self.client.post("/api/fx-clip", json={"song_name": "song", "duration": "x"})
        self.assertEqual(res.status_code, 400)


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestPrunePreviews(unittest.TestCase):
    def test_keeps_newest_and_leaves_foreign_files(self):
        import os

        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            for i in range(8):
                stem = f"{i:010x}"
                for ext in (".mp4", ".ass"):
                    f = folder / f"{stem}{ext}"
                    f.write_bytes(b"x")
                    os.utime(f, (1000 + i, 1000 + i))
            (folder / "my notes.mp4").write_bytes(b"keep me")
            with mock.patch.object(lyrics_sync_ui, "previews_dir", return_value=folder):
                lyrics_sync_ui.prune_previews(keep=3)
            left = sorted(p.name for p in folder.iterdir())
            self.assertIn("my notes.mp4", left)
            kept = [n for n in left if n.endswith(".mp4") and n != "my notes.mp4"]
            self.assertEqual(kept, [f"{i:010x}.mp4" for i in (5, 6, 7)])
            self.assertEqual(sum(n.endswith(".ass") for n in left), 3)  # old .ass files went too


if __name__ == "__main__":
    unittest.main()
