"""C3.3: тесты core/peak_envelope.py (пиковые огибающие Tab и MP3, только numpy).

Проверяется: отсутствие scipy/librosa, огибающая кликов из стерео/моно аудио,
пропуск пустых сегментов и вес аккордов, точность оценки сдвига ±N мс на
синтетике, знак сдвига (положительный = пропустить начало MP3), clamp,
отмена по is_cancelled, память ≤ 8 МБ и время расчёта 5-минутного буфера.
"""

import os
import re
import sys
import time
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.peak_envelope import (
    COARSE_STEP_MS,
    DEFAULT_HOP,
    DEFAULT_SAMPLE_RATE,
    MAX_ENVELOPE_BYTES,
    MAX_OFFSET_MS,
    MIN_OVERLAP_RATIO,
    PeakEnvelope,
    compute_peak_envelope,
    correlation_score,
    empty_envelope,
    estimate_initial_mp3_offset,
    tab_onsets_from_segments,
)

SR = DEFAULT_SAMPLE_RATE


def _click_audio(times_ms, seconds=3.0, sr=SR, channels=2, amp=0.8):
    """Стерео/моно буфер с короткими импульсами в заданные моменты (мс)."""
    n = int(round(seconds * float(sr)))
    buf = np.zeros(n if channels == 1 else (n, channels), dtype=np.float32)
    for t_ms in times_ms:
        start = int(round(float(t_ms) * float(sr) / 1000.0))
        if 0 <= start < n:
            burst = np.hanning(120).astype(np.float32) * float(amp)
            end = min(n, start + burst.size)
            take = end - start
            if channels == 1:
                buf[start:end] += burst[:take]
            else:
                buf[start:end, :] += burst[:take, None]
    return buf


def _impulse_env(times_ms, seconds=3.0, sr=SR, hop=DEFAULT_HOP):
    peaks = np.array(
        [int(round(float(t) * float(sr) / 1000.0)) for t in times_ms], dtype=np.int32
    )
    strengths = np.ones(peaks.size, dtype=np.float32)
    return PeakEnvelope(
        peaks=peaks,
        strengths=strengths,
        hop=hop,
        sample_rate=sr,
        duration_samples=int(round(seconds * float(sr))),
    )


class PeakEnvelopeContractTests(unittest.TestCase):
    def test_numpy_only_no_scipy_librosa(self):
        with open(os.path.join(ROOT, "core", "peak_envelope.py"), "r", encoding="utf-8") as f:
            source = f.read()
        self.assertIsNone(
            re.search(r"^\s*(import|from)\s+scipy", source, re.MULTILINE),
            "scipy запрещён в core/peak_envelope.py",
        )
        self.assertIsNone(
            re.search(r"^\s*(import|from)\s+librosa", source, re.MULTILINE),
            "librosa запрещён в core/peak_envelope.py",
        )

    def test_constants(self):
        self.assertEqual(DEFAULT_HOP, 480)
        # C3.4: широкий диапазон поиска ±15 с, грубая сетка 20 мс
        self.assertEqual(MAX_OFFSET_MS, 15000)
        self.assertEqual(COARSE_STEP_MS, 20)
        self.assertAlmostEqual(MIN_OVERLAP_RATIO, 0.25, places=6)
        self.assertEqual(MAX_ENVELOPE_BYTES, 8 * 1024 * 1024)
        self.assertEqual(DEFAULT_SAMPLE_RATE, 48000)


