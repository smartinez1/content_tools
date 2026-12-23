"""Videos per song: the schema 1 -> 2 upgrade, tagged videos, their saved looks and the endpoints."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import add_song, make_video, use_project

import library

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None

V1 = {
    "version": 1,
    "name": "old",
    "compose": {"mobile": "footage/old - Compose.mp4", "youtube": "footage/old - Compose 4K.mp4"},
    "formats": {"mobile": {"time_offset": 0.1}, "youtube": {"time_offset": -0.04}},
    "clips": [
        {"id": "a1", "file": "footage/FL take.mp4", "kind": "recording", "label": "FL take",
         "edit": {"start": 3, "end": 9, "zoom": 1.5, "fx": True, "captions": True, "safe_area": False,
                  "look": {"source": "preset", "preset": "Mine", "style": {"font_size": 60}, "aesthetics": {"a": 1}}},
         "song_position": {"at": 3, "position": 4.5, "confidence": 0.9, "master": "old.wav"}},
        {"id": "b2", "file": "footage/plain.mp4", "kind": "recording", "label": "plain"},
    ],
}


class TestUpgrade(unittest.TestCase):
    def test_schema_1_becomes_videos(self):
        data, changed = library.upgrade_song_data(V1)
        self.assertTrue(changed)
        self.assertNotIn("compose", data)
        self.assertEqual(data["version"], 2)
        by_id = {v["id"]: v for v in data["videos"]}
        self.assertEqual(set(by_id), {"mobile-main", "youtube-main", "mobile-fl-take"})
        self.assertEqual((by_id["mobile-main"]["source"], by_id["mobile-main"]["time_offset"]),
                         ("footage/old - Compose.mp4", 0.1))
        self.assertEqual(by_id["youtube-main"]["time_offset"], -0.04)
        self.assertEqual(data["formats"]["youtube"], {})  # the offset moved onto the video
        edit = by_id["mobile-fl-take"]
        self.assertEqual((edit["kind"], edit["source"]), ("edit", "footage/FL take.mp4"))
        self.assertEqual(edit["edit"]["zoom"], 1.5)
        self.assertEqual(edit["edit"]["song_position"]["position"], 4.5)
        self.assertNotIn("fx", edit["edit"])
        self.assertEqual(edit["look"]["style"], {"font_size": 60})
        self.assertEqual((edit["look"]["captions"], edit["look"]["preset"]), (True, "Mine"))
        self.assertTrue(edit["look"]["aesthetics"]["enabled"])
        # the clip without edit settings stays a plain clip; the converted one drops its edit block
        self.assertEqual([c["id"] for c in data["clips"]], ["a1", "b2"])
        self.assertNotIn("edit", data["clips"][0])
        self.assertEqual(V1["compose"]["mobile"], "footage/old - Compose.mp4")  # input untouched

    def test_already_upgraded_data_is_left_alone(self):
        data, changed = library.upgrade_song_data({"version": 2, "videos": []})
        self.assertFalse(changed)

    def test_loading_a_v1_file_upgrades_it_and_keeps_a_backup_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "old"
            folder.mkdir()
            (folder / "song.json").write_text(json.dumps(V1))
            song = library.Song(folder)
            self.assertTrue(song.upgraded)
            self.assertEqual(song.video_offset(song.default_video("youtube")), -0.04)
            song.save()
            self.assertEqual(json.loads((folder / "song.json.v1.bak").read_text())["version"], 1)
            self.assertEqual(json.loads((folder / "song.json").read_text())["version"], 2)
            library.Song(folder).save()  # a second save does not touch the backup
            self.assertEqual(json.loads((folder / "song.json.v1.bak").read_text())["version"], 1)


class TestVideosModel(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.song = add_song(Path(self.tmp.name), "song", compose={"mobile": "108x192"})

    def test_tags_are_slugs_and_unique(self):
        a = self.song.add_video("mobile", "FL Studio!")
        b = self.song.add_video("mobile", "FL Studio!")
        self.assertEqual((a["id"], b["id"]), ("mobile-fl-studio", "mobile-fl-studio-2"))
        with self.assertRaises(ValueError):
            self.song.add_video("mobile", "x", source="../../etc/passwd")
        with self.assertRaises(ValueError):
            self.song.add_video("tiktok", "x")

    def test_default_video_and_exports_naming(self):
        main = self.song.default_video("mobile")
        self.assertEqual(self.song.lyric_output(main).name, "song - lyrics.mp4")
        alt = self.song.add_video("mobile", "alt")
        self.assertEqual(self.song.lyric_output(alt).name, "song - alt - lyrics.mp4")
        self.assertEqual(self.song.edit_output(alt).name, "song - alt.mp4")
        self.assertIsNone(self.song.default_video("youtube"))

    def test_set_compose_creates_or_repoints_the_main_video(self):
        self.song.set_video_source(self.song.ensure_default_video("youtube"), "footage/a.mp4")
        self.assertEqual(self.song.default_video("youtube")["id"], "youtube-main")
        self.song.set_video_source(self.song.ensure_default_video("youtube"), "footage/b.mp4")
        self.assertEqual(len(self.song.videos()), 2)
        self.assertEqual(self.song.default_video("youtube")["source"], "footage/b.mp4")


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestVideoApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.addCleanup(use_project(self.root))
        self.song = add_song(self.root, "song", compose={"mobile": "108x192", "youtube": "192x108"})
        make_video(self.song.footage_dir / "alt.mp4", "108x192")
        self.client = TestClient(lyrics_sync_ui.app)
        self.base = "/api/library/songs/song"

    def test_create_list_patch_delete(self):
        r = self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "Alt Cut", "source": "footage/alt.mp4"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["video"]["id"], "mobile-alt-cut")
        self.assertEqual(r.json()["video"]["label"], "song · mobile · alt-cut")
        vids = {v["id"] for v in self.client.get(f"{self.base}/videos").json()["videos"]}
        self.assertEqual(vids, {"mobile-main", "youtube-main", "mobile-alt-cut"})
        r = self.client.patch(f"{self.base}/videos/mobile-alt-cut", json={"tag": "second"})
        self.assertEqual(r.json()["video"]["id"], "mobile-second")
        self.assertEqual(self.client.patch(f"{self.base}/videos/mobile-second", json={"tag": "main"}).status_code, 409)
        self.assertEqual(self.client.post(f"{self.base}/videos", json={"format": "mobile", "source": "../x.mp4"}).status_code, 400)
        self.assertEqual(self.client.post(f"{self.base}/videos", json={"format": "mobile", "source": "footage/none.mp4"}).status_code, 404)
        self.assertEqual(self.client.post(f"{self.base}/videos", json={"format": "bogus"}).status_code, 400)
        self.client.delete(f"{self.base}/videos/mobile-second")
        self.assertTrue((self.song.footage_dir / "alt.mp4").is_file())  # only the entry goes
        self.assertEqual(self.client.delete(f"{self.base}/videos/mobile-second").status_code, 404)

    def test_rename_is_refused_once_there_is_an_export(self):
        make_video(self.song.exports_dir("mobile") / "song - lyrics.mp4", "108x192")
        r = self.client.patch(f"{self.base}/videos/mobile-main", json={"tag": "new"})
        self.assertEqual(r.status_code, 409)

    def test_looks_are_per_video_and_merge(self):
        self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "b", "source": "footage/alt.mp4"})
        r = self.client.put(f"{self.base}/videos/mobile-main/look", json={"style": {"font_size": 99, "bogus": 1}, "captions": False})
        self.assertEqual(r.status_code, 200, r.text)
        look = r.json()["look"]
        self.assertEqual(look["style"]["font_size"], 99)
        self.assertNotIn("bogus", look["style"])
        self.assertNotIn("time_offset", look["style"])
        self.assertFalse(look["captions"])
        self.client.put(f"{self.base}/videos/mobile-main/look", json={"aesthetics": {"enabled": False, "ca_shift_px": 7}})
        got = self.client.get(f"{self.base}/videos/mobile-main/look").json()["look"]
        self.assertEqual((got["style"]["font_size"], got["aesthetics"]["ca_shift_px"], got["aesthetics"]["enabled"]), (99, 7, False))
        other = self.client.get(f"{self.base}/videos/mobile-b/look").json()
        self.assertNotEqual(other["look"]["style"], got["style"])
        self.assertEqual(self.client.put(f"{self.base}/videos/nope/look", json={}).status_code, 404)
        self.assertEqual(self.client.put(f"{self.base}/videos/mobile-main/look", json={"safe_area": {"top": "x"}}).status_code, 400)

    def test_new_video_can_start_from_another_look_or_a_preset(self):
        self.client.put(f"{self.base}/videos/mobile-main/look", json={"style": {"font_size": 77}})
        r = self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "copy", "look_from": "video:mobile-main"})
        self.assertEqual(r.json()["video"]["look"]["style"]["font_size"], 77)
        name = next(n for n, p in self.client.get("/api/presets").json().items() if p.get("aesthetics"))
        r = self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "pre", "look_from": f"preset:{name}"})
        self.assertEqual(r.json()["video"]["look"]["preset"], name)
        self.assertEqual(self.client.post(f"{self.base}/videos", json={"format": "mobile", "look_from": "preset:nope"}).status_code, 404)

    def test_requests_use_the_selected_videos_source_and_look(self):
        make_video(self.song.footage_dir / "alt.mp4", "216x384", seconds=2)
        self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "big", "source": "footage/alt.mp4"})
        self.assertEqual(self.client.get("/api/video/source/song", params={"video": "mobile-big"}).status_code, 200)
        self.assertEqual(self.client.get("/api/video/source/song", params={"video": "mobile-nope"}).status_code, 404)
        r = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-big", "time_sec": 0.5})
        self.assertEqual(r.status_code, 200, r.text)
        # the saved look decides when the request has none: effects off -> the picture is the plain frame
        self.client.put(f"{self.base}/videos/mobile-big/look", json={"aesthetics": {"enabled": False}, "safe_area": False})
        plain = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-big", "time_sec": 0.5,
                                                          "apply_fx": False})
        saved = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-big", "time_sec": 0.5})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.content, plain.content)
        # and switching them back on changes the picture
        self.client.put(f"{self.base}/videos/mobile-big/look", json={"aesthetics": {"enabled": True}})
        fx = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-big", "time_sec": 0.5})
        self.assertNotEqual(fx.content, plain.content)

    def test_offsets_and_snippet_sources_are_per_video(self):
        self.client.post(f"{self.base}/videos", json={"format": "mobile", "tag": "b", "source": "footage/alt.mp4"})
        self.client.put("/api/song-settings/song", json={"video": "mobile-b", "time_offset": 0.25})
        self.assertEqual(self.client.get("/api/song-settings/song", params={"video": "mobile-b"}).json()["time_offset"], 0.25)
        self.assertEqual(self.client.get("/api/song-settings/song", params={"video": "mobile-main"}).json()["time_offset"], 0.0)
        make_video(self.song.exports_dir("mobile") / "song - b - lyrics.mp4", "108x192")
        rows = self.client.get("/api/snippet-sources", params={"all": "true"}).json()["songs"]
        self.assertEqual([(r["video"], r["format"]) for r in rows], [("mobile-b", "mobile")])

    def test_job_list_has_only_running_renders(self):
        def mk(kind, status):
            job = lyrics_sync_ui.Job(kind, "song")
            job.status = status
            return job

        jobs = [mk("render", "running"), mk("preview", "queued"), mk("render", "completed"), mk("video-prepare", "running")]
        for j in jobs:
            lyrics_sync_ui.jobs[j.id] = j
        try:
            got = self.client.get("/api/jobs").json()["jobs"]
            self.assertEqual({g["id"] for g in got}, {jobs[0].id, jobs[1].id})
            self.assertEqual(self.client.get(f"/api/jobs/{jobs[2].id}").json()["status"], "completed")
        finally:
            for j in jobs:
                lyrics_sync_ui.jobs.pop(j.id, None)

    def test_edit_videos_are_framed_in_the_edit_tab_not_rendered_like_lyric_videos(self):
        make_video(self.song.footage_dir / "rec.mp4", "192x108")
        r = self.client.put("/api/edit-settings", json={"song": "song", "path": "footage/rec.mp4",
                                                         "settings": {"start": 0, "end": 1, "fx": True, "captions": False}})
        self.assertEqual(r.json()["video"], "mobile-rec")
        look = self.client.get(f"{self.base}/videos/mobile-rec/look").json()["look"]
        self.assertTrue(look["aesthetics"]["enabled"])  # the toggle lives in the video's look
        self.assertFalse(look["captions"])
        for url, body in (("/api/preview", {}), ("/api/render", {}), ("/api/align", {})):
            r = self.client.post(url, json={"song_name": "song", "video": "mobile-rec", **body})
            self.assertEqual(r.status_code, 400, (url, r.text))
            self.assertIn("edit video", r.json()["detail"])
        # the stage plays a framed copy: nothing to show until it is made
        self.assertEqual(self.client.get("/api/video/source/song", params={"video": "mobile-rec"}).status_code, 404)
        r = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-rec", "time_sec": 0.2})
        self.assertEqual(r.status_code, 404)
        prep = self.client.post("/api/video-prepare", json={"song": "song", "video": "mobile-rec"}).json()
        self.assertFalse(prep["ready"])
        self.assertIsNone(prep["offset"])  # no master / timings in this song
        self.assertIn("master", prep["offset_note"])
        self._wait(prep["job_id"])
        again = self.client.post("/api/video-prepare", json={"song": "song", "video": "mobile-rec"}).json()
        self.assertTrue(again["ready"])
        self.assertEqual(again["key"], prep["key"])
        self.assertEqual(self.client.get("/api/video/source/song", params={"video": "mobile-rec"}).status_code, 200)
        r = self.client.post("/api/fx-frame", json={"song_name": "song", "video": "mobile-rec", "time_sec": 0.2})
        self.assertEqual(r.status_code, 200, r.text)
        # asking again while the copy is being made joins that job: two jobs on one scratch file broke the export
        os.remove(next((self.root / ".content_tools" / "proxies" / "song").glob("mobile-rec-*.mp4")))
        running = lyrics_sync_ui.Job("video-prepare", "mobile-rec")
        running.status = "running"
        running.prepare_out = str(lyrics_sync_ui._framed_path(lyrics_sync_ui.song_or_404("song"),
                                                              lyrics_sync_ui.song_or_404("song").video("mobile-rec")))
        lyrics_sync_ui.jobs[running.id] = running
        joined = self.client.post("/api/video-prepare", json={"song": "song", "video": "mobile-rec"}).json()
        self.assertEqual(joined["job_id"], running.id)
        lyrics_sync_ui.jobs.pop(running.id)
        prep = self.client.post("/api/video-prepare", json={"song": "song", "video": "mobile-rec"}).json()
        self._wait(prep["job_id"])
        # a different crop is a different copy, the old one is cleaned up when the new one is made
        self.client.put("/api/edit-settings", json={"song": "song", "path": "footage/rec.mp4",
                                                     "settings": {"start": 0, "end": 1, "zoom": 2}})
        changed = self.client.post("/api/video-prepare", json={"song": "song", "video": "mobile-rec"}).json()
        self.assertNotEqual(changed["key"], prep["key"])
        self._wait(changed["job_id"])
        copies = list((self.root / ".content_tools" / "proxies" / "song").glob("mobile-rec-*.mp4"))
        self.assertEqual([c.stem for c in copies], [changed["key"]])
        # a look saved in the Look tab is what the Edit tab's frame uses without being told
        self.client.put(f"{self.base}/videos/mobile-rec/look", json={"style": {"font_size": 33}})
        rows = self.client.get("/api/edit-sources", params={"song": "song"}).json()["sources"]
        row = next(r for r in rows if r["name"] == "rec.mp4")
        self.assertEqual(row["settings"]["look"]["style"]["font_size"], 33)
        self.assertEqual(row["output_name"], "song - rec")

    def _wait(self, job_id):
        import time

        for _ in range(300):
            job = self.client.get(f"/api/jobs/{job_id}").json()
            if job["status"] in ("completed", "failed", "cancelled"):
                self.assertEqual(job["status"], "completed", job.get("message"))
                return job
            time.sleep(0.1)
        self.fail("job did not finish")

    def test_the_detected_reference_is_the_aligned_video(self):
        main = self.client.get(f"{self.base}/videos").json()["videos"]
        summary = {v["id"]: v for v in self.client.get("/api/library").json()["songs"][0]["videos"]}
        self.assertTrue(summary["mobile-main"]["reference"])
        self.assertFalse(summary["youtube-main"]["reference"])
        self.assertEqual(len(main), 2)
        r = self.client.post("/api/song-settings/song/detect-offset", json={"video": "mobile-main"})
        self.assertEqual(r.status_code, 400)  # this is the video the lyrics were timed on


if __name__ == "__main__":
    unittest.main()
