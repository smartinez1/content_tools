"""Song versions: the master sped up / slowed down / transposed, played by a video instead of its own sound."""

import subprocess
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from fastapi.testclient import TestClient
from helpers import DEFAULT_LINES, add_song, make_video, use_project

import audio_analysis
import editor
import library
import lyrics_sync_ui
import warp
from lyrics_sync import find_ffmpeg

RATIO = 1.25


def noise_wav(path: Path, seconds: float = 20.0, sr: int = 8000):
    import numpy as np
    import soundfile as sf

    rng = np.random.default_rng(3)
    sf.write(path, (rng.standard_normal(int(sr * seconds)) * 0.1).astype("float32"), sr)
    return path


def ffmpeg(*args):
    subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", *map(str, args)], check=True)


class TestWarpMaths(unittest.TestCase):
    def test_ratio_and_filter(self):
        self.assertAlmostEqual(warp.ratio_of(150, 120), 1.25)
        self.assertIsNone(warp.ratio_of(150, 0))
        self.assertIsNone(warp.ratio_of(None, 120))
        self.assertIsNone(warp.ratio_of(1000, 100))  # absurd
        self.assertEqual(warp.video_filter(1.25), "setpts=(PTS-STARTPTS)/1.250000")

    def test_warp_timings_moves_lines_and_words(self):
        lines = [{"text": "a b", "start": 2.0, "end": 4.0,
                  "words": [{"text": "a", "start": 2.0, "end": 3.0}, {"text": "b", "start": 3.0, "end": 4.0}]}]
        out = warp.warp_timings(lines, 1.0, 2.0)
        self.assertEqual((out[0]["start"], out[0]["end"]), (1.5, 2.5))
        self.assertEqual([(w["start"], w["end"]) for w in out[0]["words"]], [(1.5, 2.0), (2.0, 2.5)])
        self.assertEqual(lines[0]["start"], 2.0)  # the input is untouched

    def test_lines_sung_before_the_clip_are_dropped_not_flashed(self):
        """A clip that starts mid-song: lines before it must not pile up at 0 (they showed one after another)."""
        lines = [{"text": f"l{i}", "start": 10.0 * i, "end": 10.0 * i + 4.0,
                  "words": [{"text": "w", "start": 10.0 * i, "end": 10.0 * i + 4.0}]} for i in range(6)]
        out = warp.warp_timings(lines, -23.0, 1.25)  # the clip starts 23 s into the song: l2 (20-24 s) is still sung
        self.assertEqual([ln["text"] for ln in out], ["l2", "l3", "l4", "l5"])  # l0 and l1 are over
        self.assertEqual(out[0]["start"], 0.0)  # began before the clip: clamped, never negative
        self.assertAlmostEqual(out[0]["end"], (24.0 - 23.0) / 1.25)
        self.assertTrue(all(ln["start"] >= 0 and ln["end"] > 0 for ln in out))
        # through the real ASS builder: four lines, the later ones at their own time (not squeezed after the first)
        import editor

        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "t.json"
            f.write_text(__import__("json").dumps(lines))
            text = editor.lyrics_ass(f, None, 30.0, time_offset=-23.0, ratio=1.25)
        events = [ln for ln in text.splitlines() if ln.startswith("Dialogue")]
        self.assertEqual(len(events), 4)
        self.assertTrue(events[1].split(",")[1].startswith("0:00:05."))  # l3: (30 - 23) / 1.25 = 5.6 s, less the 0.15 lead-in

    def test_audio_args_pads_silence_when_the_song_starts_late(self):
        self.assertEqual(warp.audio_args("v.wav", 3.0, 10.0), (["-ss", "3.000", "-t", "10.000", "-i", "v.wav"], []))
        args, filters = warp.audio_args("v.wav", -1.5, 10.0)
        self.assertEqual(args, ["-t", "8.500", "-i", "v.wav"])
        self.assertEqual(filters, ["adelay=1500:all=1"])

    def test_transpose_key(self):
        self.assertEqual(audio_analysis.transpose_key("A minor", 2), "B minor")
        self.assertEqual(audio_analysis.transpose_key("B major", 1), "C major")  # wraps past B
        self.assertEqual(audio_analysis.transpose_key("C major", -1), "B major")
        self.assertEqual(audio_analysis.transpose_key("C minor", 12), "C minor")
        self.assertIsNone(audio_analysis.transpose_key(None, 3))


class VersionBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(use_project(self.root))
        self.song = add_song(self.root, "song", master=True)
        noise_wav(self.song.folder / "song.wav")  # a master the recordings can be found in
        self.song.set_analysis({"bpm": 120.0, "key": "A minor", "duration": 20.0, "lufs": -14.0})
        self.client = TestClient(lyrics_sync_ui.app)

    def make_version(self, label="sped up", bpm=150.0, semitones=2, ratio=RATIO):
        """A real warped copy of the master, registered like an upload would."""
        rel = f"versions/song - {library.slug_tag(label)}.wav"
        path = self.song.path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg("-i", self.song.master, "-filter:a", f"atempo={ratio}", path)
        song = library.Library(self.root).get("song")
        v = song.add_version(rel, label, bpm, semitones, duration=20.0 / ratio)
        song.save()
        self.song = song
        return v

    def wait(self, job_id):
        for _ in range(900):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.1)
        self.fail("job did not finish")


class TestVersionLibrary(VersionBase):
    def test_version_info_uses_the_effective_tempo_and_transposes_the_key(self):
        self.make_version()
        info = self.song.version_info("sped-up")
        self.assertAlmostEqual(info["ratio"], 1.25)
        self.assertEqual(info["key"], "B minor")
        self.song.set_override(bpm=100.0)  # a hand-corrected tempo is the one the ratio is built on
        self.assertAlmostEqual(library.Library(self.root).get("song").version_info("sped-up")["ratio"], 1.5)

    def test_unknown_missing_or_tempoless_versions_mean_the_original(self):
        v = self.make_version()
        self.assertIsNone(self.song.version_info("nope"))
        self.song.version_file(v).unlink()
        self.assertIsNone(self.song.version_info("sped-up"))

    def test_removing_a_version_resets_the_videos_that_used_it(self):
        self.make_version()
        lyric = self.song.ensure_default_video("mobile")
        self.song.set_video_version(lyric, "sped-up")
        edit = self.song.add_video("mobile", "rec", None, "edit", edit={})
        self.song.set_video_version(edit, "sped-up")
        self.assertEqual((self.song.video_version_id(lyric), self.song.video_version_id(edit)), ("sped-up",) * 2)
        self.assertTrue(self.song.remove_version("sped-up"))
        self.assertEqual((self.song.video_version_id(lyric), self.song.video_version_id(edit)), (None, None))

    def test_a_version_path_cannot_leave_the_song_folder(self):
        with self.assertRaises(ValueError):
            self.song.add_version("../outside.wav", "x", 100, 0)