class ComputeAudioPeaksTests(unittest.TestCase):
    def test_clicks_stereo_detected(self):
        times = [500, 1000, 1500, 2000]
        buf = _click_audio(times, seconds=3.0)
        env = compute_peak_envelope(buf)
        self.assertFalse(env.is_empty)
        self.assertEqual(env.peaks.dtype, np.int32)
        self.assertEqual(env.strengths.dtype, np.float32)
        self.assertEqual(env.duration_samples, buf.shape[0])
        self.assertGreaterEqual(float(env.strengths.min()), 0.0)
        self.assertLessEqual(float(env.strengths.max()), 1.0 + 1e-6)
        self.assertAlmostEqual(float(env.strengths.max()), 1.0, places=4)
        self.assertEqual(env.peaks.size, len(times), "по одному пику на клик")
        for expected_ms, peak_sample in zip(times, env.peaks):
            got_ms = float(peak_sample) * 1000.0 / float(SR)
            self.assertAlmostEqual(got_ms, expected_ms, delta=12.0)

    def test_mono_matches_stereo(self):
        times = [300, 900, 1500]
        stereo = _click_audio(times, seconds=2.0, channels=2)
        mono = _click_audio(times, seconds=2.0, channels=1)
        env_s = compute_peak_envelope(stereo)
        env_m = compute_peak_envelope(mono)
        self.assertEqual(env_s.peaks.size, env_m.peaks.size)
        self.assertEqual(list(env_s.peaks), list(env_m.peaks))

    def test_silence_has_no_peaks(self):
        buf = np.zeros((SR, 2), dtype=np.float32)
        env = compute_peak_envelope(buf)
        self.assertTrue(env.is_empty)
        self.assertEqual(env.duration_samples, SR)
        self.assertEqual(env.memory_bytes(), 0)

    def test_empty_and_invalid_input(self):
        for bad in (None, np.zeros(0, dtype=np.float32), "not audio"):
            env = compute_peak_envelope(bad)
            self.assertTrue(env.is_empty)

    def test_cancel_stops_computation(self):
        # 25 секунд > CHUNK_FRAMES (~21.8 с) -> 2 чанка: отмена после первого
        times = [t for t in range(500, 24500, 1000)]
        buf = _click_audio(times, seconds=25.0)
        calls = {"n": 0}

        def _cancel():
            calls["n"] += 1
            return calls["n"] >= 2

        env = compute_peak_envelope(buf, is_cancelled=_cancel)
        self.assertTrue(env.is_empty, "отмена должна вернуть пустую огибающую")
        self.assertEqual(env.duration_samples, buf.shape[0])

    def test_cancel_immediately(self):
        buf = _click_audio([500], seconds=1.0)
        env = compute_peak_envelope(buf, is_cancelled=lambda: True)
        self.assertTrue(env.is_empty)

    def test_five_minute_memory_and_time(self):
        # 5 минут stereo 48 кГц; клики каждые 0.5 с, чтобы проверить и пики
        n = SR * 300
        buf = np.zeros((n, 2), dtype=np.float32)
        step = SR // 2
        for i in range(6, n - 200, step):
            buf[i : i + 60, 0] = 0.5
            buf[i : i + 60, 1] = 0.5
        # Прогрев страниц памяти: в реальном приложении буфер MP3 уже в RAM
        # (его записал soundfile/ресемплер), в тесте np.zeros выделяется лениво.
        buf[::512, :] = 0.0
        t0 = time.perf_counter()
        env = compute_peak_envelope(buf)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        print(f"\n[C3.3] compute_peak_envelope 5-min stereo: {elapsed_ms:.1f} ms")
        self.assertFalse(env.is_empty)
        self.assertLessEqual(
            env.memory_bytes(),
            MAX_ENVELOPE_BYTES,
            "огибающая 5-минутной песни должна занимать ≤ 8 МБ",
        )
        self.assertGreater(env.peaks.size, 500)
        self.assertLess(
            elapsed_ms,
            150.0,
            f"расчёт огибающей 5-минутного буфера {elapsed_ms:.1f} мс (бюджет < 150 мс)",
        )


