"""The /api/drive endpoints behind the Songs tab's Google Drive card (rclone is mocked)."""

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import use_project

try:
    from fastapi.testclient import TestClient

    import drive_sync
    import lyrics_sync_ui
except Exception:
    TestClient = None


def wait_job(client, job_id, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("completed", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError("job did not finish")


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestDriveApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(use_project(self.root))
        self.client = TestClient(lyrics_sync_ui.app)

    def patch_rclone(self, signed_in=True, installed=True):
        for p in (mock.patch.object(drive_sync, "find_rclone", return_value="/bin/rclone" if installed else None),
                  mock.patch.object(drive_sync, "signed_in", return_value=signed_in)):
            p.start()
            self.addCleanup(p.stop)

    def test_state(self):
        self.patch_rclone(signed_in=False)
        d = self.client.get("/api/drive").json()
        self.assertTrue(d["rclone"])
        self.assertFalse(d["signed_in"])
        self.assertEqual(d["root"], str(self.root))

    def test_needs_rclone_and_a_sign_in(self):
        self.patch_rclone(installed=False)
        self.assertEqual(self.client.post("/api/drive/push", json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/drive/signin").status_code, 400)
        self.addCleanup(mock.patch.stopall)
        mock.patch.stopall()
        self.patch_rclone(signed_in=False)
        r = self.client.post("/api/drive/push", json={})
        self.assertEqual(r.status_code, 400)
        self.assertIn("Sign in", r.json()["detail"])
        self.assertEqual(self.client.post("/api/drive/nope", json={}).status_code, 404)

    def test_push_runs_rclone_and_reports_progress(self):
        self.patch_rclone()
        seen = {}

        def fake(args, on_line, cancel_check=lambda: False):
            seen["args"] = args
            on_line("2026/12/13 13:00:00 NOTICE: 1.0 GiB / 4.0 GiB, 25%, 10 MiB/s, ETA 5m")
            return 0

        with mock.patch.object(drive_sync, "run_streaming", fake):
            job = wait_job(self.client, self.client.post("/api/drive/push", json={"dry_run": True}).json()["job_id"])
        self.assertEqual(job["status"], "completed", job)
        self.assertEqual(seen["args"][:2], ["rclone", "sync"])
        self.assertIn("--dry-run", seen["args"])
        self.assertNotIn("--progress", seen["args"])
        self.assertTrue((self.root / "songs").is_dir())  # the layout is created

    def test_failure_is_reported(self):
        self.patch_rclone()
        with mock.patch.object(drive_sync, "run_streaming", lambda *a, **k: 3):
            job = wait_job(self.client, self.client.post("/api/drive/pull", json={}).json()["job_id"])
        self.assertEqual(job["status"], "failed")
        self.assertIn("code 3", job["error"])

    def test_status_counts_both_directions(self):
        self.patch_rclone()
        with mock.patch.object(drive_sync, "count_changes", side_effect=[(5, 0), (2, 1)]):
            job = wait_job(self.client, self.client.post("/api/drive/status", json={}).json()["job_id"])
        self.assertEqual(job["result"], {"push": [5, 0], "pull": [2, 1]})

    def test_one_job_at_a_time(self):
        self.patch_rclone()
        gate = threading.Event()

        def slow(args, on_line, cancel_check=lambda: False):
            gate.wait(5)
            return 0

        with mock.patch.object(drive_sync, "run_streaming", slow):
            first = self.client.post("/api/drive/push", json={}).json()["job_id"]
            self.assertEqual(self.client.post("/api/drive/pull", json={}).status_code, 409)
            gate.set()
            self.assertEqual(wait_job(self.client, first)["status"], "completed")


class TestStatsPercent(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(drive_sync.stats_percent("1 GiB / 4 GiB, 25%, 10 MiB/s"), 25.0)
        self.assertIsNone(drive_sync.stats_percent("Transferred: nothing yet"))


if __name__ == "__main__":
    unittest.main()
