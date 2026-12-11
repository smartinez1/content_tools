"""Beat grid of a recording, song analysis and the picture fades of an edit export."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import numpy as np
from helpers import add_song, make_video, use_project

import audio_analysis
import library
import routes_edit
from lyrics_sync import find_ffmpeg

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


def click_track(path: Path, bpm: float = 120.0, seconds: float = 24.0, offset: float = 0.3):
    """A wav with a short noise burst on every beat."""
    sr = 22050
    y = np.zeros(int(sr * seconds), dtype=np.float32)
    rng = np.random.default_rng(1)
    t = offset
    while t < seconds - 0.1:
        i = int(t * sr)
        y[i:i + 800] += (rng.standard_normal(800) * np.hanning(800)).astype(np.float32)
        t += 60.0 / bpm
    pcm = (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes()
    subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "s16le", "-ar", str(sr), "-ac", "1",
                    "-i", "pipe:0", str(path)], input=pcm, check=True)
    return path


class TestBeatGrid(unittest.TestCase):
    def test_steady_grid_from_a_click_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = click_track(Path(tmp) / "c.wav", bpm=120, offset=0.3)
            g = audio_analysis.beat_grid(wav, Path(tmp) / "cache")
            self.assertTrue(g["regular"])
            self.assertAlmostEqual(g["bpm"], 120, delta=1.5)
            gaps = np.diff(g["beats"])
            self.assertTrue(np.allclose(gaps, gaps[0], atol=1e-3))
            # the grid lands on the clicks (0.3 + k * 0.5 s), within a few ms
            first = g["beats"][0]
            self.assertLess(min(abs(((first - 0.3) + 0.25) % 0.5 - 0.25), 1), 0.03)
            self.assertEqual(audio_analysis.beat_grid(wav, Path(tmp) / "cache"), g)  # served from the cache

    def test_a_tempo_set_by_hand_wins_over_the_detected_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = click_track(Path(tmp) / "c.wav", bpm=120, offset=0.3)
            cache = Path(tmp) / "cache"
            half = audio_analysis.beat_grid(wav, cache, bpm_hint=60)  # one grid line per two clicks
            self.assertTrue(half["from_hint"])
            self.assertAlmostEqual(half["bpm"], 60, delta=1)
            self.assertAlmostEqual(float(np.median(np.diff(half["beats"]))), 1.0, delta=0.02)
            # the hint is part of the cache key
            self.assertAlmostEqual(audio_analysis.beat_grid(wav, cache)["bpm"], 120, delta=2)
            self.assertAlmostEqual(audio_analysis.beat_grid(wav, cache, bpm_hint=120)["bpm"], 120, delta=1.5)

    def test_analyse_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = audio_analysis.analyse_track(click_track(Path(tmp) / "c.wav", bpm=100, seconds=20))
            self.assertAlmostEqual(a["duration"], 20, delta=0.2)
            self.assertAlmostEqual(a["bpm"], 100, delta=2)

    def test_too_short_has_no_beats(self):
        self.assertEqual(audio_analysis.fit_grid(np.zeros(1000), np.array([0.1, 0.2]))["beats"], [])


class TestFades(unittest.TestCase):
    def test_export_fades_the_picture_in_and_out(self):
        import editor

        ff = find_ffmpeg()
        with tempfile.TemporaryDirectory() as tmp:
            src = make_video(Path(tmp) / "s.mp4", size="192x108", seconds=4)
            out = Path(tmp) / "o.mp4"
            editor.export(src, out, {"start": 0, "end": 4, "fade_in": 0.6, "fade_out": 0.6}, editor.probe(src, ff),
                          fast=True, out_w=108, out_h=192)

            def level(t):
                r = subprocess.run([ff, "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1", "-vf",
                                    "scale=8:8,format=gray", "-f", "rawvideo", "-"], capture_output=True)
                return sum(r.stdout) / max(1, len(r.stdout))

            self.assertLess(level(0), 5)
            self.assertGreater(level(2), 30)
            self.assertLess(level(3.95), level(2) / 2)


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stop = use_project(self.root)
        self.song = add_song(self.root, "song", lyrics="[Verse]\nhola\n", master=True)
        self.client = TestClient(lyrics_sync_ui.app)

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def test_analysis_is_kept_in_song_json(self):
        click_track(self.song.master, bpm=110, seconds=15)
        r = self.client.get("/api/library/songs/song/analysis")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertAlmostEqual(r.json()["bpm"], 110, delta=2)
        detail = self.client.get("/api/library/songs/song").json()
        self.assertEqual(detail["analysis"]["bpm"], r.json()["bpm"])

    def test_edit_beats_follow_a_tempo_set_by_hand(self):
        click_track(self.song.master, bpm=120, seconds=12)
        rec = self.song.footage_dir / "take.mp4"
        make_video(rec, "108x192", seconds=8)
        subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-i", str(rec), "-i", str(click_track(Path(self.tmp.name) / "k.wav", 120, 8)),
                        "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", str(rec.with_name("t2.mp4"))], check=True)
        rec.with_name("t2.mp4").replace(rec)
        params = {"song": "song", "path": "footage/take.mp4"}
        self.assertAlmostEqual(self.client.get("/api/edit-beats", params=params).json()["bpm"], 120, delta=2)
        self.client.get("/api/library/songs/song/analysis")  # analyse, then correct by hand
        self.client.put("/api/library/songs/song/analysis", json={"bpm": 60})
        g = self.client.get("/api/edit-beats", params=params).json()
        self.assertAlmostEqual(g["bpm"], 60, delta=1)
        self.assertTrue(g["from_hint"])

    def test_the_edit_settings_schema_is_the_one_the_server_stores(self):
        import editor

        make_video(self.song.footage_dir / "take.mp4", "108x192", seconds=2)
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual(d["edit_schema"], editor.EDIT_DEFAULTS)
        self.assertEqual(routes_edit.EDIT_KEYS, editor.EDIT_KEYS)
        # every key the page can save is kept, nothing else leaks into the video's edit block
        body = {k: v for k, v in editor.EDIT_DEFAULTS.items() if v is not None}
        body.update(beat_lock=False, brand_tag=False, bogus=1)
        self.client.put("/api/edit-settings", json={"song": "song", "path": "footage/take.mp4", "settings": body})
        saved = library.Song(self.song.folder).videos()[0]["edit"]
        self.assertFalse(saved["beat_lock"])
        self.assertFalse(saved["brand_tag"])
        self.assertNotIn("bogus", saved)

    def test_snippets_snap_to_the_same_grid_and_follow_a_hand_set_tempo(self):
        from snippets import detect_beats

        with tempfile.TemporaryDirectory() as tmp:
            wav = click_track(Path(tmp) / "c.wav", bpm=120, seconds=20)
            auto = detect_beats(wav, 4, 12)
            self.assertAlmostEqual(float(np.median(np.diff(auto))), 0.5, delta=0.02)
            hand = detect_beats(wav, 4, 12, bpm_hint=60)
            self.assertAlmostEqual(float(np.median(np.diff(hand))), 1.0, delta=0.03)
            self.assertGreaterEqual(hand.min(), 0.0)
            self.assertTrue(hand.min() >= 0 and hand.max() <= 12 + 4.0)

    def test_analysis_needs_a_master(self):
        add_song(self.root, "bare", lyrics="[Verse]\nhola\n")
        self.assertEqual(self.client.get("/api/library/songs/bare/analysis").status_code, 404)


if __name__ == "__main__":
    unittest.main()
