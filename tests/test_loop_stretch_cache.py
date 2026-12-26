"""C3: unit-тесты core/loop_stretch_cache.py.

Проверяется: промах/попадание, экономия вычислений при повторе, LRU-вытеснение,
лимит памяти (MAX_MEMORY_BYTES), инвалидация по диапазону, отмена через
is_cancelled, отклонение петель > 30 секунд, разделение источников по source_tag.
"""

import os
import sys
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import loop_stretch_cache as lsc
from core.loop_stretch_cache import (
    MAX_ENTRIES,
    MAX_LOOP_SECONDS,
    MAX_MEMORY_BYTES,
    LoopKey,
    LoopStretchCache,
)

SR = 48000


def _sine(seconds=1.0, freq=440.0, sr=SR):
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    mono = (0.4 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    return np.column_stack([mono, mono])


class LoopStretchCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = LoopStretchCache()
        self.src = _sine(1.0)

    def test_class_limits(self):
        self.assertEqual(MAX_MEMORY_BYTES, 200 * 1024 * 1024)
        self.assertEqual(MAX_ENTRIES, 10)
        self.assertAlmostEqual(MAX_LOOP_SECONDS, 30.0)

    def test_cache_miss_computes(self):
        out = self.cache.get_or_compute(self.src, 0, SR // 2, 0.75, 2, SR)
        self.assertIsNotNone(out)
        self.assertEqual(out.shape[0], int(round((SR // 2) / 0.75)))
        self.assertEqual(self.cache.misses, 1)
        self.assertEqual(self.cache.hits, 0)
        self.assertEqual(len(self.cache), 1)
        self.assertGreater(self.cache.total_memory_bytes, 0)

    def test_cache_hit_returns_copy(self):
        first = self.cache.get_or_compute(self.src, 0, SR // 2, 0.75, 2, SR)
        second = self.cache.get_or_compute(self.src, 0, SR // 2, 0.75, 2, SR)
        self.assertEqual(self.cache.hits, 1)
        self.assertTrue(np.array_equal(first, second))
        self.assertIsNot(first, second)
        second[:] = 0.0
        third = self.cache.get_or_compute(self.src, 0, SR // 2, 0.75, 2, SR)
        self.assertTrue(np.array_equal(first, third), "мутация копии не портит кэш")

    def test_cache_hit_saves_compute(self):
        with mock.patch.object(
            lsc, "pitch_shift_and_stretch", wraps=lsc.pitch_shift_and_stretch
        ) as patched:
            self.cache.get_or_compute(self.src, 0, SR // 4, 1.0, 3, SR)
            self.assertEqual(patched.call_count, 1)
            self.cache.get_or_compute(self.src, 0, SR // 4, 1.0, 3, SR)
            self.cache.get_or_compute(self.src, 0, SR // 4, 1.0, 3, SR)
            self.assertEqual(patched.call_count, 1, "повтор берётся из кэша")

    def test_allow_compute_false_returns_none_on_miss(self):
        out = self.cache.get_or_compute(
            self.src, 0, SR // 4, 0.75, 0, SR, allow_compute=False
        )
        self.assertIsNone(out)
        self.assertEqual(len(self.cache), 0)

    def test_lru_eviction(self):
        cache = LoopStretchCache(max_entries=2)
        a = cache.get_or_compute(self.src, 0, SR // 4, 0.75, 0, SR)
        b = cache.get_or_compute(self.src, 0, SR // 4, 0.75, 1, SR)
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        # Обращение к A делает его «свежим» — вытесняться должен B
        cache.get_or_compute(self.src, 0, SR // 4, 0.75, 0, SR)
        cache.get_or_compute(self.src, 0, SR // 4, 0.75, 2, SR)
        self.assertEqual(len(cache), 2)
        pitches = sorted(k.pitch_semitones for k in cache.keys())
        self.assertEqual(pitches, [0, 2])

    def test_memory_limit_respected(self):
        one = (SR // 4) * 2 * 4  # байт одного буфера петли
        cache = LoopStretchCache(max_memory_bytes=one + one // 2)
        for pitch in (0, 1, 2):
            self.assertIsNotNone(
                cache.get_or_compute(self.src, 0, SR // 4, 0.75, pitch, SR)
            )
            self.assertLessEqual(cache.total_memory_bytes, cache.max_memory_bytes)
        self.assertEqual(len(cache), 1)

    def test_oversized_single_buffer_not_cached(self):
        cache = LoopStretchCache(max_memory_bytes=16)
        out = cache.get_or_compute(self.src, 0, SR // 4, 0.75, 0, SR)
        self.assertIsNotNone(out)
        self.assertEqual(len(cache), 0)
        self.assertEqual(cache.total_memory_bytes, 0)

    def test_invalidate_by_range(self):
        self.cache.get_or_compute(self.src, 0, 24000, 0.75, 0, SR)
        self.cache.get_or_compute(self.src, 24000, 48000, 0.75, 0, SR)
        self.assertEqual(len(self.cache), 2)
        removed = self.cache.invalidate(start_sample=24000, end_sample=48000)
        self.assertEqual(removed, 1)
        keys = self.cache.keys()
        self.assertEqual(len(keys), 1)
        self.assertEqual((keys[0].start_sample, keys[0].end_sample), (0, 24000))

    def test_invalidate_all(self):
        self.cache.get_or_compute(self.src, 0, 24000, 0.75, 0, SR)
        self.cache.get_or_compute(self.src, 24000, 48000, 0.75, 0, SR)
        self.cache.invalidate()
        self.assertEqual(len(self.cache), 0)
        self.assertEqual(self.cache.total_memory_bytes, 0)

    def test_cancel_mid_computation(self):
        out = self.cache.get_or_compute(
            self.src, 0, SR // 2, 0.75, 2, SR, is_cancelled=lambda: True
        )
        self.assertIsNone(out)
        self.assertEqual(len(self.cache), 0)

    def test_max_loop_duration_enforced(self):
        n = int(31 * SR)
        t = np.arange(n, dtype=np.float32) / float(SR)
        long_src = np.zeros((n, 2), dtype=np.float32)
        long_src[:, 0] = 0.1 * np.sin(2.0 * np.pi * 220.0 * t)
        long_src[:, 1] = long_src[:, 0]
        del t
        out = self.cache.get_or_compute(long_src, 0, int(30.5 * SR), 1.0, 0, SR)
        self.assertIsNone(out, "петля длиннее 30 секунд отклоняется")
        self.assertEqual(len(self.cache), 0)
        del long_src

    def test_source_tag_separates_tracks(self):
        a = self.cache.get_or_compute(
            self.src, 0, 24000, 0.75, 0, SR, source_tag="synth:0"
        )
        b = self.cache.get_or_compute(
            self.src, 0, 24000, 0.75, 0, SR, source_tag="mp3"
        )
        self.assertIsNotNone(a)
        self.assertIsNotNone(b)
        self.assertEqual(len(self.cache), 2)
        self.assertEqual(self.cache.misses, 2)

    def test_loop_key_speed_rounding(self):
        k1 = LoopKey(0, 24000, 0.75001, 0, "synth:0")
        k2 = LoopKey(0, 24000, 0.75, 0, "synth:0")
        self.assertEqual(k1, k2)
        self.assertEqual(hash(k1), hash(k2))
        k3 = LoopKey(0, 24000, 0.75, 0, "mp3")
        self.assertNotEqual(k1, k3)


if __name__ == "__main__":
    unittest.main()
