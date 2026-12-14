"""Trimming the producer tag, hearing it with its effects without a song, and uploading files to the inbox."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import use_project
from test_brand import make_tag, peak_hz

import brand

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


class TestTrim(unittest.TestCase):
    def test_filter(self):
        self.assertEqual(brand.trim_filter({}, 3.0), [])
        self.assertEqual(brand.trim_filter({"trim_start": 0.5, "trim_end": 2.0}, 3.0)[0], "atrim=start=0.500:end=2.000")
        self.assertEqual(brand.trim_filter({"trim_start": 0.5}, 3.0)[0], "atrim=start=0.500")
        self.assertEqual(brand.trim_filter({"trim_end": 1.0}, 3.0)[0], "atrim=start=0.000:end=1.000")
        # stale or silly values keep the whole tag instead of emptying it
        self.assertEqual(brand.trim_filter({"trim_start": 5.0}, 3.0), [])
        self.assertEqual(brand.trim_filter({"trim_start": 2.0, "trim_end": 1.0}, 3.0)[0], "atrim=start=2.000")
        self.assertEqual(brand.trim_filter({"trim_end": 3.0}, 3.0), [])

    def test_settings_are_validated(self):
        s = brand.clean_settings({"trim_start": -4, "trim_end": "x"})
        self.assertEqual((s["trim_start"], s["trim_end"]), (0.0, 0.0))
        self.assertEqual(brand.clean_settings({"trim_start": 1.25})["trim_start"], 1.25)

    def test_trimmed_tag_is_shorter_and_keeps_its_pitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tag = make_tag(tmp / "tag.wav", seconds=3.0)
            whole = brand.process_tag(tag, tmp / "a.wav", {"fade_out": 0}, None, None)
            cut = brand.process_tag(tag, tmp / "b.wav", {"fade_out": 0, "trim_start": 0.5, "trim_end": 2.0}, None, None)
            self.assertAlmostEqual(whole["seconds"], 3.0, delta=0.1)
            self.assertAlmostEqual(cut["seconds"], 1.5, delta=0.1)
            self.assertAlmostEqual(peak_hz(tmp / "b.wav"), 261.63, delta=6)


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(use_project(self.root))
        self.client = TestClient(lyrics_sync_ui.app)

    def test_trim_is_saved_and_changes_the_preview_without_a_song(self):
        tag = make_tag(self.root / "t.wav", seconds=3.0)
        self.client.put("/api/brand/tag", params={"filename": "t.wav"}, content=tag.read_bytes())
        whole = self.client.get("/api/brand/tag-audio", params={"processed": True})
        self.assertEqual(whole.status_code, 200)
        d = self.client.put("/api/brand/settings", json={"settings": {"trim_start": 1.0, "trim_end": 2.0}}).json()
        self.assertEqual((d["settings"]["trim_start"], d["settings"]["trim_end"]), (1.0, 2.0))
        cut = self.client.get("/api/brand/tag-audio", params={"processed": True})
        out = self.root / "cut.wav"
        out.write_bytes(cut.content)
        import media
        self.assertAlmostEqual(media.duration(out), 1.0 + 0.0, delta=0.1)  # no reverb tail by default

    def test_inbox_upload(self):
        r = self.client.put("/api/library/inbox/upload", params={"filename": "take 1.mp4"}, content=b"abc" * 100)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.root / "inbox" / "take 1.mp4").read_bytes(), b"abc" * 100)
        self.assertEqual(self.client.put("/api/library/inbox/upload", params={"filename": "take 1.mp4"}, content=b"x").status_code, 409)
        r = self.client.put("/api/library/inbox/upload", params={"filename": "take 1.mp4", "overwrite": True}, content=b"new")
        self.assertEqual(r.status_code, 200)
        self.assertEqual((self.root / "inbox" / "take 1.mp4").read_bytes(), b"new")
        self.assertEqual(self.client.put("/api/library/inbox/upload", params={"filename": "e.mp4"}, content=b"").status_code, 400)
        self.assertEqual(self.client.put("/api/library/inbox/upload", params={"filename": ".hidden"}, content=b"x").status_code, 400)
        # a path in the name cannot leave the inbox
        r = self.client.put("/api/library/inbox/upload", params={"filename": "../../evil.mp4"}, content=b"x")
        self.assertTrue((self.root / "inbox" / "evil.mp4").exists() and not (self.root.parent / "evil.mp4").exists())
        self.assertFalse(list((self.root / "inbox").glob("*.part*")))
        rows = self.client.get("/api/library").json()["inbox"]
        self.assertEqual(sorted(x["name"] for x in rows), ["evil.mp4", "take 1.mp4"])


if __name__ == "__main__":
    unittest.main()
