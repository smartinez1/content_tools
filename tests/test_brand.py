"""Producer tag (repitch to the song's key, effects, level) and the logo cards around an edit."""

import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cv2
import numpy as np
from helpers import add_song, make_video, use_project

import brand
import editor
import library
import media
import routes_brand
from lyrics_sync import find_ffmpeg

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


def make_tag(path: Path, freq: float = 261.63, seconds: float = 1.0):
    subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={seconds}:sample_rate=44100", str(path)], check=True)
    return path


def peak_hz(path: Path) -> float:
    import librosa

    y, sr = librosa.load(str(path), sr=None, mono=True, duration=0.5)
    return float(np.fft.rfftfreq(len(y), 1 / sr)[np.argmax(np.abs(np.fft.rfft(y)))])


class TestKey(unittest.TestCase):
    def test_target_note_uses_the_relative_major_for_minor_keys(self):
        self.assertEqual(brand.target_note("G major"), "G")
        self.assertEqual(brand.target_note("A minor"), "C")
        self.assertEqual(brand.target_note("E minor"), "G")
        self.assertIsNone(brand.target_note(None))
        self.assertIsNone(brand.target_note("nonsense"))

    def test_the_tag_always_moves_up_unless_the_shortest_way_is_asked_for(self):
        d = brand.DEFAULTS
        self.assertEqual(brand.semitones("C major", d), 0)
        self.assertEqual(brand.semitones("G major", d), 7)
        self.assertEqual(brand.semitones("B major", d), 11)
        self.assertEqual(brand.semitones("B major", {**d, "closest": True}), -1)
        self.assertEqual(brand.semitones("G major", {**d, "repitch": False}), 0)
        self.assertEqual(brand.semitones(None, d), 0)

    def test_settings_are_validated(self):
        s = brand.clean_settings({"reverb": 500, "level_db": "x", "placement": "nope", "tag_note": "H", "repitch": 0})
        self.assertEqual((s["reverb"], s["level_db"], s["placement"], s["tag_note"], s["repitch"]),
                         (100, brand.DEFAULTS["level_db"], "start", "C", False))


class TestTempo(unittest.TestCase):
    def test_ratio_treats_half_and_double_time_as_the_same_tempo(self):
        self.assertAlmostEqual(brand.tempo_ratio(140, 140), 1.0)
        self.assertAlmostEqual(brand.tempo_ratio(105, 140), 0.75)
        self.assertAlmostEqual(brand.tempo_ratio(70, 140), 1.0)    # half time
        self.assertAlmostEqual(brand.tempo_ratio(280, 140), 1.0)   # double time
        self.assertAlmostEqual(brand.tempo_ratio(100, 140), 100 / 140)
        self.assertEqual(brand.tempo_ratio(None, 140), 1.0)

    def test_atempo_stages_stay_in_range(self):
        for f in (0.3, 0.75, 1.0, 1.6, 3.0):
            stages = brand._atempo(f)
            vals = [float(x.split("=")[1]) for x in stages]
            self.assertTrue(all(0.5 <= v <= 2.0 for v in vals))
            self.assertAlmostEqual(float(np.prod(vals)), f, places=4)

    def test_effect_lists_keep_only_known_transitions(self):
        s = brand.clean_settings({"start_in": ["fade", "nope", "glitch"], "fx_seconds": 99})
        self.assertEqual(s["start_in"], ["glitch", "fade"])  # the Snippets order
        self.assertEqual(s["fx_seconds"], 1.5)


