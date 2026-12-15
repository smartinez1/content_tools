"""audio_fx: the sound effects shared by everything that wraps a clip in the logo cards (Edit exports, Snippets)
and by the producer tag: a real reverb, a tempo-synced delay, a low-pass sweep and the reverse-reverb swell.

Everything works on float32 arrays shaped ``(samples, 2)`` (stereo) at ``SR`` and returns new arrays. The
``*_wet`` functions return only the effect (no dry signal) and are longer than their input by the tail, so the
caller decides how much to mix in.
"""

from __future__ import annotations

import math

import numpy as np
from scipy import signal

SR = 48000


def stereo(x: np.ndarray) -> np.ndarray:
    x = np.asarray(x, dtype=np.float32)
    if x.ndim == 1:
        x = np.stack([x, x], axis=1)
    return x


def _pad_to(x: np.ndarray, n: int) -> np.ndarray:
    return x if len(x) >= n else np.concatenate([x, np.zeros((n - len(x), x.shape[1]), np.float32)])


def mix_at(base: np.ndarray, part: np.ndarray, at: int, gain: float | np.ndarray = 1.0) -> np.ndarray:
    """``part`` (times ``gain``) added to ``base`` from sample ``at`` (negative = it starts before 0); ``base`` keeps
    its length."""
    part = part * (gain[:, None] if isinstance(gain, np.ndarray) else gain)
    if at < 0:
        part, at = part[-at:], 0
    n = max(0, min(len(part), len(base) - at))
    if n:
        base[at:at + n] += part[:n]
    return base


def reverb_wet(x: np.ndarray, sr: int = SR, seconds: float = 1.8, damping: float = 0.5, predelay: float = 0.02,
               seed: int = 3) -> np.ndarray:
    """The reverberation of ``x`` only: a stereo impulse response of decaying noise (60 dB down after ``seconds``)
    that gets darker as it decays (``damping`` 0-1). Same loudness as the input for noise-like sound."""
    x = stereo(x)
    n_ir = max(16, int(seconds * sr))
    rng = np.random.default_rng(seed)
    t = np.arange(n_ir) / sr
    ir = rng.standard_normal((n_ir, 2)).astype(np.float32) * np.exp(-6.9078 * t / seconds)[:, None].astype(np.float32)
    dark = signal.sosfilt(signal.butter(2, 2500, "low", fs=sr, output="sos"), ir, axis=0)
    mix = np.clip(t / seconds * (0.4 + damping), 0.0, 1.0)[:, None]
    ir = ir * (1 - mix) + dark * mix
    ir = np.concatenate([np.zeros((int(predelay * sr), 2), np.float32), ir.astype(np.float32)])
    ir /= np.sqrt((ir ** 2).sum(axis=0, keepdims=True)) + 1e-9
    return np.stack([signal.fftconvolve(x[:, c], ir[:, c]) for c in (0, 1)], axis=1).astype(np.float32)


def delay_wet(x: np.ndarray, sr: int = SR, time: float = 0.375, feedback: float = 0.5, damping_hz: float = 4500.0,
              pingpong: bool = True) -> np.ndarray:
    """The echoes of ``x`` only: repeats every ``time`` seconds, each ``feedback`` times quieter and duller, bouncing
    between left and right, until they are 40 dB down."""
    x = stereo(x)
    d = int(time * sr)
    if d <= 0 or feedback <= 0:
        return np.zeros_like(x)
    reps = int(min(12, max(1, math.ceil(math.log(0.01) / math.log(min(0.95, feedback))))))
    out = np.zeros((len(x) + d * reps, 2), np.float32)
    lp = signal.butter(1, damping_hz, "low", fs=sr, output="sos")
    cur = x
    for k in range(1, reps + 1):
        cur = signal.sosfilt(lp, cur, axis=0).astype(np.float32) * (0.8 if k == 1 else feedback)
        part = cur[:, ::-1] if pingpong and k % 2 == 1 else cur
        out[k * d:k * d + len(cur)] += part
    return out


