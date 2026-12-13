import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import drive_sync
import library

STAMP = "20260101-000000"


class LayoutTests(unittest.TestCase):
    def test_ensure_layout_creates_then_leaves_alone(self):
        with tempfile.TemporaryDirectory() as d:
            lib = library.Library(Path(d) / "new")
            made = lib.ensure_layout()
            self.assertEqual(len(made), 3)
            for p in (lib.songs_dir, lib.inbox_dir, lib.data_dir / "brand"):
                self.assertTrue(p.is_dir())
            (lib.songs_dir / "keep.txt").write_text("x")
            self.assertEqual(lib.ensure_layout(), [])
            self.assertTrue((lib.songs_dir / "keep.txt").exists())


class ArgsTests(unittest.TestCase):
    def test_push(self):
        a = drive_sync.rclone_args("push", Path("/p"), "gdrive:lib/", stamp=STAMP)
        self.assertEqual(a[:4], ["rclone", "sync", "/p", "gdrive:lib"])
        self.assertIn("--update", a)
        self.assertEqual(a[a.index("--backup-dir") + 1], f"gdrive:lib-trash/{STAMP}")
        self.assertEqual(a[a.index("--filter-from") + 1], str(drive_sync.FILTER_FILE))
        self.assertNotIn("--dry-run", a)

    def test_pull_backs_up_inside_the_excluded_trash(self):
        a = drive_sync.rclone_args("pull", Path("/p"), "gdrive:lib", dry_run=True, stamp=STAMP)
        self.assertEqual(a[2:4], ["gdrive:lib", "/p"])
        backup = a[a.index("--backup-dir") + 1]
        self.assertEqual(backup, str(Path("/p/.content_tools/trash") / f"sync-{STAMP}"))
        self.assertIn("--dry-run", a)
        self.assertIn("- /.content_tools/trash/**", drive_sync.FILTER_FILE.read_text())

    def test_bad_action(self):
        with self.assertRaises(ValueError):
            drive_sync.rclone_args("both", Path("/p"), "x:y")


class MissingRcloneTests(unittest.TestCase):
    def test_clear_message_and_exit_code(self):
        with mock.patch.object(drive_sync, "find_rclone", return_value=None):
            with self.assertRaises(SystemExit) as ctx:
                drive_sync.main(["push", "--root", tempfile.gettempdir()])
        self.assertEqual(ctx.exception.code, 2)


@unittest.skipUnless(shutil.which("rclone"), "rclone is not installed")
class FilterTests(unittest.TestCase):
    def test_what_is_synced(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            keep = ["songs/a/song.json", "songs/a/exports/x.mp4", "inbox/r/rec.mp4", "pics/p.jpg", "AGENTS.md",
                    ".content_tools/brand/brand.json", ".content_tools/presets.json"]
            drop = [".content_tools/previews/p.mp4", ".content_tools/proxies/x.mp4", ".content_tools/trash/t.wav",
                    ".content_tools/beats/b.json", "songs/a/exports/x.part.mp4", "songs/.DS_Store",
                    "content_tools/lyrics_sync.py", ".claude/x.json"]
            for rel in keep + drop:
                f = root / rel
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("x")
            out = subprocess.run(["rclone", "lsf", "-R", "--files-only", "--filter-from", str(drive_sync.FILTER_FILE),
                                  str(root)], capture_output=True, text=True, check=True).stdout.split("\n")
            self.assertEqual(sorted(p for p in out if p), sorted(keep))


if __name__ == "__main__":
    unittest.main()
