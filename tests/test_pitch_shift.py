"""C3: unit-тесты core/pitch_shift.py.

Проверяется: 0 полутонов (копия, статус "none"), +N/-N полутонов (сдвиг
частоты через FFT), точное сохранение длины (phase accumulator не дрейфует),
clamp -6..+6, длинные буферы -> "resample_only", отмена, отсутствие
scipy/librosa в исходнике, keyword-границы stretch_wsola.
"""

import os
import re
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.pitch_shift import (
    MAX_PITCH_SEMITONES,
    MIN_PITCH_SEMITONES,
    STATUS_CANCELLED,
    STATUS_NONE,
    STATUS_RESAMPLE_ONLY,
    STATUS_RESAMPLE_WSOLA,
    clamp_semitones,
    pitch_shift,
    pitch_shift_and_stretch,
)
from core.time_stretch import MAX_STRETCH_SECONDS, resample_linear, stretch_wsola

SR = 48000


def _sine(freq=440.0, seconds=1.0, sr=SR, amp=0.5, channels=2):
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    mono = (amp * np.sin(2.0 * np.pi * float(freq) * t)).astype(np.float32)
    if channels == 1:
        return mono.reshape(-1, 1)
    return np.column_stack([mono] * int(channels))


def _peak_hz(buf, sr=SR):
    data = np.asarray(buf, dtype=np.float64)
    if data.ndim == 2:
        data = data[:, 0]
    if data.shape[0] < 16:
        return 0.0
    window = np.hanning(data.shape[0])
    spec = np.abs(np.fft.rfft(data * window))
    freqs = np.fft.rfftfreq(data.shape[0], 1.0 / float(sr))
    return float(freqs[int(np.argmax(spec))])


