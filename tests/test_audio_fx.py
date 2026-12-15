"""The shared sound effects: reverb, delay, the low-pass sweep and the reverse swell."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import audio_fx

SR = audio_fx.SR


def tone(seconds, freq=440.0, amp=0.5):
    t = np.arange(int(seconds * SR)) / SR
    return audio_fx.stereo((amp * np.sin(2 * np.pi * freq * t)).astype(np.float32))


def burst(seconds, at=0.0, length=0.1, amp=0.8):
    x = np.zeros((int(seconds * SR), 2), np.float32)
    rng = np.random.default_rng(1)
    a, b = int(at * SR), int((at + length) * SR)
    x[a:b] = rng.standard_normal((b - a, 2)).astype(np.float32) * amp
    return x


def rms(x):
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


class TestReverbDelay(unittest.TestCase):
    def test_reverb_rings_on_after_the_sound(self):
        x = burst(1.0, 0.0, 0.1)
        wet = audio_fx.reverb_wet(x, seconds=1.5)
        self.assertGreater(len(wet), len(x))  # a tail
        self.assertGreater(rms(wet[SR:SR + SR // 2]), 0.001)  # still there a second after the burst
        self.assertLess(rms(wet[-SR // 10:]), rms(wet[SR // 10:SR // 5]))  # and dying away

    def test_delay_repeats_on_the_beat(self):
        x = burst(1.0, 0.0, 0.05)
        wet = audio_fx.delay_wet(x, time=0.25, feedback=0.6)
        e = [rms(wet[int(k * 0.25 * SR):int(k * 0.25 * SR) + int(0.04 * SR)]) for k in range(1, 4)]
        self.assertTrue(e[0] > e[1] > e[2] > 0)
        self.assertLess(rms(wet[int(0.1 * SR):int(0.2 * SR)]), e[0] / 5)  # silence between the repeats

    def test_no_delay_when_off(self):
        self.assertEqual(float(np.abs(audio_fx.delay_wet(burst(0.5), feedback=0.0)).max()), 0.0)


class TestSweep(unittest.TestCase):
    def test_a_low_pass_sweep_darkens_then_closes(self):
        n = 4.0
        x = tone(n, 8000.0)  # a bright tone: only audible while the cutoff is above it
        y = audio_fx.lowpass_sweep(x)
        self.assertEqual(len(y), len(x))
        early, late = rms(y[:SR // 2]), rms(y[-SR // 2:])
        self.assertGreater(early, 0.8 * rms(x[:SR // 2]))  # starts open
        self.assertLess(late, 0.02 * rms(x))  # ends closed
        # a bass tone survives longer than the bright one
        b = audio_fx.lowpass_sweep(tone(n, 100.0))
        self.assertGreater(rms(b[int(2.6 * SR):int(3.0 * SR)]), 5 * rms(y[int(2.6 * SR):int(3.0 * SR)]))

    def test_fade_out_sweep_ends_in_silence_and_keeps_the_length(self):
        out = audio_fx.fade_out_sweep(tone(3.0, 1000.0), reverb=0.4, delay=0.3)
        self.assertEqual(len(out), 3 * SR)
        self.assertGreater(rms(out[:SR // 4]), 0.1)
        self.assertLess(rms(out[-SR // 10:]), 0.001)


class TestSwell(unittest.TestCase):
    def test_the_swell_builds_up_to_the_start_of_the_clip(self):
        head = tone(3.0, 330.0, 0.5)
        pre = audio_fx.reverse_swell(head, tail_seconds=1.5, reverb=0.8, delay=0.4)
        self.assertGreater(len(pre), SR)
        self.assertLessEqual(len(pre), int(1.5 * SR))
        quarter = len(pre) // 4
        self.assertLess(rms(pre[:quarter]), rms(pre[2 * quarter:3 * quarter]))  # it grows
        self.assertGreater(rms(pre[2 * quarter:3 * quarter]), 0.02)
        self.assertGreater(rms(pre[3 * quarter:]), rms(pre[2 * quarter:3 * quarter]))  # it crests at the clip's start
        # no dip before the song: the last moments are at the level the clip begins at (-4 dB by default)
        want = rms(head[:int(0.3 * SR)]) * 10 ** (-4.0 / 20.0)
        self.assertAlmostEqual(rms(pre[-int(0.3 * SR):]), want, delta=0.1 * want)

    def test_a_silent_clip_has_no_swell(self):
        self.assertEqual(len(audio_fx.reverse_swell(np.zeros((SR * 3, 2), np.float32))), 0)


class TestMix(unittest.TestCase):
    def test_mix_at_clips_to_the_base(self):
        base = np.zeros((10, 2), np.float32)
        audio_fx.mix_at(base, np.ones((6, 2), np.float32), 7)
        self.assertEqual(base[:, 0].tolist(), [0, 0, 0, 0, 0, 0, 0, 1, 1, 1])
        audio_fx.mix_at(base, np.ones((4, 2), np.float32), -2, 0.5)
        self.assertEqual(base[:2, 0].tolist(), [0.5, 0.5])


if __name__ == "__main__":
    unittest.main()
