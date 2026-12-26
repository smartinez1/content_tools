"""The song's sound around the logo cards: reverse swell in, low-pass sweep out."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import make_video

import audio_fx
import brand
import media
from lyrics_sync import find_ffmpeg

SR = audio_fx.SR


def rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


class TestFinishSound(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.intro = make_video(d / "intro.mp4", "108x192", seconds=2, rate=15, freq=880)
        self.clip = make_video(d / "clip.mp4", "108x192", seconds=4, rate=15, freq=440)
        self.outro = d / "outro.mp4"  # a silent end card (no tag on it)
        subprocess.run([find_ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=108x192:rate=15:duration=3",
                        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(self.outro)], check=True)
        self.d = d
        self.settings = brand.clean_settings(None)

    def wrap(self, blend=0.5):
        wrapped = self.d / "wrapped.mp4"
        brand.wrap_clip(self.clip, wrapped, width=108, height=192, fps=15.0, seconds=4.0,
                        intro_video=self.intro, outro_video=self.outro, blend=blend)
        return wrapped

    def tail(self, seconds=3.0):
        t = np.arange(int(seconds * SR)) / SR
        return audio_fx.stereo((0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32))

    def test_layout_matches_the_cross_fades(self):
        b, starts = brand.piece_layout([2.0, 4.0, 3.0], [0.5, 0.5])
        self.assertEqual(b, [0.5, 0.5])
        self.assertEqual(starts, [0.0, 1.5, 5.0])
        self.assertEqual(brand.piece_layout([2.0, 4.0], [0.0]), ([0.0], [0.0, 2.0]))
        self.assertEqual(brand.piece_layout([0.4, 4.0], [0.8])[0], [0.2])  # never more than half of the shortest piece

    def test_the_song_sinks_to_silence_under_the_end_card(self):
        wrapped = self.wrap()
        out = self.d / "final.mp4"
        brand.finish_sound(wrapped, out, clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                           settings={**self.settings, "swell_seconds": 0}, bpm=120.0, tail=self.tail(2.5))
        self.assertAlmostEqual(media.duration(out), media.duration(wrapped), delta=0.15)
        y = media.decode_stereo(out, SR)
        total = len(y) / SR
        plain = media.decode_stereo(wrapped, SR)
        # right before the end card the song is still playing at full level
        self.assertGreater(rms(y[int(4.9 * SR):int(5.0 * SR)]), 0.05)
        # ... and under the silent end card it sinks away to nothing, where the plain cross-fade had already dropped it
        self.assertLess(rms(y[-int(0.2 * SR):]), 0.02)
        self.assertGreater(rms(y[int(5.4 * SR):int(5.8 * SR)]), rms(plain[int(5.4 * SR):int(5.8 * SR)]) * 1.5)  # it lasts longer
        self.assertAlmostEqual(total, 8.0, delta=0.1)

    def test_the_swell_leads_into_the_clip(self):
        wrapped = self.wrap()
        with_swell = self.d / "swell.mp4"
        without = self.d / "plain.mp4"
        s = {**self.settings, "outro_sweep": False}
        brand.finish_sound(wrapped, with_swell, clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                           settings={**s, "swell_seconds": 1.5}, bpm=120.0, tail=None)
        brand.finish_sound(wrapped, without, clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                           settings={**s, "swell_seconds": 0}, bpm=120.0, tail=None)
        a, b = media.decode_stereo(with_swell, SR), media.decode_stereo(without, SR)
        # the clip starts 1.5 s in (2 s intro - 0.5 s blend); the swell is the 440 Hz clip played backwards before that
        n = int(1.2 * SR)
        window = slice(int(0.1 * SR), int(0.1 * SR) + n)
        self.assertGreater(rms(a[window] - b[:len(a)][window]), 0.005)
        # and it builds: louder just before the clip than at the start of the intro
        self.assertGreater(rms(a[int(1.2 * SR):int(1.5 * SR)] - b[int(1.2 * SR):int(1.5 * SR)]),
                           rms(a[int(0.1 * SR):int(0.4 * SR)] - b[int(0.1 * SR):int(0.4 * SR)]))

    def test_the_swell_length_and_the_card_length_follow_the_settings(self):
        wrapped = self.wrap()
        s = {**self.settings, "outro_sweep": False, "swell_reverb": 80}
        outs = {}
        for secs in (0.4, 1.4):
            outs[secs] = self.d / f"s{secs}.mp4"
            brand.finish_sound(wrapped, outs[secs], clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                               settings={**s, "swell_seconds": secs}, bpm=120.0, tail=None)
        plain = self.d / "p.mp4"
        brand.finish_sound(wrapped, plain, clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                           settings={**s, "swell_seconds": 0}, bpm=120.0, tail=None)
        base = media.decode_stereo(plain, SR)
        early = slice(int(0.7 * SR), int(1.05 * SR))  # ahead of the clip (it starts at 1.5 s)
        short = media.decode_stereo(outs[0.4], SR)
        long = media.decode_stereo(outs[1.4], SR)
        self.assertLess(rms(short[early] - base[early]), 0.001)  # a 0.4 s swell (from 1.1 s) has not started yet
        self.assertGreater(rms(long[early] - base[early]), 0.003)  # a 1.4 s one (from 0.1 s) is already building
        d_in, d_out = brand.card_seconds(self.settings, 0.0, "start", True, True, outro_min=5.0)
        self.assertEqual(d_out, 5.0)

    def test_the_sweep_range_is_configurable(self):
        wrapped = self.wrap()
        gentle = self.d / "g.mp4"
        brand.finish_sound(wrapped, gentle, clip=self.clip, intro=self.intro, outro=self.outro, blend=0.5,
                           settings={**self.settings, "swell_seconds": 0, "outro_from_hz": 4000.0, "outro_to_hz": 500.0},
                           bpm=120.0, tail=self.tail(2.5))
        y = media.decode_stereo(gentle, SR)
        # the filter only closes down to 500 Hz: the 440 Hz test tone is gone before the end all the same (below the cutoff it
        # survives, so this one keeps sounding where the 20 Hz sweep would have silenced it)
        self.assertGreater(rms(y[int(7.2 * SR):int(7.5 * SR)]), 0.001)

    def test_nothing_to_do_without_the_effects(self):
        s = {**self.settings, "swell_seconds": 0, "outro_sweep": False}
        self.assertFalse(brand.sound_effects_wanted(s, True, True, True))
        self.assertTrue(brand.sound_effects_wanted({**s, "swell_seconds": 1.0}, True, False, False))
        self.assertFalse(brand.sound_effects_wanted({**s, "swell_seconds": 1.0}, False, True, True))  # no intro card
        self.assertTrue(brand.sound_effects_wanted({**s, "outro_sweep": True}, False, True, True))
        self.assertFalse(brand.sound_effects_wanted({**s, "outro_sweep": True}, False, True, False))  # nothing to carry on


class TestTagEffects(unittest.TestCase):
    def test_delay_is_synced_to_the_tempo(self):
        self.assertAlmostEqual(brand.delay_seconds(120.0), 0.375)  # a dotted eighth at 120
        self.assertAlmostEqual(brand.delay_seconds(150.0), 0.3)
        self.assertEqual(brand.delay_seconds(None), 0.375)
        self.assertEqual(brand.delay_seconds(30.0), 0.7)  # clamped

    def test_reverb_and_delay_make_the_tag_ring_on(self):
        from test_brand import make_tag

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tag = make_tag(tmp / "tag.wav", seconds=1.0)
            base = {"fade_out": 0, "auto_level": False, "level_db": 0, "match_tempo": False}
            dry = brand.process_tag(tag, tmp / "a.wav", {**base}, None, None)
            wet = brand.process_tag(tag, tmp / "b.wav", {**base, "reverb": 60, "delay": 50}, None, None)
            self.assertAlmostEqual(dry["seconds"], 1.0, delta=0.1)
            self.assertGreater(wet["seconds"], dry["seconds"] + 1.0)  # a tail and echoes after the tone
            y = media.decode_stereo(tmp / "b.wav", SR)
            self.assertGreater(rms(y[int(1.3 * SR):int(1.6 * SR)]), 0.003)  # still sounding after the tone ended


if __name__ == "__main__":
    unittest.main()
