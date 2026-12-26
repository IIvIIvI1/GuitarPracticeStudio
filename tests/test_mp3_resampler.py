"""C2: тесты core/mp3_resampler.py (выравнивание MP3 по SyncMap, только numpy).

Сигнал-«линейка» raw[i] = i позволяет точно проверить, из какого места
исходного буфера взят каждый сэмпл выровненного результата.
"""

import inspect
import os
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import mp3_resampler
from core.mp3_resampler import resample_mp3_by_sync_map
from core.sync_map import SyncMap, SyncPoint


def _ramp(n: int, channels: int = 2) -> np.ndarray:
    base = np.arange(n, dtype=np.float32)
    return np.stack([base + 0.25 * c for c in range(channels)], axis=1).astype(np.float32)


def _map(*pairs) -> SyncMap:
    return SyncMap(points=[SyncPoint(t, m) for (t, m) in pairs])


class Mp3ResamplerTests(unittest.TestCase):
    def test_identity_mapping_no_change(self):
        raw = _ramp(1000)
        out = resample_mp3_by_sync_map(raw, SyncMap(), 1000)
        self.assertEqual(out.shape, (1000, 2))
        self.assertEqual(out.dtype, np.float32)
        np.testing.assert_allclose(out, raw)

    def test_single_point_uses_simple_resample(self):
        raw = _ramp(1000)
        out = resample_mp3_by_sync_map(raw, _map((0, 0)), 500)
        self.assertEqual(out.shape, (500, 2))
        self.assertEqual(out.dtype, np.float32)
        self.assertAlmostEqual(float(out[0, 0]), 0.0, delta=1.0)
        self.assertAlmostEqual(float(out[-1, 0]), 999.0, delta=2.0)

    def test_stretch_segment(self):
        # tab 0..48000 соответствует mp3 0..24000 → растяжение ×2
        raw = _ramp(24000)
        out = resample_mp3_by_sync_map(raw, _map((0, 0), (48000, 24000)), 48000)
        self.assertEqual(out.shape, (48000, 2))
        self.assertAlmostEqual(float(out[0, 0]), 0.0, delta=1.0)
        self.assertAlmostEqual(float(out[24000, 0]), 12000.0, delta=3.0)
        self.assertAlmostEqual(float(out[47999, 0]), 23999.0, delta=3.0)

    def test_compress_segment(self):
        # tab 0..24000 соответствует mp3 0..48000 → сжатие ×2
        raw = _ramp(48000)
        out = resample_mp3_by_sync_map(raw, _map((0, 0), (24000, 48000)), 24000)
        self.assertEqual(out.shape, (24000, 2))
        self.assertAlmostEqual(float(out[12000, 0]), 24000.0, delta=3.0)
        self.assertAlmostEqual(float(out[23999, 0]), 47998.0, delta=4.0)

    def test_multiple_segments(self):
        raw = _ramp(12000)
        smap = _map((0, 0), (4000, 6000), (8000, 12000))
        out = resample_mp3_by_sync_map(raw, smap, 8000)
        self.assertEqual(out.shape, (8000, 2))
        self.assertAlmostEqual(float(out[0, 0]), 0.0, delta=2.0)
        self.assertAlmostEqual(float(out[2000, 0]), 3000.0, delta=3.0)
        self.assertAlmostEqual(float(out[4000, 0]), 6000.0, delta=2.0)
        self.assertAlmostEqual(float(out[6000, 0]), 9000.0, delta=3.0)
        self.assertAlmostEqual(float(out[7999, 0]), 11999.0, delta=3.0)

    def test_extrapolation_before_first_point(self):
        raw = _ramp(6000)
        # наклон последнего отрезка = 1.0 → до первой точки карта идёт 1:1 назад
        out = resample_mp3_by_sync_map(raw, _map((1000, 2000), (3000, 4000)), 3000)
        self.assertEqual(out.shape, (3000, 2))
        self.assertAlmostEqual(float(out[0, 0]), 1000.0, delta=2.0)
        self.assertAlmostEqual(float(out[999, 0]), 1999.0, delta=3.0)

    def test_silence_before_mp3_start(self):
        # первая точка указывает на mp3_sample = 100 → до t = 1000−100 тишина
        raw = _ramp(2000) + 1.0  # +1, чтобы отличать тишину от реального сэмпла 0
        out = resample_mp3_by_sync_map(raw, _map((1000, 100), (2000, 1100)), 2000)
        self.assertEqual(out.shape, (2000, 2))
        np.testing.assert_allclose(out[0:900], 0.0)
        self.assertAlmostEqual(float(out[900, 0]), 1.0, delta=1.0)
        self.assertAlmostEqual(float(out[1500, 0]), 601.0, delta=3.0)

    def test_extrapolation_after_last_point(self):
        raw = _ramp(10000)
        out = resample_mp3_by_sync_map(raw, _map((0, 0), (1000, 1000)), 4000)
        self.assertEqual(out.shape, (4000, 2))
        self.assertAlmostEqual(float(out[999, 0]), 999.0, delta=2.0)
        self.assertAlmostEqual(float(out[3000, 0]), 3000.0, delta=3.0)
        self.assertAlmostEqual(float(out[3999, 0]), 3999.0, delta=3.0)

    def test_tail_beyond_mp3_is_silent(self):
        raw = _ramp(2000)
        out = resample_mp3_by_sync_map(raw, _map((0, 0), (1000, 1000)), 5000)
        self.assertEqual(out.shape, (5000, 2))
        self.assertAlmostEqual(float(out[1500, 0]), 1500.0, delta=3.0)
        np.testing.assert_allclose(out[2000:], 0.0)

    def test_output_length_exact(self):
        raw = _ramp(7000)
        for target in (1, 2, 17, 4096, 7000, 12345, 50000):
            for smap in (SyncMap(), _map((0, 0), (3000, 3500)), _map((10, 20), (6000, 2500))):
                out = resample_mp3_by_sync_map(raw, smap, target)
                self.assertEqual(int(out.shape[0]), target, f"target={target}")
                self.assertEqual(int(out.shape[1]), 2)
                self.assertEqual(out.dtype, np.float32)

    def test_mono_input_keeps_channels(self):
        raw = np.arange(1000, dtype=np.float32)
        out = resample_mp3_by_sync_map(raw, SyncMap(), 1000)
        self.assertEqual(out.shape, (1000, 1))

    def test_tab_offset_shifts_map(self):
        # tab_offset = 1000 → точка (1000, 0) превращается в (0, 0): карта identity
        raw = _ramp(2000)
        smap = _map((1000, 0), (2000, 1000))
        out = resample_mp3_by_sync_map(raw, smap, 1000, tab_offset=1000)
        self.assertEqual(out.shape, (1000, 2))
        np.testing.assert_allclose(out, raw[:1000], atol=1e-3)

    def test_negative_tab_offset_adds_leading_silence(self):
        # tab_offset = -1000 → точки (2000, 0), (3000, 1000); до t=2000 тишина
        raw = _ramp(2000) + 1.0
        smap = _map((1000, 0), (2000, 1000))
        out = resample_mp3_by_sync_map(raw, smap, 3000, tab_offset=-1000)
        self.assertEqual(out.shape, (3000, 2))
        np.testing.assert_allclose(out[0:2000], 0.0)
        self.assertAlmostEqual(float(out[2000, 0]), 1.0, delta=1.0)
        self.assertAlmostEqual(float(out[2999, 0]), 1000.0, delta=4.0)

    def test_cancel_returns_empty(self):
        raw = _ramp(4000)
        smap = _map((0, 0), (2000, 2000))
        out = resample_mp3_by_sync_map(raw, smap, 4000, is_cancelled=lambda: True)
        self.assertEqual(out.shape, (0, 2))

    def test_empty_input_returns_empty(self):
        out = resample_mp3_by_sync_map(np.zeros((0, 2), dtype=np.float32), SyncMap(), 100)
        self.assertEqual(out.shape, (0, 2))

    def test_no_scipy_or_librosa_in_source(self):
        src = inspect.getsource(mp3_resampler)
        self.assertNotIn("import scipy", src)
        self.assertNotIn("from scipy", src)
        self.assertNotIn("import librosa", src)
        self.assertNotIn("from librosa", src)

    def test_reuses_time_stretch_resample_linear(self):
        src = inspect.getsource(mp3_resampler)
        self.assertIn("from core.time_stretch import resample_linear", src)
        self.assertIn("resample_linear(data, target_len", src)


if __name__ == "__main__":
    unittest.main()
