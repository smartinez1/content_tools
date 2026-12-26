"""The hook intro (intro.py) and the intro settings shared by Edit exports and Snippets."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import brand
import intro
from editor import normalise_settings
from media import duration, find_ffmpeg
from snippets import SnippetConfig


class TestTiming(unittest.TestCase):
    def test_length_sits_on_whole_beats(self):
        settings = brand.clean_settings({"hook_seconds": 1.5})
        self.assertAlmostEqual(intro.hook_seconds(settings, 160.0), 1.5)  # four beats
        self.assertAlmostEqual(intro.hook_seconds(settings, 100.0), 1.8)  # three beats
        self.assertEqual(intro.hook_seconds(settings, None), 1.5)

    def test_never_more_than_three_cuts_a_second(self):
        for bpm in (None, 90.0, 160.0, 240.0):
            times = intro.shot_times(4.0, 8, bpm) + [4.0]
            self.assertGreaterEqual(min(np.diff(times)), intro.MIN_SHOT - 1e-6, (bpm, times))

    def test_settings_are_clamped_and_styles_checked(self):
        s = brand.clean_settings({"hook_seconds": 60, "hook_shots": 0, "hook_countdown": 0})
        self.assertEqual((s["hook_seconds"], s["hook_shots"], s["hook_countdown"]), (4.0, 1, False))
        self.assertEqual(normalise_settings({"intro_style": "nope"}, {"duration": 5})["intro_style"], "logo")
        self.assertEqual(SnippetConfig.from_dict({"intro": "nope"}).intro, "hook")
        self.assertEqual(SnippetConfig.from_dict({"intro": "none"}).intro, "none")


class TestRender(unittest.TestCase):
    def test_moves_from_the_first_frame_and_lands_on_the_clips_first_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            subprocess.run([find_ffmpeg(), "-hide_banner", "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc=size=216x384:rate=30:duration=3", "-pix_fmt", "yuv420p", str(clip)], check=True)
            settings = brand.clean_settings({"hook_seconds": 1.5})
            args = {"clip": clip, "teaser": (clip, 0.0, 3.0), "settings": settings, "text": "wait for it (希望)",
                    "logo": None, "width": 216, "height": 384, "fps": 30.0, "seconds": 1.5, "bpm": 160.0}
            frames = list(intro.hook_frames(**args))
            self.assertEqual(len(frames), 45)
            self.assertGreater(float(frames[0].mean()), 20.0)  # no fade up from black
            opening = intro._first_frame(clip, 216, 384)
            self.assertLess(float(np.abs(frames[-1].astype(int) - opening.astype(int)).mean()), 8.0)
            out = brand.render_hook(Path(tmp) / "hook.mp4", **args)
            self.assertAlmostEqual(duration(out), 1.5, delta=0.1)


if __name__ == "__main__":
    unittest.main()
