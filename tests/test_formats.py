"""Output formats: mobile 9:16 (sm_content/) and YouTube 16:9 (sm_content/youtube/)."""

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lyrics_sync import (  # noqa: E402
    FORMATS,
    CaptionStyle,
    get_format,
    parse_safe_area,
    safe_area_style,
)
from tests.helpers import DEFAULT_LINES as LINES  # noqa: E402
from tests.helpers import add_song, use_project  # noqa: E402

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:  # fastapi/httpx or heavy deps not installed
    TestClient = None


class TestFormatDefinitions(unittest.TestCase):
    def test_get_format(self):
        self.assertEqual(get_format(None)["id"], "mobile")
        self.assertEqual(get_format("youtube")["ref"], (1920, 1080))
        with self.assertRaises(ValueError):
            get_format("tiktok")

    def test_safe_area_defaults_and_limits_per_format(self):
        self.assertEqual(parse_safe_area(True, "mobile"), FORMATS["mobile"]["safe_area"])
        self.assertEqual(parse_safe_area(True, "youtube"), FORMATS["youtube"]["safe_area"])
        top, bottom, sides, _ = parse_safe_area({"top": 9999, "sides": 9999}, "youtube")
        self.assertEqual((top, sides), (300, 500))
        self.assertEqual(parse_safe_area({"sides": 9999}, "mobile")[2], 250)

    def test_caption_mapping_uses_the_formats_canvas(self):
        # landscape 1920x1080: bottom-anchored caption 80 px above the bottom edge
        sa = (100, 100, 100, 100)  # box 1720x880 -> scale 0.8148, picture 1564x880 centred
        out = safe_area_style(CaptionStyle(margin_v=80), sa, (1920, 1080))
        # text bottom at y=1000 -> 100 + 1000*0.8148 = 914.8 -> margin 1080 - 914.8
        self.assertEqual(out.margin_v, round(1080 - (100 + 1000 * (880 / 1080))))