class TestProcess(unittest.TestCase):
    def test_tag_is_stretched_to_the_song_tempo(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tag = make_tag(tmp / "tag.wav", seconds=2.0)
            done = brand.process_tag(tag, tmp / "o.wav", {"tag_bpm": 140, "fade_out": 0}, "C major", None, song_bpm=105)
            self.assertAlmostEqual(done["speed"], 0.75, places=2)
            self.assertAlmostEqual(done["seconds"], 2.0 / 0.75, delta=0.15)  # slower, so longer
            self.assertAlmostEqual(peak_hz(tmp / "o.wav"), 261.63, delta=6)  # the pitch stays
            same = brand.process_tag(tag, tmp / "o2.wav", {"tag_bpm": 140, "match_tempo": False, "fade_out": 0}, None, None, song_bpm=105)
            self.assertAlmostEqual(same["seconds"], 2.0, delta=0.1)

    def test_tag_is_repitched_to_the_key_and_set_against_the_music(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tag = make_tag(tmp / "tag.wav")
            out = tmp / "out.wav"
            done = brand.process_tag(tag, out, {"level_db": -3}, "G major", -14.0)
            self.assertEqual(done["semitones"], 7)
            self.assertAlmostEqual(peak_hz(out), 261.63 * 2 ** (7 / 12), delta=6)
            self.assertAlmostEqual(done["seconds"], 1.0, delta=0.1)  # the length is kept
            self.assertAlmostEqual(media.measure_lufs(out), -17.0, delta=1.5)  # music -14 + (-3)
            louder = brand.process_tag(tag, tmp / "o2.wav", {"level_db": 0}, "G major", -14.0)
            self.assertGreater(louder["gain_db"], done["gain_db"])

    def test_reverb_adds_a_tail(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tag = make_tag(tmp / "tag.wav")
            dry = brand.process_tag(tag, tmp / "a.wav", {"reverb": 0}, None, None)
            wet = brand.process_tag(tag, tmp / "b.wav", {"reverb": 60}, None, None)
            self.assertGreater(wet["seconds"], dry["seconds"] + 0.5)


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.stop = use_project(self.root)
        self.song = add_song(self.root, "song", master=True)
        make_video(self.song.footage_dir / "take.mp4", "192x108", seconds=3)
        self.client = TestClient(lyrics_sync_ui.app)
        self.logo = self.root / "logo.png"
        cv2.imwrite(str(self.logo), np.full((60, 60, 3), 90, np.uint8))
        self.tag = make_tag(self.root / "mytag.wav", seconds=1.0)

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def upload(self):
        return self.client.put("/api/brand/tag", params={"filename": "mytag.wav"}, content=self.tag.read_bytes())

    def test_upload_settings_and_removal(self):
        self.assertIsNone(self.client.get("/api/brand").json()["tag"])
        d = self.upload().json()
        self.assertEqual(d["tag"]["name"], "producer-tag.wav")
        self.assertAlmostEqual(d["tag"]["seconds"], 1.0, delta=0.1)
        self.assertEqual(self.client.put("/api/brand/tag", params={"filename": "x.txt"}, content=b"x").status_code, 400)
        d = self.client.put("/api/brand/settings", json={"settings": {"reverb": 30, "placement": "both"}}).json()
        self.assertEqual((d["settings"]["reverb"], d["settings"]["placement"]), (30, "both"))
        self.assertEqual(self.client.get("/api/brand/tag-audio").status_code, 200)
        self.assertIsNone(self.client.delete("/api/brand/tag").json()["tag"])
        self.assertEqual(self.client.get("/api/brand/tag-audio").status_code, 404)
        self.assertEqual(self.client.get("/api/brand").json()["settings"]["reverb"], 30)  # kept

    def test_processed_tag_for_a_song_follows_its_key(self):
        self.upload()
        a = {"bpm": 100, "key": "D major", "duration": 3, "lufs": -14.0}
        with mock.patch.object(routes_brand, "_song_analysis", return_value=a):
            d = self.client.get("/api/brand", params={"song": "song"}).json()
            self.assertEqual((d["song"]["key"], d["song"]["shift"]), ("D major", 2))
            r = self.client.get("/api/brand/tag-audio", params={"song": "song", "processed": "true"})
            self.assertEqual(r.status_code, 200)
            out = self.root / "p.wav"
            out.write_bytes(r.content)
            self.assertAlmostEqual(peak_hz(out), 261.63 * 2 ** (2 / 12), delta=6)

    def _export(self, settings):
        r = self.client.post("/api/edit-export", json={"song": "song", "path": "footage/take.mp4", "name": "e",
                                                       "settings": {"start": 0, "end": 2, **settings}})
        self.assertEqual(r.status_code, 200, r.text)
        for _ in range(900):
            job = self.client.get(f"/api/jobs/{r.json()['job_id']}").json()
            if job["status"] in ("completed", "failed"):
                return job, self.song.folder / "exports" / "mobile" / "edits" / "e.mp4"
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_export_adds_the_logo_cards_and_the_tag_by_default(self):
        self.upload()
        a = {"bpm": 100, "key": "C major", "duration": 3, "lufs": -14.0}
        with mock.patch.object(lyrics_sync_ui, "LOGO_FILE", self.logo), \
                mock.patch.object(routes_brand, "_song_analysis", return_value=a):
            job, out = self._export({})
            self.assertEqual(job["status"], "completed", job.get("message"))
            self.assertIn("With the logo and tag", job["message"])
            # 2 s of clip + a 2 s start card + a 2 s end card, each blending 0.8 s into the clip
            self.assertAlmostEqual(editor.probe(out)["duration"], 2 + 2 + 2 - 2 * 0.8, delta=0.4)
            self.assertTrue(editor.probe(out)["has_audio"])
            # switched off per video: just the clip
            job, out = self._export({"brand_logo_in": False, "brand_logo_out": False, "brand_tag": False})
            self.assertAlmostEqual(editor.probe(out)["duration"], 2, delta=0.4)

    def test_without_a_tag_or_logo_nothing_is_added(self):
        job, out = self._export({})
        self.assertEqual(job["status"], "completed", job.get("message"))
        self.assertNotIn("logo", job["message"])
        self.assertAlmostEqual(editor.probe(out)["duration"], 2, delta=0.4)

    def test_a_hard_cut_joins_by_copying_and_a_blend_overlaps(self):
        from snippets import build_end_card

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            clip = make_video(tmp / "c.mp4", "108x192", seconds=3, rate=21)
            # the clip as the edit export makes it: youtube-profile h264 + 48 kHz stereo aac
            enc = tmp / "clip.mp4"
            subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-i", str(clip), *brand.video_encode_args("youtube"),
                            "-c:a", "aac", "-ar", "48000", "-ac", "2", str(enc)], check=True)
            card = build_end_card(108, 192, self.logo, "")
            kw = dict(fps=21, fx_seconds=0.4, fx_in=["fade"], fx_out=[])
            intro = brand.render_card(tmp / "i.mp4", card, seconds=1.5, **kw)
            outro = brand.render_card(tmp / "o.mp4", card, seconds=1.5, **{**kw, "fx_in": [], "fx_out": ["fade"]})
            common = dict(width=108, height=192, fps=21, seconds=3, intro_video=intro, outro_video=outro)
            self.assertEqual(brand.wrap_clip(enc, tmp / "cut.mp4", blend=0, **common), "copy")
            self.assertAlmostEqual(editor.probe(tmp / "cut.mp4")["duration"], 6.0, delta=0.2)
            self.assertEqual(brand.wrap_clip(enc, tmp / "blend.mp4", blend=0.6, **common), "re-encode")
            self.assertAlmostEqual(editor.probe(tmp / "blend.mp4")["duration"], 6.0 - 1.2, delta=0.25)
            for f in ("cut.mp4", "blend.mp4"):  # both decode cleanly end to end
                r = subprocess.run([find_ffmpeg(), "-v", "error", "-i", str(tmp / f), "-f", "null", "-"], capture_output=True, text=True)
                self.assertEqual(r.stderr.strip(), "", f)

    def test_tempo_and_key_can_be_set_by_hand(self):
        a = {"bpm": 108.0, "key": "D minor", "duration": 3, "lufs": -14.0, "key_confidence": 0.5}
        song = library.Song(self.song.folder)
        song.set_analysis({k: v for k, v in a.items()})
        r = self.client.put("/api/library/songs/song/analysis", json={"bpm": 140, "key": "A minor"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual((d["bpm"], d["key"], d["bpm_detected"], d["key_detected"]), (140, "A minor", 108.0, "D minor"))
        self.assertEqual(d["override"], {"bpm": True, "key": True})
        self.upload()
        brand_info = self.client.get("/api/brand", params={"song": "song"}).json()["song"]
        self.assertEqual((brand_info["key"], brand_info["bpm"], brand_info["speed"], brand_info["shift"]), ("A minor", 140, 1.0, 0))
        self.assertEqual(self.client.put("/api/library/songs/song/analysis", json={"bpm": 5}).status_code, 400)
        self.assertEqual(self.client.put("/api/library/songs/song/analysis", json={"key": "H minor"}).status_code, 400)
        d = self.client.put("/api/library/songs/song/analysis", json={"bpm": None, "key": None}).json()
        self.assertEqual((d["bpm"], d["key"], d["override"]), (108.0, "D minor", {"bpm": False, "key": False}))

    def test_logo_only(self):
        with mock.patch.object(lyrics_sync_ui, "LOGO_FILE", self.logo):
            job, out = self._export({"brand_logo_out": False})
            self.assertEqual(job["status"], "completed", job.get("message"))
            self.assertAlmostEqual(editor.probe(out)["duration"], 2 + 2 - 0.8, delta=0.4)


if __name__ == "__main__":
    unittest.main()