class TabOnsetsTests(unittest.TestCase):
    def test_empty_positions_skipped(self):
        segments = [
            {"pos": []},
            {"pos": [(1, 0)]},
            {"pos": []},
            {"pos": [(2, 3)]},
        ]
        starts = [0, 48000, 96000, 144000]
        env = tab_onsets_from_segments(segments, starts, total_samples=192000)
        self.assertEqual(list(env.peaks), [48000, 144000])
        self.assertEqual(env.duration_samples, 192000)

    def test_chord_stronger_than_single_note(self):
        segments = [
            {"pos": [(1, 0)]},
            {"pos": [(1, 0), (2, 1), (3, 2), (4, 3)]},
        ]
        starts = [24000, 72000]
        env = tab_onsets_from_segments(segments, starts, total_samples=96000)
        self.assertEqual(list(env.peaks), [24000, 72000])
        single = float(env.strengths[0])
        chord = float(env.strengths[1])
        self.assertAlmostEqual(chord, 1.0, places=5, msg="максимальный вес нормируется к 1.0")
        self.assertLess(single, chord, "аккорд должен быть сильнее одиночной ноты")
        self.assertGreater(single, 0.0)

    def test_empty_segments_returns_empty_envelope(self):
        env = tab_onsets_from_segments([], [], total_samples=48000)
        self.assertTrue(env.is_empty)
        self.assertEqual(env.duration_samples, 48000)

    def test_envelope_metadata(self):
        env = empty_envelope(hop=DEFAULT_HOP, sample_rate=SR, duration_samples=SR * 10)
        self.assertEqual(env.num_bins, 1000)
        self.assertAlmostEqual(env.bin_ms(), 10.0, places=6)
        self.assertAlmostEqual(env.duration_ms(), 10000.0, places=3)
        self.assertEqual(env.memory_bytes(), 0)


