"""Tests for editor.py (crop maths, master search, export) and the /api/edit-* endpoints."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import editor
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


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestEditApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        for sub in ("recordings", "wav_files", "sm_content", ".lyrics_sync"):
            (root / sub).mkdir()
        make_recording(root / "recordings" / "take 1.mp4", seconds=3)
        (root / "recordings" / "notes.txt").write_text("x")
        patches = [
            mock.patch.object(lyrics_sync_ui, "PROJECT_ROOT", root),
            mock.patch.object(lyrics_sync_ui, "VIDEO_DIR", root / "sm_content"),
            mock.patch.object(lyrics_sync_ui, "AUDIO_DIR", root / "wav_files"),
            mock.patch.object(lyrics_sync_ui, "CONFIG_DIR", root / ".lyrics_sync"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)
        self.root = root
        self.client = TestClient(lyrics_sync_ui.app)

    def test_sources_list_only_videos_and_are_playable(self):
        d = self.client.get("/api/edit-sources").json()
        self.assertEqual([s["name"] for s in d["sources"]], ["take 1.mp4"])
        self.assertTrue(d["sources"][0]["playable"])
        self.assertEqual(self.client.get(d["sources"][0]["url"]).status_code, 200)

    def test_paths_outside_recordings_are_refused(self):
        (self.root / "sm_content" / "x.mp4").write_bytes(b"x")
        for bad in ("sm_content/x.mp4", "../etc/passwd", "recordings/notes.txt", "recordings/none.mp4"):
            r = self.client.post("/api/edit-frame", json={"path": bad, "t": 0})
            self.assertIn(r.status_code, (400, 404), bad)

    def test_frame_and_settings_roundtrip(self):
        r = self.client.post("/api/edit-frame", json={"path": "recordings/take 1.mp4", "t": 1, "zoom": 2})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\xff\xd8"))
        self.assertGreater(float(r.headers["X-Upscale"]), 2.0)
        s = {"start": 0.5, "end": 2.0, "zoom": 1.5}
        self.assertEqual(self.client.put("/api/edit-settings",
                                         json={"path": "recordings/take 1.mp4", "settings": s}).status_code, 200)
        got = self.client.get("/api/edit-sources").json()["sources"][0]["settings"]
        self.assertEqual(got, s)

    def test_export_job_writes_into_edits_atomically(self):
        r = self.client.post("/api/edit-export", json={
            "path": "recordings/take 1.mp4", "name": "my edit", "settings": {"start": 0, "end": 2}})
        self.assertEqual(r.status_code, 200)
        import time
        for _ in range(200):
            job = self.client.get(f"/api/jobs/{r.json()['job_id']}").json()
            if job["status"] in ("completed", "failed"):
                break
            time.sleep(0.1)
        self.assertEqual(job["status"], "completed", job.get("message"))
        out = self.root / "sm_content" / "edits" / "my edit.mp4"
        self.assertTrue(out.is_file())
        self.assertEqual(list(out.parent.glob("*.part.*")), [])
        self.assertEqual(self.client.get(job["output_url"]).status_code, 200)
        got = editor.probe(out)
        self.assertEqual((got["width"], got["height"]), (1080, 1920))


if __name__ == "__main__":
    unittest.main()