class TestVersionApi(VersionBase):
    def upload(self, **params):
        base = {"role": "version", "filename": "fast.wav", "label": "sped up", "bpm": 150, "semitones": 2, **params}
        data = (self.root / "tmp.wav")
        noise_wav(data, 16.0)
        return self.client.put("/api/library/songs/song/upload", params=base, content=data.read_bytes())

    def test_upload_registers_the_version_and_checks_its_length(self):
        r = self.upload()
        self.assertEqual(r.status_code, 200, r.text)
        v = r.json()["versions"][0]
        self.assertEqual((v["id"], v["bpm"], v["semitones"], v["key"]), ("sped-up", 150.0, 2, "B minor"))
        self.assertAlmostEqual(v["ratio"], 1.25)
        self.assertTrue((self.song.folder / "versions" / "song - sped-up.wav").is_file())
        self.assertAlmostEqual(v["duration"], 16.0, delta=0.3)
        self.assertTrue(v["length_ok"])  # 20 s / 1.25 = 16 s
        self.assertFalse(self.upload(label="odd", filename="odd.wav", bpm=100).json()["versions"][1]["length_ok"])

    def test_upload_validation(self):
        for bad in ({"bpm": ""}, {"bpm": 5}, {"semitones": 13}, {"semitones": -13}, {"label": " "}, {"filename": "x.mp4"}):
            self.assertEqual(self.upload(**bad).status_code, 400, bad)
        self.assertEqual(self.upload(semitones=-12).status_code, 200)
        self.assertEqual(self.upload(semitones=12, filename="b.wav", label="b").status_code, 200)

    def test_patch_delete_and_the_video_choice(self):
        self.upload()
        r = self.client.patch("/api/library/songs/song/versions/sped-up", json={"bpm": 144, "semitones": -3})
        self.assertEqual(r.json()["versions"][0]["bpm"], 144.0)
        self.assertEqual(self.client.patch("/api/library/songs/song/versions/nope", json={}).status_code, 404)
        self.client.post("/api/library/songs/song/videos", json={"format": "mobile", "tag": "main"})
        r = self.client.patch("/api/library/songs/song/videos/mobile-main", json={"version": "sped-up"})
        self.assertEqual(r.json()["video"]["version"], "sped-up")
        self.assertEqual(self.client.patch("/api/library/songs/song/videos/mobile-main", json={"version": "nope"}).status_code, 404)
        d = self.client.delete("/api/library/songs/song/versions/sped-up").json()
        self.assertEqual(d["versions"], [])
        self.assertIsNone([v for v in d["videos"] if v["id"] == "mobile-main"][0]["version"])
        self.assertTrue(list((self.root / ".content_tools" / "trash").glob("* - song - sped-up.wav")))

    def test_edit_sources_lists_the_versions(self):
        self.make_version()
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual([v["id"] for v in d["versions"]], ["sped-up"])