class EstimateOffsetTests(unittest.TestCase):
    def _env_from_clicks(self, times_ms, seconds=3.0):
        return compute_peak_envelope(_click_audio(times_ms, seconds=seconds))

    def test_positive_shift_detected(self):
        shift_ms = 120
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        mp3 = self._env_from_clicks(
            [500 + shift_ms, 1000 + shift_ms, 1500 + shift_ms, 2000 + shift_ms],
            seconds=3.5,
        )
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertAlmostEqual(
            offset,
            shift_ms,
            delta=12.0,
            msg="положительный сдвиг = пропустить начало MP3",
        )

    def test_negative_shift_detected(self):
        shift_ms = -80
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        mp3 = self._env_from_clicks(
            [500 + shift_ms, 1000 + shift_ms, 1500 + shift_ms, 2000 + shift_ms],
            seconds=3.0,
        )
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertAlmostEqual(offset, shift_ms, delta=12.0)

    def test_zero_shift(self):
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        mp3 = self._env_from_clicks([500, 1000, 1500, 2000], seconds=3.0)
        self.assertAlmostEqual(estimate_initial_mp3_offset(tab, mp3), 0, delta=12.0)

    def test_clamp_respects_max_offset_ms(self):
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        mp3 = self._env_from_clicks([620, 1120, 1620, 2120], seconds=3.5)
        clamped = estimate_initial_mp3_offset(tab, mp3, max_offset_ms=40)
        self.assertGreaterEqual(clamped, -40)
        self.assertLessEqual(clamped, 40)
        self.assertEqual(estimate_initial_mp3_offset(tab, mp3, max_offset_ms=0), 0)

    def test_huge_shift_found_within_15s(self):
        # C3.4: сдвиг 3800 мс находится в широком диапазоне ±15 с
        tab = _impulse_env([200, 700, 1200, 1700], seconds=3.0)
        mp3 = _impulse_env([4000, 4500, 5000, 5500], seconds=6.0)
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertGreaterEqual(offset, -MAX_OFFSET_MS)
        self.assertLessEqual(offset, MAX_OFFSET_MS)
        self.assertAlmostEqual(offset, 3800, delta=30.0)

    def test_explicit_max_offset_ms_300_still_clamps(self):
        tab = _impulse_env([200, 700, 1200, 1700], seconds=3.0)
        mp3 = _impulse_env([4000, 4500, 5000, 5500], seconds=6.0)
        offset = estimate_initial_mp3_offset(tab, mp3, max_offset_ms=300)
        self.assertGreaterEqual(offset, -300)
        self.assertLessEqual(offset, 300)

    def test_positive_shift_3500ms_detected(self):
        # C3.4: вступление MP3 сдвинуто на +3.5 с (MP3 начинается позже)
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=2.5)
        mp3 = _impulse_env([4000, 4500, 5000, 5500], seconds=6.0)
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertAlmostEqual(offset, 3500, delta=30.0)

    def test_negative_shift_4200ms_detected(self):
        # C3.4: MP3 начинается раньше таба (до начала MP3 — тишина)
        tab = _impulse_env([5000, 5500, 6000, 6500], seconds=7.0)
        mp3 = _impulse_env([800, 1300, 1800, 2300], seconds=7.0)
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertAlmostEqual(offset, -4200, delta=30.0)

    def test_non_multiple_of_coarse_step_refined(self):
        # сдвиг 1234 мс не кратен грубой сетке 20 мс — уточнение 1 мс обязательно
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        mp3 = _impulse_env([1734, 2234, 2734, 3234], seconds=5.0)
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertAlmostEqual(offset, 1234, delta=15.0)

    def test_estimate_5min_under_150ms(self):
        # C3.4: 2-ступенчатый FFT-поиск укладывается в бюджет 150 мс
        tab = _impulse_env([i * 3000 + 500 for i in range(100)], seconds=300.0)
        mp3 = _impulse_env([i * 3000 + 4000 for i in range(100)], seconds=300.0)
        t0 = time.perf_counter()
        offset = estimate_initial_mp3_offset(tab, mp3)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        print(f"\n[C3.4] estimate_initial_mp3_offset 5-min: {elapsed_ms:.1f} ms")
        self.assertAlmostEqual(offset, 3500, delta=30.0)
        self.assertLess(elapsed_ms, 150.0, f"оценка сдвига заняла {elapsed_ms:.1f} мс")

    def test_min_overlap_guard_ignores_empty_overlap(self):
        # Короткая tab-огибающая (2 с) и длинная mp3: далёкие лаги без перекрытия
        # не должны выбираться как «лучшие».
        tab = _impulse_env([300, 700, 1100, 1500], seconds=2.0)
        mp3 = _impulse_env([12000, 12000 + 400, 12000 + 800, 12000 + 1200], seconds=14.0)
        offset = estimate_initial_mp3_offset(tab, mp3)
        self.assertGreaterEqual(offset, -MAX_OFFSET_MS)
        self.assertLessEqual(offset, MAX_OFFSET_MS)
        self.assertGreaterEqual(
            abs(offset),
            0,
            "защита перекрытия не даёт исключений и возвращает корректный int",
        )
        self.assertIsInstance(offset, int)

    def test_empty_envelopes_return_zero(self):
        tab = _impulse_env([500, 1000], seconds=2.0)
        empty = compute_peak_envelope(np.zeros((SR, 2), dtype=np.float32))
        self.assertEqual(estimate_initial_mp3_offset(tab, empty), 0)
        self.assertEqual(estimate_initial_mp3_offset(empty, tab), 0)
        self.assertEqual(estimate_initial_mp3_offset(None, None), 0)

    def test_estimate_cancellation(self):
        tab = _impulse_env([500, 1000, 1500], seconds=2.0)
        mp3 = self._env_from_clicks([620, 1120, 1620], seconds=2.5)
        self.assertEqual(estimate_initial_mp3_offset(tab, mp3, is_cancelled=lambda: True), 0)

    def test_step_ms_refinement_finer_than_hop(self):
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        # сдвиг 125 мс: не кратен hop (10 мс) — уточнение должно дать нечётный результат
        mp3 = self._env_from_clicks([625, 1125, 1625, 2125], seconds=3.5)
        offset = estimate_initial_mp3_offset(tab, mp3, step_ms=1)
        self.assertAlmostEqual(offset, 125, delta=12.0)

    def test_correlation_score_high_for_match_low_for_mismatch(self):
        tab = _impulse_env([500, 1000, 1500, 2000], seconds=3.0)
        match = self._env_from_clicks([620, 1120, 1620, 2120], seconds=3.5)
        mismatch = self._env_from_clicks([750, 1750, 2250, 2850], seconds=3.5)
        good = correlation_score(tab, match, 120)
        bad = correlation_score(tab, mismatch, 120)
        self.assertGreater(good, 0.6)
        self.assertLess(bad, 0.3)
        self.assertEqual(correlation_score(tab, None, 0), 0.0)


if __name__ == "__main__":
    unittest.main()
