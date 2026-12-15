"""A song's own settings for the fades around the logo cards (song.json "sound")."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import add_song, use_project

import brand

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


class TestSettings(unittest.TestCase):
    def test_the_swell_is_twice_as_long_by_default(self):
        self.assertEqual(brand.DEFAULTS["swell_seconds"], 3.6)

    def test_a_songs_values_sit_on_top_of_the_projects(self):
        base = brand.clean_settings({"reverb": 30, "outro_reverb": 10})
        s = brand.song_settings(base, {"swell_seconds": 5.0, "outro_sweep": False, "reverb": 99, "evil": 1})
        self.assertEqual((s["swell_seconds"], s["outro_sweep"], s["outro_reverb"]), (5.0, False, 10))
        self.assertEqual(s["reverb"], 30)  # only the fade keys can be overridden per song
        self.assertEqual(brand.song_settings(base, None)["swell_seconds"], 3.6)

    def test_values_are_limited(self):
        s = brand.clean_settings({"swell_seconds": 99, "outro_to_hz": 1, "outro_from_hz": 10, "swell_level_db": -90})
        self.assertEqual((s["swell_seconds"], s["outro_to_hz"], s["outro_from_hz"], s["swell_level_db"]), (8.0, 20.0, 1000.0, -20.0))

    def test_settings_saved_with_one_reverb_and_delay_keep_working(self):
        s = brand.clean_settings(None, {"song_reverb": 70, "song_delay": 10})
        self.assertEqual((s["swell_reverb"], s["outro_reverb"], s["swell_delay"], s["outro_delay"]), (70, 70, 10, 10))
        self.assertNotIn("song_reverb", s)

    def test_the_start_follows_the_tempo(self):
        self.assertEqual(brand.suggest_sound(120.0), {"swell_seconds": 3.5, "outro_seconds": 3.0})  # 7 beats (3.6 s) and 6 beats
        self.assertEqual(brand.suggest_sound(162.0)["swell_seconds"], 3.7)  # 10 beats
        self.assertEqual(brand.suggest_sound(60.0), {"swell_seconds": 4.0, "outro_seconds": 4.0})  # 4 beats; kept in range
        self.assertEqual(brand.suggest_sound(30.0)["swell_seconds"], 4.0)
        self.assertEqual(brand.suggest_sound(300.0)["outro_seconds"], 2.0)
        self.assertEqual(brand.suggest_sound(None), {})


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(use_project(self.root))
        self.song = add_song(self.root, "song", master=True)
        self.client = TestClient(lyrics_sync_ui.app)
        self.url = "/api/library/songs/song/sound"

    def analyse(self, bpm=120.0):
        self.song.set_analysis({"bpm": bpm, "key": "C major", "duration": 3.0, "lufs": -14.0})

    def test_without_an_analysis_the_project_defaults_apply(self):
        d = self.client.get(self.url).json()
        self.assertEqual(d["values"]["swell_seconds"], 3.6)
        self.assertEqual((d["own"], d["suggested"]), ({}, {}))

    def test_an_analysed_song_starts_from_its_tempo_once(self):
        self.analyse(120.0)
        d = self.client.get(self.url).json()
        self.assertEqual(d["own"], {"swell_seconds": 3.5, "outro_seconds": 3.0})
        self.assertEqual(d["values"]["swell_seconds"], 3.5)
        import library

        self.assertEqual(library.Song(self.song.folder).sound["swell_seconds"], 3.5)  # kept in song.json
        self.client.put(self.url, json={"values": {"swell_seconds": 2.0}})
        self.assertEqual(self.client.get(self.url).json()["values"]["swell_seconds"], 2.0)  # not set up again

    def test_save_reset_and_defaults(self):
        self.analyse(120.0)
        d = self.client.put(self.url, json={"values": {"swell_seconds": 5.5, "outro_sweep": False, "outro_to_hz": 100,
                                                       "swell_reverb": 80, "nope": 1}}).json()
        v = d["values"]
        self.assertEqual((v["swell_seconds"], v["outro_sweep"], v["outro_to_hz"], v["swell_reverb"]), (5.5, False, 100, 80))
        self.assertNotIn("nope", d["own"])
        self.assertEqual(self.client.put(self.url, json={"values": 3}).status_code, 400)
        d = self.client.post(self.url + "/reset", json={"mode": "song"}).json()
        self.assertEqual(d["own"], {"swell_seconds": 3.5, "outro_seconds": 3.0})
        self.assertTrue(d["values"]["outro_sweep"])
        d = self.client.post(self.url + "/reset", json={"mode": "defaults"}).json()
        self.assertEqual(d["own"], {})
        self.assertEqual(d["values"]["swell_seconds"], 3.6)
        self.assertEqual(self.client.get(self.url).json()["own"], {})  # asking again does not undo it
        self.assertEqual(self.client.post(self.url + "/reset", json={"mode": "x"}).status_code, 400)
        self.assertEqual(self.client.get("/api/library/songs/nope/sound").status_code, 404)

    def test_the_exports_read_the_songs_values(self):
        import routes_brand

        self.client.put(self.url, json={"values": {"swell_seconds": 6.0, "outro_seconds": 5.0}})
        s = routes_brand._sound_settings(self.song.__class__(self.song.folder))
        self.assertEqual((s["swell_seconds"], s["outro_seconds"]), (6.0, 5.0))


if __name__ == "__main__":
    unittest.main()