@unittest.skipIf(TestClient is None, "fastapi test client not available")
class TestFormatApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        add_song(cls.root, "song", lyrics="[Verse]\nhola\n",
                 compose={"mobile": "108x192", "youtube": "192x108"}, timings=LINES)
        add_song(cls.root, "only yt", compose={"youtube": "192x108"}, timings=LINES)
        add_song(cls.root, "only mobile", compose={"mobile": "108x192"}, timings=LINES)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.addCleanup(use_project(self.root))
        self.client = TestClient(lyrics_sync_ui.app)

    def test_formats_endpoint(self):
        data = self.client.get("/api/formats").json()
        self.assertEqual(data["default"], "mobile")
        byid = {f["id"]: f for f in data["formats"]}
        self.assertEqual((byid["mobile"]["ref_w"], byid["mobile"]["ref_h"]), (1080, 1920))
        self.assertEqual((byid["youtube"]["ref_w"], byid["youtube"]["ref_h"]), (1920, 1080))
        self.assertTrue(byid["mobile"]["safe_default_on"])
        self.assertFalse(byid["youtube"]["safe_default_on"])

    def test_songs_are_listed_per_format(self):
        mobile = {s["name"]: s for s in self.client.get("/api/songs").json()["songs"]}
        yt = {s["name"]: s for s in self.client.get("/api/songs?format=youtube").json()["songs"]}
        self.assertIn("song", mobile)
        self.assertIsNone(mobile["only yt"]["video_path"])  # a YouTube-only version does not leak into mobile
        self.assertIsNone(yt["only mobile"]["video_path"])
        self.assertIn("Compose 4K", yt["only yt"]["video_path"])
        self.assertIn("Compose 4K", yt["song"]["video_path"])
        self.assertNotIn("Compose 4K", mobile["song"]["video_path"])
        self.assertTrue(yt["song"]["has_timings"])  # lyric timings are shared between formats
        self.assertEqual(self.client.get("/api/songs?format=tiktok").status_code, 400)

    def test_each_format_streams_its_own_version(self):
        self.assertEqual(self.client.get("/api/video/source/only mobile?format=youtube").status_code, 404)
        self.assertEqual(self.client.get("/api/video/source/only mobile").status_code, 200)
        self.assertEqual(self.client.get("/api/video/source/ghost").status_code, 404)

    def test_editing_endpoints_report_a_missing_version(self):
        res = self.client.post("/api/fx-frame", json={"song_name": "only mobile", "time_sec": 1.0, "format": "youtube"})
        self.assertEqual(res.status_code, 404)  # no YouTube version
        res = self.client.post("/api/fx-clip", json={"song_name": "only mobile", "format": "youtube"})
        self.assertEqual(res.status_code, 404)
        self.assertIn("Songs tab", res.json()["detail"])  # tells where to add it

    def test_source_video_comes_from_the_formats_folder(self):
        self.assertEqual(self.client.get("/api/video/source/only yt").status_code, 404)
        self.assertEqual(self.client.get("/api/video/source/only yt?format=youtube").status_code, 200)
        video = self.client.get("/api/songs?format=youtube").json()["songs"]
        self.assertTrue(any(Path(x["video_path"]).parent.name == "footage" for x in video if x["video_path"]))

    def test_fx_frame_uses_the_youtube_video(self):
        import cv2
        import numpy as np

        res = self.client.post("/api/fx-frame", json={
            "song_name": "song", "time_sec": 1.0, "format": "youtube", "apply_fx": False})
        self.assertEqual(res.status_code, 200, res.text)
        img = cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (108, 192))  # the landscape file, not the portrait one
        res = self.client.post("/api/fx-frame", json={
            "song_name": "song", "time_sec": 1.0, "format": "youtube", "apply_fx": False,
            "safe_area": {"top": 10, "bottom": 10, "sides": 40}})
        self.assertEqual(res.status_code, 200, res.text)

    def _render(self, payload, song="song"):
        seen = {}

        def fake_render(video, ass_file, output, ffmpeg, **kw):
            seen["ass"] = Path(ass_file).read_text(encoding="utf-8")
            seen["video"] = Path(video)
            seen["kw"] = kw
            Path(output).write_bytes(b"x")

        with mock.patch.object(lyrics_sync_ui, "render", fake_render):
            res = self.client.post("/api/render", json={"song_name": song, "lofi_mode": False, **payload})
            self.assertEqual(res.status_code, 200, res.text)
            job_id = res.json()["job_id"]
            for _ in range(100):
                job = self.client.get(f"/api/jobs/{job_id}").json()
                if job["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.1)
        self.assertEqual(job["status"], "completed", job)
        return seen

    def test_render_uses_each_formats_canvas_folder_and_caption_mapping(self):
        mobile = self._render({"safe_area": False})
        self.assertIn("PlayResX: 1080", mobile["ass"])
        self.assertIn("PlayResY: 1920", mobile["ass"])
        self.assertTrue((self.root / "songs" / "song" / "exports" / "mobile" / "song - lyrics.mp4").is_file())

        yt = self._render({"format": "youtube", "safe_area": False})
        self.assertIn("PlayResX: 1920", yt["ass"])
        self.assertIn("PlayResY: 1080", yt["ass"])
        self.assertIn("Compose 4K", yt["video"].name)  # the YouTube version is the source
        self.assertTrue((self.root / "songs" / "song" / "exports" / "youtube" / "song - lyrics.mp4").is_file())

    def test_first_render_creates_the_formats_output_folder(self):
        folder = self.root / "songs" / "only yt" / "exports" / "youtube"
        self.assertFalse(folder.exists())  # like exports/youtube/ before the first YouTube render
        seen = self._render({"format": "youtube", "safe_area": False}, song="only yt")
        self.assertIn("PlayResX: 1920", seen["ass"])
        self.assertTrue((folder / "only yt - lyrics.mp4").is_file())
        self.assertTrue((folder / "only yt - lyrics.ass").is_file())

    def test_safe_area_moves_the_captions_in_the_burned_ass(self):
        def margin_v(ass):
            style = next(ln for ln in ass.splitlines() if ln.startswith("Style: Lyrics"))
            return int(style.split(",")[-2])

        plain = self._render({"safe_area": False, "style": {"margin_v": 780}})
        shrunk = self._render({"safe_area": {"top": 200, "bottom": 380, "sides": 100},
                               "style": {"margin_v": 780}})
        self.assertEqual(margin_v(plain["ass"]), 780)
        self.assertEqual(margin_v(shrunk["ass"]), 924)  # same spot on the shrunk picture
        self.assertEqual(shrunk["kw"]["safe_area"], (200, 380, 100, 100))
        self.assertEqual(shrunk["kw"]["safe_area_ref"], (1080, 1920))


if __name__ == "__main__":
    unittest.main()