class PitchShiftBasicTests(unittest.TestCase):
    def test_zero_semitones_no_change(self):
        src = _sine(440.0, 0.5)
        out, status = pitch_shift(src, 0, SR)
        self.assertEqual(status, STATUS_NONE)
        self.assertEqual(out.shape, src.shape)
        self.assertTrue(np.array_equal(out, src), "0 полутонов = побитовая копия")
        self.assertIsNot(out, src, "возвращается копия, а не тот же массив")

    def test_positive_semitones_pitch_up(self):
        src = _sine(440.0, 1.0)
        out, status = pitch_shift(src, 2, SR)
        self.assertEqual(status, STATUS_RESAMPLE_WSOLA)
        expected = 440.0 * (2.0 ** (2.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(out) / expected, 1.0, delta=0.03)

    def test_positive_six_semitones(self):
        src = _sine(440.0, 1.0)
        out, status = pitch_shift(src, 6, SR)
        self.assertEqual(status, STATUS_RESAMPLE_WSOLA)
        expected = 440.0 * (2.0 ** (6.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(out) / expected, 1.0, delta=0.03)

    def test_negative_semitones_pitch_down(self):
        src = _sine(440.0, 1.0)
        out, status = pitch_shift(src, -6, SR)
        self.assertEqual(status, STATUS_RESAMPLE_WSOLA)
        expected = 440.0 * (2.0 ** (-6.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(out) / expected, 1.0, delta=0.03)

    def test_output_length_preserved(self):
        src = _sine(330.0, 1.5)
        for semitones in (-6, -3, -1, 1, 3, 6):
            out, status = pitch_shift(src, semitones, SR)
            self.assertEqual(status, STATUS_RESAMPLE_WSOLA, semitones)
            self.assertEqual(out.shape, src.shape, "длина не должна меняться")
            self.assertEqual(out.dtype, np.float32)

    def test_clamp_to_6_semitones(self):
        self.assertEqual(clamp_semitones(12), MAX_PITCH_SEMITONES)
        self.assertEqual(clamp_semitones(-12), MIN_PITCH_SEMITONES)
        self.assertEqual(clamp_semitones("3"), 3)
        src = _sine(440.0, 0.5)
        out_hi, status_hi = pitch_shift(src, 12, SR)
        out_6, status_6 = pitch_shift(src, 6, SR)
        self.assertEqual(status_hi, status_6)
        self.assertTrue(np.array_equal(out_hi, out_6))

    def test_phase_accumulator_no_drift(self):
        base = np.arange(480, dtype=np.float32).reshape(-1, 1) / 480.0
        data = base.copy()
        for _ in range(1000):
            target = max(1, int(round(data.shape[0] * 44100.0 / 48000.0)))
            data = resample_linear(data, target)
            data = resample_linear(data, 480)
        self.assertEqual(data.shape[0], 480, "длина не дрейфует за 1000 операций")
        self.assertEqual(data.shape[1], 1)


class PitchShiftEdgeTests(unittest.TestCase):
    def test_resample_only_beyond_max_seconds(self):
        # Буфер длиннее лимита WSOLA (30 с): только ресемпл, длина уменьшается в ratio раз.
        n = int((MAX_STRETCH_SECONDS + 1.0) * SR)
        src = _sine(220.0, seconds=(MAX_STRETCH_SECONDS + 1.0), amp=0.2)
        self.assertGreater(src.shape[0], int(MAX_STRETCH_SECONDS * SR))
        out, status = pitch_shift(src, 3, SR)
        self.assertEqual(status, STATUS_RESAMPLE_ONLY)
        ratio = 2.0 ** (3.0 / 12.0)
        self.assertEqual(out.shape[0], int(round(n / ratio)))
        self.assertEqual(out.dtype, np.float32)
        del src, out

    def test_cancel_returns_empty(self):
        src = _sine(440.0, 0.5)
        out, status = pitch_shift(src, 3, SR, is_cancelled=lambda: True)
        self.assertEqual(status, STATUS_CANCELLED)
        self.assertEqual(out.shape[0], 0)
        self.assertEqual(out.shape[1], 2)

    def test_pitch_shift_no_scipy_librosa_in_source(self):
        with open(os.path.join(ROOT, "core", "pitch_shift.py"), "r", encoding="utf-8") as f:
            source = f.read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+scipy", source, re.MULTILINE))
        self.assertIsNone(re.search(r"^\s*(import|from)\s+librosa", source, re.MULTILINE))

    def test_wsola_accepts_long_input(self):
        buf = _sine(440.0, 3.0)
        # Лимит 1 секунда -> срабатывает предохранитель resample_fast
        _out, engine_limited, err = stretch_wsola(buf, 1.1, SR, max_seconds=1.0)
        self.assertEqual(engine_limited, "resample")
        self.assertEqual(err, "len_out_of_range")
        # Лимит 10 секунд -> честный WSOLA
        out, engine, _err = stretch_wsola(buf, 1.1, SR, max_seconds=10.0)
        self.assertEqual(engine, "wsola")
        self.assertEqual(out.shape[0], int(round(buf.shape[0] / 1.1)))

    def test_combined_stretch_length(self):
        # +3 полутона и speed 0.75: resample /1.189 -> WSOLA x1.585 -> длина N/0.75
        src = _sine(440.0, 1.0)
        out, status = pitch_shift_and_stretch(src, 3, 0.75, SR)
        self.assertEqual(status, STATUS_RESAMPLE_WSOLA)
        self.assertEqual(out.shape[0], int(round(src.shape[0] / 0.75)))
        expected = 440.0 * (2.0 ** (3.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(out) / expected, 1.0, delta=0.04)

    def test_speed_only_keeps_pitch(self):
        src = _sine(440.0, 1.0)
        out, status = pitch_shift_and_stretch(src, 0, 0.75, SR)
        self.assertEqual(status, STATUS_RESAMPLE_WSOLA)
        self.assertEqual(out.shape[0], int(round(src.shape[0] / 0.75)))
        self.assertAlmostEqual(_peak_hz(out) / 440.0, 1.0, delta=0.03)


if __name__ == "__main__":
    unittest.main()
