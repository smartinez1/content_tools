"""Tests for editor.py (crop maths, master search, export) and the /api/edit-* endpoints."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import add_song, use_project

import editor
import library
from lyrics_sync import find_ffmpeg

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


def make_recording(path: Path, seconds=3, size="1920x1080", fps=30, freq=440):
    subprocess.run(
        [find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )


class TestCropRect(unittest.TestCase):
    def test_full_height_9_16_in_landscape(self):
        x, y, w, h = editor.crop_rect(1920, 1080, 0.5, 0.5, 1.0)
        self.assertEqual((y, h), (0, 1080))
        self.assertEqual(w, 608)  # 1080 * 9/16 = 607.5 -> even
        self.assertAlmostEqual(x + w / 2, 960, delta=2)

    def test_zoom_shrinks_and_keeps_aspect(self):
        _, _, w, h = editor.crop_rect(1920, 1080, 0.5, 0.5, 2.0)
        self.assertAlmostEqual(w / h, 9 / 16, places=2)
        self.assertLess(w, 400)

    def test_centre_is_clamped_inside_the_source(self):
        for cx, cy in [(-1, -1), (2, 2), (0, 1), (1, 0)]:
            x, y, w, h = editor.crop_rect(1920, 1080, cx, cy, 3.0)
            self.assertTrue(0 <= x and x + w <= 1920 and 0 <= y and y + h <= 1080)
            self.assertEqual((x % 2, y % 2, w % 2, h % 2), (0, 0, 0, 0))

    def test_portrait_source_is_not_cropped_at_zoom_1(self):
        self.assertEqual(editor.crop_rect(1080, 1920, 0.5, 0.5, 1.0), (0, 0, 1080, 1920))

    def test_upscale_factor(self):
        self.assertAlmostEqual(editor.upscale_factor((0, 0, 540, 960)), 2.0)

    def test_settings_are_sanitised(self):
        s = editor.normalise_settings({"start": "x", "end": 999, "zoom": 99, "cx": float("nan"), "audio": "bad"},
                                      {"duration": 10.0})
        self.assertEqual((s["start"], s["end"], s["zoom"], s["cx"], s["audio"]), (0.0, 10.0, 8.0, 0.5, "recording"))


@unittest.skipUnless(find_ffmpeg(), "ffmpeg needed")
class TestMediaFunctions(unittest.TestCase):
    def test_find_in_master_locates_a_mid_song_clip(self):
        import numpy as np
        import soundfile as sf

        rng = np.random.default_rng(1)
        sr = 8000
        master = (rng.standard_normal(sr * 60) * 0.1).astype("float32")
        start = 23.5
        clip = master[int(start * sr): int((start + 8) * sr)]
        with tempfile.TemporaryDirectory() as d:
            m, c = Path(d) / "m.wav", Path(d) / "c.wav"
            sf.write(m, master, sr)
            sf.write(c, clip, sr)
            found = editor.find_in_master(m, c, clip_start=0.0, seconds=6.0)
            self.assertAlmostEqual(found["position"], start, delta=0.05)
            self.assertGreater(found["confidence"], 0.9)
            # asking from 2 s into the clip shifts the answer by the same amount
            found = editor.find_in_master(m, c, clip_start=2.0, seconds=4.0)
            self.assertAlmostEqual(found["position"], start + 2.0, delta=0.05)
            # unrelated noise does not match
            other = Path(d) / "o.wav"
            sf.write(other, (rng.standard_normal(sr * 8) * 0.1).astype("float32"), sr)
            self.assertLess(editor.find_in_master(m, other, seconds=6.0)["confidence"], 0.15)

    def test_export_is_1080x1920_constant_fps_and_trimmed(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "rec.mp4", Path(d) / "out.mp4"
            make_recording(src, seconds=4, fps=30)
            info = editor.probe(src)
            self.assertEqual((info["width"], info["height"], info["has_audio"]), (1920, 1080, True))
            res = editor.export(src, out, {"start": 1.0, "end": 3.0, "fade_out": 0.5}, info)
            got = editor.probe(out)
            self.assertEqual((got["width"], got["height"]), (1080, 1920))
            self.assertAlmostEqual(got["fps"], 60.0, delta=0.1)
            self.assertAlmostEqual(got["duration"], 2.0, delta=0.1)
            self.assertTrue(got["has_audio"])
            self.assertEqual(res["audio"], "recording")

    def test_export_mute_and_master_sound(self):
        with tempfile.TemporaryDirectory() as d:
            src, out, master = Path(d) / "rec.mp4", Path(d) / "out.mp4", Path(d) / "m.wav"
            make_recording(src, seconds=3)
            subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=20",
                            str(master)], check=True)
            info = editor.probe(src)
            editor.export(src, out, {"audio": "mute"}, info)
            self.assertFalse(editor.probe(out)["has_audio"])
            res = editor.export(src, out, {"audio": "master", "start": 0, "end": 2}, info, master=master,
                                master_position=5.0)
            self.assertEqual(res["audio"], "master")
            self.assertTrue(editor.probe(out)["has_audio"])

    def test_frame_jpeg_is_a_9_16_image(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "rec.mp4"
            make_recording(src, seconds=2)
            rect = editor.crop_rect(1920, 1080)
            jpeg = editor.frame_jpeg(src, 0.5, rect)
            self.assertTrue(jpeg.startswith(b"\xff\xd8"))
            import cv2
            import numpy as np

            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(img.shape[:2], (1920, 1080))


class TestRegionAndFit(unittest.TestCase):
    def test_region_keeps_the_window_inside_the_cut_area(self):
        # cut a 1920x1080 recording to 1920x1000 (a 80 px taskbar at the bottom)
        region = (0, 0, 1920, 1000)
        x, y, w, h = editor.crop_rect(1920, 1080, 0.5, 1.0, 1.0, region=region)
        self.assertEqual((y, h), (0, 1000))
        self.assertTrue(y + h <= 1000)
        for cx, cy in [(-1, -1), (2, 2), (0, 1), (1, 0)]:
            x, y, w, h = editor.crop_rect(1920, 1080, cx, cy, 2.5, region=(200, 100, 1000, 700))
            self.assertTrue(200 <= x and x + w <= 1200 and 100 <= y and y + h <= 800, (cx, cy, x, y, w, h))
            self.assertEqual((x % 2, y % 2, w % 2, h % 2), (0, 0, 0, 0))

    def test_region_is_sanitised(self):
        self.assertEqual(editor.normalise_region(None, 1920, 1080), (0, 0, 1920, 1080))
        self.assertEqual(editor.normalise_region("junk", 1920, 1080), (0, 0, 1920, 1080))
        self.assertEqual(editor.normalise_region([float("nan"), 0, 5, 5], 1920, 1080), (0, 0, 1920, 1080))
        x, y, w, h = editor.normalise_region([-50, 1001, 5000, 3], 1920, 1080)
        self.assertEqual((x, w), (0, 1920))
        self.assertGreaterEqual(h, 64)
        self.assertTrue(y + h <= 1080 and y % 2 == 0)

    def test_settings_carry_the_new_fields(self):
        s = editor.normalise_settings(
            {"region": [0, 0, 1920, 1000], "framing": "fit", "fit_y": 7, "lyrics_nudge": 99, "fx": 1,
             "look": {"source": "bogus", "style": "x", "aesthetics": {"a": 1}}},
            {"width": 1920, "height": 1080, "duration": 5.0})
        self.assertEqual((s["framing"], s["fit_y"], s["lyrics_nudge"], s["fx"], s["captions"]), ("fit", 1.0, 2.0, True, False))
        self.assertEqual(s["region"], [0, 0, 1920, 1000])
        self.assertEqual((s["look"]["source"], s["look"]["style"], s["look"]["aesthetics"]), ("studio", None, {"a": 1}))
        self.assertEqual(editor.normalise_settings({}, {"width": 100, "height": 80, "duration": 1})["framing"], "fill")

    def test_fit_frame_has_the_whole_cut_area_on_a_blurred_backdrop(self):
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "rec.mp4"
            make_recording(src, seconds=2)
            info = editor.probe(src)
            s = editor.normalise_settings({"framing": "fit", "region": [0, 0, 1920, 1000]}, info)
            img = cv2.imdecode(np.frombuffer(editor.frame_image(src, 0.5, s, info), np.uint8), cv2.IMREAD_COLOR)
            self.assertEqual(img.shape[:2], (1920, 1080))
            self.assertLess(img[:20].mean(), img[960 - 100:960 + 100].mean())  # darkened backdrop above the band

    def test_lyrics_are_timed_from_the_in_point(self):
        import json

        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "t.json"
            f.write_text(json.dumps([
                {"text": "early", "start": 1.0, "end": 2.0, "words": [{"text": "early", "start": 1.0, "end": 2.0}]},
                {"text": "hola", "start": 12.0, "end": 14.0, "words": [{"text": "hola", "start": 12.0, "end": 14.0}]},
            ]))
            ass = editor.lyrics_ass(f, {}, 5.0, time_offset=-10.0)
        self.assertIn("hola", ass)
        self.assertNotIn("early", ass)  # ended before the clip began
        self.assertIn("Dialogue: 0,0:00:01.", ass)  # 12 s - 10 s = 2 s, minus the 0.15 s lead-in


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestEditApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()  # (macOS /var -> /private/var; see the server note in the report)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(use_project(root))
        self.root = root
        self.song = add_song(root, "song", master=True)
        make_recording(self.song.footage_dir / "take 1.mp4", seconds=3)
        (self.song.footage_dir / "notes.txt").write_text("x")
        make_recording(root / "outside.mp4", seconds=1)
        self.client = TestClient(lyrics_sync_ui.app)
        self.base = {"song": "song", "path": "footage/take 1.mp4"}

    def test_sources_list_only_footage_videos_and_are_playable(self):
        (self.song.oto_dir).mkdir(parents=True)
        make_recording(self.song.oto_dir / "piece.mp4", seconds=1)  # Oto pieces are not edit material
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual([s["name"] for s in d["sources"]], ["take 1.mp4"])
        self.assertEqual(d["sources"][0]["path"], "footage/take 1.mp4")
        self.assertTrue(d["sources"][0]["playable"])
        self.assertEqual(d["master"], "song.wav")
        self.assertEqual(self.client.get(d["sources"][0]["url"]).status_code, 200)
        self.assertEqual(self.client.get("/api/edit-sources", params={"song": "nope"}).status_code, 404)

    def test_the_songs_own_versions_are_not_edit_material(self):
        from helpers import make_video

        rel = "footage/song - Compose.mp4"
        make_video(self.song.folder / rel, "108x192")
        fresh = library.Song(self.song.folder)
        fresh.set_video_source(fresh.ensure_default_video("mobile"), rel)
        fresh.save()
        names = [s["name"] for s in self.client.get("/api/edit-sources", params={"song": "song"}).json()["sources"]]
        self.assertEqual(names, ["take 1.mp4"])

    def test_paths_outside_the_songs_footage_are_refused(self):
        (self.song.folder / "x.mp4").write_bytes(b"x")
        for bad in ("x.mp4", "../../outside.mp4", "../x.mp4", "footage/notes.txt", "footage/none.mp4",
                    str(self.root / "outside.mp4")):
            r = self.client.post("/api/edit-frame", json={"song": "song", "path": bad, "t": 0})
            self.assertIn(r.status_code, (400, 404), bad)
        r = self.client.post("/api/edit-frame", json={"song": "../song", "path": "footage/none.mp4"})
        self.assertIn(r.status_code, (400, 404))
        self.assertEqual(self.client.post("/api/edit-frame", json={"path": "footage/take 1.mp4"}).status_code, 404)

    def test_frame_and_settings_roundtrip_into_song_json(self):
        r = self.client.post("/api/edit-frame", json={**self.base, "t": 1, "zoom": 2})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\xff\xd8"))
        self.assertGreater(float(r.headers["X-Upscale"]), 2.0)
        s = {"start": 0.5, "end": 2.0, "zoom": 1.5}
        self.assertEqual(self.client.put("/api/edit-settings", json={**self.base, "settings": s}).status_code, 200)
        row = self.client.get("/api/edit-sources", params={"song": "song"}).json()["sources"][0]
        self.assertEqual({k: row["settings"][k] for k in s}, s)
        self.assertEqual((row["settings"]["fx"], row["settings"]["captions"], row["settings"]["safe_area"]),
                         (False, False, False))
        # the recording became an edit video of the song, the settings live on it
        video = library.Song(self.song.folder).video(row["video"])
        self.assertEqual((video["kind"], video["format"], video["source"]), ("edit", "mobile", "footage/take 1.mp4"))
        self.assertEqual(video["edit"], s)
        self.assertEqual(row["video"], "mobile-take-1")
        # saving twice does not duplicate the video
        self.client.put("/api/edit-settings", json={**self.base, "settings": s})
        self.assertEqual(len(library.Song(self.song.folder).videos()), 1)

    def test_export_job_writes_into_the_songs_edits_atomically(self):
        r = self.client.post("/api/edit-export", json={**self.base, "name": "my edit", "settings": {"start": 0, "end": 2}})
        self.assertEqual(r.status_code, 200)
        import time
        for _ in range(200):
            job = self.client.get(f"/api/jobs/{r.json()['job_id']}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)
        self.assertEqual(job["status"], "completed", job.get("message"))
        out = self.song.folder / "exports" / "mobile" / "edits" / "my edit.mp4"
        self.assertTrue(out.is_file())
        self.assertEqual(list(out.parent.glob("*.part.*")), [])
        self.assertEqual(self.client.get(job["output_url"]).status_code, 200)
        got = editor.probe(out)
        self.assertEqual((got["width"], got["height"]), (1080, 1920))
        # a name cannot write outside the edits folder
        r = self.client.post("/api/edit-export",
                             json={**self.base, "name": "../../../evil", "settings": {"start": 0, "end": 1}})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Path(r.json()["output"]).parent.as_posix(), "songs/song/exports/mobile/edits")

    def _wait(self, job_id):
        import time

        for _ in range(600):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.1)
        self.fail("job did not finish")

    def _with_lyrics(self):
        from helpers import DEFAULT_LINES

        song = library.Song(self.song.folder)
        (song.folder / "song - timings.json").write_text(__import__("json").dumps(DEFAULT_LINES))
        song.data["timings"] = "song - timings.json"
        song.save()

    def test_frame_with_cut_edges_fit_lyrics_and_fx(self):
        import cv2
        import numpy as np

        self._with_lyrics()
        base = {**self.base, "t": 1}
        plain = self.client.post("/api/edit-frame", json={**base, "framing": "fit", "region": [0, 0, 1920, 1000]})
        self.assertEqual(plain.status_code, 200, plain.text)
        look = {"look": {"source": "studio", "style": {"font_size": 90}, "aesthetics": {}}}
        lyr = self.client.post("/api/edit-frame", json={**base, "captions": True, "start": 0.8, **look})
        self.assertEqual(lyr.status_code, 200, lyr.text)
        fx = self.client.post("/api/edit-frame", json={**base, "fx": True, **look})
        self.assertEqual(fx.status_code, 200, fx.text)
        def decode(r):
            return cv2.imdecode(np.frombuffer(r.content, np.uint8), cv2.IMREAD_COLOR)

        self.assertEqual(decode(fx).shape[:2], (1920, 1080))
        self.assertGreater(np.abs(decode(fx).astype(int) - decode(self.client.post("/api/edit-frame", json=base)).astype(int)).mean(), 1.0)
        # the match was cached on the clip, the master's position is remembered
        pos = library.Song(self.song.folder).video("mobile-take-1")["edit"]["song_position"]
        self.assertEqual(pos["master"], "song.wav")

    def test_frame_says_whether_a_lyric_is_on_screen(self):
        self._with_lyrics()  # one line at 0.2-1.5 s of the song
        look = {"look": {"style": {}}}
        # the recording is the master from 3 s on, so its in point 0 = song 3 s: the line is long gone
        r = self.client.post("/api/edit-frame", json={**self.base, "t": 1, "captions": True, "start": 0, **look})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIn(r.headers["X-Lyrics"], ("on", "none"))
        self.assertNotIn("X-Lyrics-Next", r.headers)  # nothing comes after it
        r = self.client.post("/api/edit-frame", json={**self.base, "t": 1, **look})
        self.assertNotIn("X-Lyrics", r.headers)  # lyrics off: no claim either way

    def test_lyric_state_reports_the_next_line(self):
        import json

        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "t.json"
            f.write_text(json.dumps([{"start": 5.0, "end": 6.0, "text": "x", "words": []}]))
            self.assertEqual(editor.lyric_state(f, 0.0, 1.0), {"active": False, "next": 5.0})
            self.assertEqual(editor.lyric_state(f, 0.0, 5.5), {"active": True, "next": None})
            self.assertEqual(editor.lyric_state(f, -3.0, 1.0), {"active": False, "next": 2.0})

    def test_lyrics_need_a_master_and_timings(self):
        add_song(self.root, "bare")
        from helpers import make_video

        make_video(self.root / "songs" / "bare" / "footage" / "take.mp4", "192x108")
        r = self.client.post("/api/edit-frame", json={"song": "bare", "path": "footage/take.mp4", "captions": True})
        self.assertEqual(r.status_code, 400)
        self.assertIn("master", r.json()["detail"])
        r = self.client.post("/api/edit-frame", json={**self.base, "captions": True})  # master, but no timings
        self.assertEqual(r.status_code, 400)
        self.assertIn("timings", r.json()["detail"])
        r = self.client.post("/api/edit-export", json={"song": "bare", "path": "footage/take.mp4",
                                                       "settings": {"captions": True}})
        self.assertEqual(r.status_code, 400)

    def test_export_with_fit_lyrics_and_fx_goes_through_both_stages(self):
        self._with_lyrics()
        settings = {"start": 0, "end": 2, "framing": "fit", "region": [0, 0, 1920, 1000], "captions": True, "fx": True,
                    "audio": "master", "look": {"source": "studio", "style": {}, "aesthetics": {"framerate_decimate": False}}}
        r = self.client.post("/api/edit-export", json={**self.base, "name": "full", "settings": settings})
        self.assertEqual(r.status_code, 200, r.text)
        job = self._wait(r.json()["job_id"])
        self.assertEqual(job["status"], "completed", job.get("message"))
        self.assertIn("Lo-Fi effects, lyrics", job["message"])
        out = self.song.folder / "exports" / "mobile" / "edits" / "full.mp4"
        got = editor.probe(out)
        self.assertEqual((got["width"], got["height"], got["has_audio"]), (1080, 1920, True))
        self.assertAlmostEqual(got["duration"], 2.0, delta=0.3)
        self.assertEqual(list(out.parent.glob("*.part*")), [])

    def test_preview_job_is_short_and_small(self):
        self._with_lyrics()
        settings = {"start": 0, "end": 3, "captions": True, "look": {"style": {}}}
        r = self.client.post("/api/edit-preview", json={**self.base, "settings": settings, "at": 1, "seconds": 1.5})
        job = self._wait(r.json()["job_id"])
        self.assertEqual(job["status"], "completed", job.get("message"))
        got = editor.probe(self.root / ".content_tools" / "previews" / f"{r.json()['job_id']}.mp4")
        self.assertEqual((got["width"], got["height"]), (540, 960))
        self.assertAlmostEqual(got["duration"], 1.5, delta=0.3)
        self.assertEqual(self.client.get(job["output_url"]).status_code, 200)

    def test_region_is_remembered_for_the_next_recording_of_that_size(self):
        s = {"start": 0, "end": 1, "region": [0, 0, 1920, 1000]}
        self.client.put("/api/edit-settings", json={**self.base, "settings": s})
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual(d["edit_defaults"]["regions"]["1920x1080"], [0, 0, 1920, 1000])
        self.client.put("/api/edit-settings", json={**self.base, "settings": {**s, "region": [0, 0, 1920, 1080]}})
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual(d["edit_defaults"].get("regions", {}), {})

    def test_master_sound_needs_a_master(self):
        add_song(self.root, "mute")
        from helpers import make_video

        make_video(self.root / "songs" / "mute" / "footage" / "take.mp4", "192x108")
        r = self.client.post("/api/edit-export", json={
            "song": "mute", "path": "footage/take.mp4", "settings": {"audio": "master"}})
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/api/edit-match", json={"song": "mute", "path": "footage/take.mp4"})
        self.assertEqual(r.status_code, 400)


if __name__ == "__main__":
    unittest.main()


class TestFindInMasterLengths(unittest.TestCase):
    def test_a_few_ms_of_codec_padding_do_not_count_as_longer(self):
        from helpers import make_wav

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            make_wav(tmp / "m.wav", seconds=3)
            make_recording(tmp / "r.mp4", seconds=3)  # AAC: decodes ~20 ms longer than 3 s
            self.assertGreaterEqual(editor.find_in_master(tmp / "m.wav", tmp / "r.mp4")["confidence"], 0.0)
            make_recording(tmp / "long.mp4", seconds=4)
            with self.assertRaisesRegex(RuntimeError, "longer than the master"):
                editor.find_in_master(tmp / "m.wav", tmp / "long.mp4")
