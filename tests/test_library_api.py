"""The /api/library endpoints behind the Songs tab."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import add_song, make_video, use_project

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestLibraryApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(use_project(self.root))
        self.client = TestClient(lyrics_sync_ui.app)

    def test_create_song_with_lyrics_then_list(self):
        r = self.client.post("/api/library/songs", json={"name": "new song", "lyrics": "[Verse]\nhola\nchao\n",
                                                          "release_text": "01.01.2027"})
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertTrue(d["lyrics"] and not d["master"])
        self.assertIn("hola", d["lyrics_text"])
        self.assertEqual(d["release_text"], "01.01.2027")
        self.assertEqual([s["name"] for s in self.client.get("/api/library").json()["songs"]], ["new song"])
        self.assertEqual(self.client.post("/api/library/songs", json={"name": "new song"}).status_code, 409)
        self.assertEqual(self.client.post("/api/library/songs", json={"name": "///"}).status_code, 400)

    def test_clear_cache_removes_only_what_is_unused(self):
        add_song(self.root, "a")
        keep = self.root / "songs" / "a" / "exports" / "mobile"
        keep.mkdir(parents=True)
        (keep / "a - lyrics.mp4").write_bytes(b"x" * 10)
        data = self.root / ".content_tools"
        for rel, size in (("previews/p1.mp4", 100), ("proxies/a/v.mp4", 200), ("trash/old.mp4", 300)):
            f = data / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"x" * size)
        dup = self.root / "inbox" / "_duplicates"
        dup.mkdir(parents=True, exist_ok=True)
        (dup / "d.mp4").write_bytes(b"x" * 400)
        part = self.root / "songs" / "a" / "x.mp4.part"
        part.write_bytes(b"x" * 50)
        # never the real Trash: move into a folder of this test instead
        binned = self.root / "system-trash"
        binned.mkdir()
        fake = mock.patch("routes_library.send2trash", lambda f: Path(f).rename(binned / Path(f).name))
        fake.start()
        self.addCleanup(fake.stop)
        got = self.client.get("/api/cleanup").json()
        self.assertEqual(got["total_bytes"], 1050)
        self.assertEqual(self.client.post("/api/cleanup", json={"keys": ["nope"]}).status_code, 400)
        r = self.client.post("/api/cleanup", json={"keys": ["previews", "partial"]}).json()
        self.assertEqual(r["moved_bytes"], 150)
        self.assertTrue((data / "proxies/a/v.mp4").exists() and (dup / "d.mp4").exists())
        r = self.client.post("/api/cleanup", json={}).json()
        self.assertEqual(r["moved_bytes"], 900)
        self.assertFalse((data / "trash/old.mp4").exists() or (dup / "d.mp4").exists())
        self.assertTrue((keep / "a - lyrics.mp4").exists())
        self.assertEqual(sorted(f.name for f in binned.rglob("*") if f.is_file()),
                         ["d.mp4", "old.mp4", "p1.mp4", "v.mp4", "x.mp4.part"])
        self.assertEqual(self.client.get("/api/cleanup").json()["total_bytes"], 0)

    def test_lyrics_are_validated_and_saved(self):
        add_song(self.root, "a")
        r = self.client.put("/api/library/songs/a/lyrics", json={"text": "[Verse]\none\ntwo\n"})
        self.assertEqual((r.status_code, r.json()["lines"]), (200, 2))
        self.assertEqual(self.client.get("/api/library/songs/a").json()["lyrics_text"], "[Verse]\none\ntwo\n")
        self.assertEqual(self.client.put("/api/library/songs/a/lyrics", json={}).status_code, 400)

    def test_upload_streams_to_disk_and_never_overwrites(self):
        add_song(self.root, "a")
        r = self.client.put("/api/library/songs/a/upload?role=footage&filename=take.mp4", content=b"v" * 5000)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.root / "songs/a/footage/take.mp4").read_bytes(), b"v" * 5000)
        again = self.client.put("/api/library/songs/a/upload?role=footage&filename=take.mp4", content=b"x")
        self.assertEqual(again.status_code, 409)
        self.assertEqual((self.root / "songs/a/footage/take.mp4").read_bytes(), b"v" * 5000)
        # the master takes the song's name and is recorded in song.json
        r = self.client.put("/api/library/songs/a/upload?role=master&filename=whatever.wav", content=b"RIFF")
        self.assertTrue(r.json()["master"])
        self.assertTrue((self.root / "songs/a/a.wav").is_file())
        # replacing it needs overwrite=true and keeps the old one in the trash
        self.client.put("/api/library/songs/a/upload?role=master&filename=n.wav&overwrite=true", content=b"NEW!")
        self.assertEqual((self.root / "songs/a/a.wav").read_bytes(), b"NEW!")
        self.assertEqual(len(list((self.root / ".content_tools/trash").glob("*"))), 1)
        self.assertEqual(list((self.root / "songs/a").rglob("*.part*")), [])

    def test_upload_rejects_bad_names_and_types(self):
        add_song(self.root, "a")
        # a traversal name is reduced to its last part and lands inside footage/
        r = self.client.put("/api/library/songs/a/upload?role=footage&filename=../../x.mp4", content=b"x")
        self.assertEqual(r.status_code, 200)
        self.assertTrue((self.root / "songs/a/footage/x.mp4").is_file())
        (self.root / "songs/a/footage/x.mp4").unlink()
        for url in ("role=footage&filename=notes.txt",
                    "role=master&filename=x.mp4", "role=nope&filename=x.mp4", "role=footage&filename=.hidden.mp4"):
            r = self.client.put(f"/api/library/songs/a/upload?{url}", content=b"x")
            self.assertIn(r.status_code, (400, 409), url)
        self.assertFalse((self.root / "x.mp4").exists())
        self.assertFalse((self.root / "songs" / "x.mp4").exists())

    def test_inbox_import_and_unlink_round_trip(self):
        add_song(self.root, "a")
        make_video(self.root / "inbox" / "recordings" / "r.mp4", "192x108")
        lib = self.client.get("/api/library").json()
        self.assertEqual([i["path"] for i in lib["inbox"]], ["recordings/r.mp4"])
        # the list is instant: ffmpeg has not looked at the new video yet, /api/library/inbox fills it in
        self.assertTrue(lib["inbox"][0]["pending"])
        self.assertNotIn("guess", lib["inbox"][0])
        full = self.client.get("/api/library/inbox").json()["inbox"]
        self.assertEqual(full[0]["guess"], "recording")
        self.assertNotIn("pending", full[0])
        self.assertNotIn("pending", self.client.get("/api/library").json()["inbox"][0])  # now cached
        r = self.client.post("/api/library/songs/a/import", json={"path": "recordings/r.mp4", "role": "footage"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue((self.root / "songs/a/footage/r.mp4").is_file())
        self.assertFalse((self.root / "inbox/recordings/r.mp4").exists())
        self.assertEqual(r.json()["footage"][0]["role"], "untracked")
        d = self.client.post("/api/library/songs/a/clips", json={"file": "footage/r.mp4", "label": "take"}).json()
        clip = d["footage"][0]["clip"]
        self.assertEqual((d["footage"][0]["role"], clip["label"]), ("clip", "take"))
        d = self.client.delete(f"/api/library/songs/a/clips/{clip['id']}").json()
        self.assertEqual(d["footage"], [])
        self.assertTrue((self.root / "inbox/r.mp4").is_file())

    def test_import_replaces_a_file_that_is_already_there(self):
        add_song(self.root, "a")
        (self.root / "songs/a/footage").mkdir(parents=True, exist_ok=True)
        (self.root / "songs/a/footage/r.mp4").write_bytes(b"old")
        (self.root / "inbox").mkdir(exist_ok=True)
        (self.root / "inbox/r.mp4").write_bytes(b"new")
        body = {"path": "r.mp4", "role": "footage"}
        r = self.client.post("/api/library/songs/a/import", json=body)
        self.assertEqual(r.status_code, 409)
        self.assertEqual((self.root / "songs/a/footage/r.mp4").read_bytes(), b"old")
        r = self.client.post("/api/library/songs/a/import", json={**body, "overwrite": True})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual((self.root / "songs/a/footage/r.mp4").read_bytes(), b"new")
        self.assertFalse((self.root / "inbox/r.mp4").exists())
        trashed = list((self.root / ".content_tools/trash").glob("* - r.mp4"))
        self.assertEqual([t.read_bytes() for t in trashed], [b"old"])

    def test_inbox_paths_cannot_escape(self):
        add_song(self.root, "a")
        (self.root / "secret.mp4").write_bytes(b"x")
        for bad in ("../secret.mp4", "/etc/passwd", ""):
            r = self.client.post("/api/library/songs/a/import", json={"path": bad})
            self.assertEqual(r.status_code, 404, bad)
        self.assertEqual(self.client.get("/api/library/inbox-media", params={"path": "../secret.mp4"}).status_code, 404)

    def test_compose_assignment_and_media_streaming(self):
        s = add_song(self.root, "a", compose={"mobile": "108x192"})
        make_video(s.footage_dir / "other.mp4", "192x108")
        r = self.client.put("/api/library/songs/a/compose", json={"format": "youtube", "path": "footage/other.mp4"})
        self.assertEqual(r.json()["compose"]["youtube"], "footage/other.mp4")
        self.assertEqual(self.client.get("/api/songs", params={"format": "youtube"}).json()["songs"][0]["video_path"],
                         str((s.footage_dir / "other.mp4").resolve()))
        self.assertEqual(self.client.put("/api/library/songs/a/compose",
                                         json={"format": "youtube", "path": "../x.mp4"}).status_code, 400)
        self.assertEqual(self.client.get("/api/library/media",
                                         params={"song": "a", "path": "footage/other.mp4"}).status_code, 200)
        for bad in ("../../etc/passwd", "song.json", "footage/nope.mp4"):
            self.assertIn(self.client.get("/api/library/media", params={"song": "a", "path": bad}).status_code,
                          (400, 404), bad)

    def test_trash_file_and_song_never_erase(self):
        s = add_song(self.root, "a", master=True, compose={"mobile": "108x192"})
        d = self.client.delete("/api/library/songs/a/files", params={"path": "a.wav"}).json()
        self.assertFalse(d["master"])
        self.assertFalse((s.folder / "a.wav").exists())
        self.assertEqual(len(list((self.root / ".content_tools/trash").glob("*a.wav"))), 1)
        self.assertEqual(self.client.delete("/api/library/songs/a/files", params={"path": "song.json"}).status_code, 404)
        self.assertEqual(self.client.delete("/api/library/songs/a").status_code, 200)
        self.assertFalse(s.folder.exists())
        self.assertEqual(self.client.get("/api/library").json()["songs"], [])
        self.assertEqual(len(list((self.root / ".content_tools/trash").glob("*"))), 2)

    def test_patch_release_text_and_aliases(self):
        add_song(self.root, "a")
        d = self.client.patch("/api/library/songs/a", json={"release_text": " 5.5.2027 ", "aliases": ["b", " "]}).json()
        self.assertEqual((d["release_text"], d["aliases"]), ("5.5.2027", ["b"]))
        self.assertEqual(self.client.get("/api/library/songs/b").status_code, 200)  # found by alias


if __name__ == "__main__":
    unittest.main()