class TestEditWithAVersion(VersionBase):
    def setUp(self):
        super().setUp()
        import numpy as np
        import soundfile as sf

        # a recording of the song from 5 s on: picture is a test pattern, sound is that stretch of the master
        data, sr = sf.read(self.song.folder / "song.wav")
        sf.write(self.root / "slice.wav", data[int(5 * sr): int(9 * sr)].astype(np.float32), sr)
        rec = self.song.footage_dir / "rec.mp4"
        make_video(self.root / "pic.mp4", "192x108", seconds=4, rate=15)
        ffmpeg("-i", self.root / "pic.mp4", "-i", self.root / "slice.wav", "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", rec)
        self.version = self.make_version()
        self.body = {"song": "song", "path": "footage/rec.mp4"}
        self.off = {"brand_logo_in": False, "brand_logo_out": False, "brand_tag": False}

    def export(self, settings, name="out"):
        r = self.client.post("/api/edit-export", json={**self.body, "name": name, "settings": {**self.off, **settings}})
        self.assertEqual(r.status_code, 200, r.text)
        return self.wait(r.json()["job_id"])

    def test_export_is_sped_up_and_carries_the_versions_sound(self):
        job = self.export({"start": 0, "end": 4, "version": "sped-up", "framing": "fit"})
        self.assertEqual(job["status"], "completed", job.get("message"))
        self.assertEqual(job["result"]["audio"], "version")
        self.assertAlmostEqual(job["result"]["seconds"], 4 / RATIO, delta=0.05)
        out = self.song.folder / "exports" / "mobile" / "edits" / "out.mp4"
        got = editor.probe(out)
        self.assertAlmostEqual(got["duration"], 4 / RATIO, delta=0.25)
        # the sound is the version's own stretch (the recording sits at 5 s of the master = 4 s of the version)
        found = editor.find_in_master(self.song.version_file(self.version), out, seconds=2.5)
        self.assertAlmostEqual(found["position"], 5 / RATIO, delta=0.1)
        self.assertGreater(found["confidence"], 0.8)

    def test_a_recording_already_at_the_versions_tempo_keeps_its_speed(self):
        # the recording is the version's own stretch (versions seconds 4..7.2 = master 5..9): already sped up
        ffmpeg("-ss", 5 / RATIO, "-t", 4 / RATIO, "-i", self.song.version_file(self.version), self.root / "fast.wav")
        make_video(self.root / "fastpic.mp4", "192x108", seconds=4 / RATIO, rate=15)
        ffmpeg("-i", self.root / "fastpic.mp4", "-i", self.root / "fast.wav", "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", self.song.footage_dir / "fast.mp4")
        self.body = {"song": "song", "path": "footage/fast.mp4"}
        job = self.export({"start": 0, "end": 3.2, "version": "sped-up", "version_baked": True, "framing": "fit"}, "fast")
        self.assertEqual(job["status"], "completed", job.get("message"))
        self.assertEqual(job["result"]["audio"], "version")
        self.assertAlmostEqual(job["result"]["seconds"], 3.2, delta=0.05)  # not 3.2 / ratio
        out = self.song.folder / "exports" / "mobile" / "edits" / "fast.mp4"
        self.assertAlmostEqual(editor.probe(out)["duration"], 3.2, delta=0.25)
        found = editor.find_in_master(self.song.version_file(self.version), out, seconds=2.5)
        self.assertAlmostEqual(found["position"], 5 / RATIO, delta=0.15)
        r = self.client.put("/api/edit-settings", json={**self.body, "settings": {"start": 0, "end": 3.2, "version": "sped-up",
                                                                                "version_baked": True}})
        self.assertEqual(r.status_code, 200, r.text)
        saved = self.client.get("/api/edit-sources", params={"song": "song"}).json()["sources"]
        self.assertTrue(any((x["settings"] or {}).get("version_baked") for x in saved))

    def test_a_version_never_falls_back_to_the_recordings_sound(self):
        # in point 0 of a recording that does not match the master: refuse instead of using its sound
        import numpy as np
        import soundfile as sf

        sf.write(self.root / "other.wav", (np.random.default_rng(9).standard_normal(8000 * 4) * 0.1).astype("float32"), 8000)
        ffmpeg("-i", self.root / "pic.mp4", "-i", self.root / "other.wav", "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", self.song.footage_dir / "stranger.mp4")
        r = self.client.post("/api/edit-export", json={"song": "song", "path": "footage/stranger.mp4",
                                                       "settings": {**self.off, "start": 0, "end": 3, "version": "sped-up"}})
        job = self.wait(r.json()["job_id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("version", job["error"])

    def test_a_missing_version_is_refused(self):
        job = self.export({"start": 0, "end": 2, "version": "ghost"})
        self.assertEqual(job["status"], "failed")
        self.assertIn("can't be used", job["error"])

    def test_the_choice_is_saved_with_the_video_and_lyrics_follow_the_speed(self):
        self.client.put("/api/edit-settings", json={**self.body, "settings": {"start": 0, "end": 4, "version": "sped-up"}})
        d = self.client.get("/api/edit-sources", params={"song": "song"}).json()
        self.assertEqual(d["sources"][0]["settings"]["version"], "sped-up")
        self.assertEqual(library.Library(self.root).get("song").video_version_id(
            library.Library(self.root).get("song").video("mobile-rec")), "sped-up")
        # lyrics: a line at master time 6..8 s is at recording time 1..3 s -> 0.8..2.4 s once sped up
        text = editor.lyrics_ass(self._timings([{"text": "hola", "start": 6.0, "end": 8.0,
                                                 "words": [{"text": "hola", "start": 6.0, "end": 8.0}]}]),
                                 None, 3.2, time_offset=-5.0, ratio=RATIO)
        self.assertIn("0:00:00.65", text)  # 1.0 s / 1.25 = 0.8 s, less the 0.15 s karaoke lead-in
        self.assertNotIn("0:00:00.85", text)  # (unwarped it would start at 1.0 - 0.15)
        state = editor.lyric_state(self._timings(DEFAULT_LINES), 0.0, 0.5, ratio=2.0)  # line 0.2-1.5 -> 0.1-0.75
        self.assertTrue(state["active"])

    def _timings(self, lines):
        import json

        p = self.root / "t.json"
        p.write_text(json.dumps(lines))
        return p


class TestStudioWithAVersion(VersionBase):
    def test_render_plays_the_version_at_its_speed(self):
        import numpy as np
        import soundfile as sf

        data, sr = sf.read(self.song.folder / "song.wav")
        sf.write(self.root / "slice.wav", data[: int(4 * sr)].astype(np.float32), sr)
        make_video(self.root / "pic.mp4", "108x192", seconds=4, rate=15)
        src = self.song.footage_dir / "Compose.mp4"
        ffmpeg("-i", self.root / "pic.mp4", "-i", self.root / "slice.wav", "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", src)
        song = library.Library(self.root).get("song")
        v = song.ensure_default_video("mobile")
        song.set_video_source(v, "footage/Compose.mp4")
        import json
        song.timings_path.write_text(json.dumps(DEFAULT_LINES), encoding="utf-8")
        song.data["timings"] = song.rel(song.timings_path)
        song.save()
        version = self.make_version()
        r = self.client.patch("/api/library/songs/song/videos/mobile-main", json={"version": "sped-up"})
        self.assertEqual(r.status_code, 200, r.text)
        r = self.client.post("/api/render", json={"song_name": "song", "video": "mobile-main", "lofi_mode": False,
                                                    "safe_area": False})
        self.assertEqual(r.status_code, 200, r.text)
        job = self.wait(r.json()["job_id"])
        self.assertEqual(job["status"], "completed", job.get("message"))
        out = self.song.folder / "exports" / "mobile" / "song - lyrics.mp4"
        self.assertAlmostEqual(editor.probe(out)["duration"], 4 / RATIO, delta=0.3)
        found = editor.find_in_master(self.song.version_file(version), out, seconds=2.5)
        self.assertAlmostEqual(found["position"], 0.0, delta=0.15)
        self.assertGreater(found["confidence"], 0.8)
        ass = (self.song.folder / "exports" / "mobile" / "song - lyrics.ass").read_text()
        self.assertIn("Dialogue: 0,0:00:00.01,", ass)  # the line at 0.2 s plays at 0.16 s (less the 0.15 s lead-in)

    def test_preview_window_is_cut_in_source_time_and_plays_faster(self):
        import json

        import numpy as np
        import soundfile as sf

        data, sr = sf.read(self.song.folder / "song.wav")
        sf.write(self.root / "slice.wav", data[: int(6 * sr)].astype(np.float32), sr)
        make_video(self.root / "pic.mp4", "108x192", seconds=6, rate=15)
        ffmpeg("-i", self.root / "pic.mp4", "-i", self.root / "slice.wav", "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", self.song.footage_dir / "Compose.mp4")
        song = library.Library(self.root).get("song")
        v = song.ensure_default_video("mobile")
        song.set_video_source(v, "footage/Compose.mp4")
        song.timings_path.write_text(json.dumps(DEFAULT_LINES), encoding="utf-8")
        song.data["timings"] = song.rel(song.timings_path)
        song.save()
        version = self.make_version()
        self.client.patch("/api/library/songs/song/videos/mobile-main", json={"version": "sped-up"})
        r = self.client.post("/api/preview", json={"song_name": "song", "video": "mobile-main", "apply_lofi": False,
                                                   "safe_area": False, "start_sec": 2.5, "duration_sec": 2.5})
        job = self.wait(r.json()["job_id"])
        self.assertEqual(job["status"], "completed", job.get("message"))
        out = self.root / ".content_tools" / "previews" / f"{r.json()['job_id']}.mp4"
        self.assertAlmostEqual(editor.probe(out)["duration"], 2.5 / RATIO, delta=0.3)
        # 2.5 s into the source is 2.0 s into the version
        found = editor.find_in_master(self.song.version_file(version), out, seconds=2.0)
        self.assertAlmostEqual(found["position"], 2.5 / RATIO, delta=0.15)

    def test_a_picture_already_at_the_versions_speed_is_not_sped_up_again(self):
        import json

        version = self.make_version()
        song = library.Library(self.root).get("song")
        # a stitched video that was already cut at the version's tempo: 4 s of the version's own sound
        slice_wav = self.root / "slice.wav"
        ffmpeg("-i", self.song.version_file(version), "-t", "4", slice_wav)
        make_video(self.root / "pic.mp4", "108x192", seconds=4, rate=15)
        src = self.song.footage_dir / "Compose.mp4"
        ffmpeg("-i", self.root / "pic.mp4", "-i", slice_wav, "-map", "0:v", "-map", "1:a",
               "-c:v", "copy", "-c:a", "aac", "-shortest", src)
        v = song.ensure_default_video("mobile")
        song.set_video_source(v, "footage/Compose.mp4")
        song.timings_path.write_text(json.dumps(DEFAULT_LINES), encoding="utf-8")
        song.data["timings"] = song.rel(song.timings_path)
        song.save()
        url = "/api/library/songs/song/videos/mobile-main"
        self.assertEqual(self.client.patch(url, json={"version_baked": True}).status_code, 400)  # no version yet
        self.client.patch(url, json={"version": "sped-up"})
        r = self.client.patch(url, json={"version_baked": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["video"]["version_baked"])
        with unittest.mock.patch.object(lyrics_sync_ui.routes_edit, "_version_lag", return_value=0.0):
            r = self.client.post("/api/render", json={"song_name": "song", "video": "mobile-main", "lofi_mode": False,
                                                        "safe_area": False})
            job = self.wait(r.json()["job_id"])
        self.assertEqual(job["status"], "completed", job.get("message"))
        out = self.song.folder / "exports" / "mobile" / "song - lyrics.mp4"
        self.assertAlmostEqual(editor.probe(out)["duration"], 4.0, delta=0.3)  # not 4 / ratio
        ass = (self.song.folder / "exports" / "mobile" / "song - lyrics.ass").read_text()
        self.assertIn("Dialogue: 0,0:00:00.01,", ass)  # the line at 0.2 s of the original plays at 0.16 s
        # choosing the original again clears the flag
        self.client.patch(url, json={"version": None})
        self.assertFalse(library.Library(self.root).get("song").video_version_baked(
            library.Library(self.root).get("song").video("mobile-main")))

    def test_a_missing_version_fails_early(self):
        song = library.Library(self.root).get("song")
        v = song.ensure_default_video("mobile")
        make_video(song.footage_dir / "Compose.mp4", "108x192")
        song.set_video_source(v, "footage/Compose.mp4")
        song.set_video_version(v, "ghost")
        import json
        song.timings_path.write_text(json.dumps(DEFAULT_LINES), encoding="utf-8")
        song.data["timings"] = song.rel(song.timings_path)
        song.save()
        r = self.client.post("/api/render", json={"song_name": "song", "video": "mobile-main"})
        self.assertEqual(r.status_code, 400)


class TestBrandAndSnippetsFollowTheVersion(VersionBase):
    def test_the_tag_uses_the_versions_key_and_tempo(self):
        import routes_brand

        self.make_version()
        a = self.song.analysis
        with unittest.mock.patch.object(routes_brand, "_song_analysis", return_value=a):
            plain = routes_brand._brand_for_song(self.song)
            warped = routes_brand._brand_for_song(self.song, self.song.version_info("sped-up"))
        self.assertEqual((plain["key"], plain["bpm"]), ("A minor", 120.0))
        self.assertEqual((warped["key"], warped["bpm"]), ("B minor", 150.0))
        self.assertEqual(warped["shift"], plain["shift"] + 2)

    def test_snippets_snap_to_the_versions_tempo(self):
        import routes_snippets
        from snippets import SnippetConfig

        self.make_version()
        v = self.song.ensure_default_video("mobile")
        self.song.set_video_version(v, "sped-up")
        self.song.save()
        seen = {}

        def fake(video, t0, t1, hint, cache):
            seen["hint"] = hint
            return []

        with unittest.mock.patch.object(routes_snippets, "detect_beats", fake):
            routes_snippets._snippet_beats({"song_name": "song", "video": "mobile-main"}, Path("x.mp4"), SnippetConfig())
        self.assertEqual(seen["hint"], 150.0)


if __name__ == "__main__":
    unittest.main()


class TestProgressParsing(unittest.TestCase):
    def test_na_progress_values_are_ignored(self):
        import lyrics_sync_ui

        self.assertIsNone(lyrics_sync_ui._progress_seconds("N/A"))
        self.assertIsNone(lyrics_sync_ui._progress_seconds(None))
        self.assertAlmostEqual(lyrics_sync_ui._progress_seconds("2500000"), 2.5)