def lowpass_sweep(x: np.ndarray, sr: int = SR, f_start: float = 20000.0, f_end: float = 20.0, order: int = 3) -> np.ndarray:
    """``x`` through a low-pass whose cutoff glides (exponentially, so it feels even) from ``f_start`` to ``f_end``
    across its whole length: the sound gets duller and ends in sub-bass. Done in the frequency domain, so there are
    no clicks from a moving filter."""
    x = stereo(x)
    n = len(x)
    if n < 8:
        return x.copy()
    nper = 2048
    f, t, z = signal.stft(x.T, sr, nperseg=nper, noverlap=nper * 3 // 4, boundary="zeros", padded=True)
    p = np.clip(t / (n / sr), 0.0, 1.0)
    fc = f_start * (f_end / f_start) ** p
    mask = 1.0 / np.sqrt(1.0 + (f[:, None] / fc[None, :]) ** (2 * order))
    _, y = signal.istft(z * mask[None], sr, nperseg=nper, noverlap=nper * 3 // 4, boundary=True)
    y = y[:, :n].T.astype(np.float32)
    return _pad_to(y, n)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)))) if len(x) else 0.0


def reverse_swell(head: np.ndarray, sr: int = SR, source_seconds: float = 3.0, tail_seconds: float = 1.8,
                  reverb: float = 0.4, delay: float = 0.3, delay_time: float = 0.375, level_db: float = -4.0) -> np.ndarray:
    """A reverse-reverb riser for the start of a clip: the first ``source_seconds`` of its sound (``head``) are played
    backwards through reverb and delay, then flipped again, so the tails come *before* the sound and swell into
    its first moment. Returns the part that lies before the clip's start (``tail_seconds`` long, ending at the
    start), scaled to ``level_db`` relative to the clip's own level."""
    head = stereo(head)[:int(source_seconds * sr)]
    if len(head) < sr // 4 or _rms(head) < 1e-5:
        return np.zeros((0, 2), np.float32)
    rev = head[::-1]
    wet = np.zeros((len(rev) + int(tail_seconds * sr) + int(delay_time * sr * 10), 2), np.float32)
    r = reverb_wet(rev, sr, seconds=tail_seconds) * reverb
    wet[:len(r)] += r
    if delay > 0:
        d = delay_wet(rev, sr, time=delay_time) * delay
        wet[:len(d)] += d
    flipped = wet[::-1]
    m = int(tail_seconds * sr)
    # in the flipped signal the clip's first sample sits ``len(wet) - len(head)`` from the end of the array
    start_at = len(wet) - len(head)
    pre = flipped[max(0, start_at - m):start_at].copy()
    if len(pre) < 16:
        return np.zeros((0, 2), np.float32)
    # it must swell: a curve from silence up to the clip's first moment (a few ms of fade avoids a click there)
    pre *= (np.linspace(0.0, 1.0, len(pre)) ** 1.5)[:, None].astype(np.float32)
    # it ends at the clip's first sample at the level the clip begins at (level_db against its first moments), so
    # the swell runs straight into the song with no gap and no dip
    target = _rms(head[:int(0.3 * sr)]) * (10 ** (level_db / 20.0))
    now = _rms(pre[-int(0.3 * sr):])
    if now > 1e-9:
        pre *= target / now
    return pre.astype(np.float32)


def fade_out_sweep(tail: np.ndarray, sr: int = SR, reverb: float = 0.35, delay: float = 0.25, delay_time: float = 0.375,
                   f_start: float = 20000.0, f_end: float = 20.0) -> np.ndarray:
    """The song's ending under the outro card: ``tail`` (as long as the card) goes through a low-pass sweep from
    ``f_start`` down to ``f_end`` with reverb and delay trailing off, so it closes like the sound sinking away."""
    tail = stereo(tail)
    n = len(tail)
    if n < 16:
        return tail.copy()
    p = np.linspace(0.0, 1.0, n, dtype=np.float32)
    send = tail * np.clip((0.45 - p) / 0.15, 0.0, 1.0)[:, None]  # what feeds the effects: the first part of the card
    wet = np.zeros((n, 2), np.float32)
    if reverb > 0:
        r = reverb_wet(send, sr, seconds=1.8) * reverb
        wet += _pad_to(r, n)[:n]
    if delay > 0:
        d = delay_wet(send, sr, time=delay_time) * delay
        wet += _pad_to(d, n)[:n]
    dry = lowpass_sweep(tail, sr, f_start, f_end)
    wet = lowpass_sweep(wet, sr, f_start, f_end)
    # the level goes down with the filter (a bassy mix keeps its sub-bass through a low-pass, so the filter alone
    # would leave it loud until the last moment): flat for the first quarter, then a smooth fall to silence
    fall = np.where(p < 0.25, 1.0, 0.5 * (1.0 + np.cos(np.pi * np.clip((p - 0.25) / 0.75, 0.0, 1.0)))).astype(np.float32)
    end_ramp = fall[:, None]
    return ((dry + wet * ((1.0 - p) ** 1.2)[:, None]) * end_ramp).astype(np.float32)
