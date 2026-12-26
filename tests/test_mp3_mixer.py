"""C1: тесты микшера «синтезатор + MP3» (core/mp3_mixer.py).

Проверяется: баланс и формулы громкостей, тишина MP3 в preroll, защита от
клиппинга, плавный anti-click ramp, отсутствие аллокаций в mix_into,
безопасность на пустых/None-буферах.
"""

import os
import sys
import tracemalloc
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.mp3_mixer import MixerState, Mp3Mixer

BLOCK = 1024


def _ones(samples: int, value: float = 1.0) -> np.ndarray:
    return np.full((samples, 2), value, dtype=np.float32)


class Mp3MixerTests(unittest.TestCase):
    def test_state_defaults(self):
        st = MixerState()
        self.assertAlmostEqual(st.synth_gain, 0.85)
        self.assertAlmostEqual(st.mp3_gain, 0.85)
        self.assertFalse(st.mp3_muted)
        self.assertFalse(st.synth_muted)
        mixer = Mp3Mixer()
        self.assertIsInstance(mixer.state, MixerState)
        self.assertEqual(mixer.RAMP_SAMPLES, 480)

    def test_mix_synth_only(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        synth = _ones(BLOCK, 0.5)
        mixer.mix_into(out, synth, 0, None, 0)
        np.testing.assert_allclose(out, np.float32(0.5 * 0.85), atol=1e-5)

    def test_mix_mp3_only(self):
        mixer = Mp3Mixer(state=MixerState(synth_muted=True))
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        synth = _ones(BLOCK, 0.5)
        mp3 = _ones(BLOCK, 0.5)
        mixer.mix_into(out, synth, 0, mp3, 0)
        np.testing.assert_allclose(out, np.float32(0.5 * 0.85), atol=1e-5)

    def test_mix_equal_balance(self):
        mixer = Mp3Mixer()
        mixer.set_balance(0.5)
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85 * 0.75)
        self.assertAlmostEqual(mixer.state.mp3_gain, 0.85 * 0.75)
        mixer._cur_synth_gain = mixer.state.synth_gain
        mixer._cur_mp3_gain = mixer.state.mp3_gain
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        synth = _ones(BLOCK, 0.4)
        mp3 = _ones(BLOCK, 0.4)
        mixer.mix_into(out, synth, 0, mp3, 0)
        expected = np.float32(0.4 * 0.6375 + 0.4 * 0.6375)
        np.testing.assert_allclose(out, expected, atol=1e-5)

    def test_mix_during_preroll_mp3_silent(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        mp3 = _ones(BLOCK, 0.8)
        mixer.mix_into(out, None, -1, mp3, 0, in_preroll=True)
        self.assertEqual(float(np.abs(out).max()), 0.0, "MP3 обязан молчать в preroll")

    def test_mp3_muted_flag(self):
        mixer = Mp3Mixer()
        mixer.set_mp3_muted(True)
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        mixer.mix_into(out, None, -1, _ones(BLOCK, 0.8), 0)
        self.assertEqual(float(np.abs(out).max()), 0.0)

    def test_clipping_protection(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        synth = _ones(BLOCK, 1.0)
        mp3 = _ones(BLOCK, 1.0)
        mixer.mix_into(out, synth, 0, mp3, 0)
        self.assertLessEqual(float(out.max()), 1.0)
        self.assertGreaterEqual(float(out.min()), -1.0)
        self.assertAlmostEqual(float(out.max()), 1.0, delta=1e-4)

    def test_no_allocations_in_mix(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        synth = _ones(BLOCK, 0.3)
        mp3 = _ones(BLOCK, 0.3)
        mixer.mix_into(out, synth, 0, mp3, 0)  # прогрев
        scratch_audio_id = id(mixer._scratch_audio)
        scratch_gain_id = id(mixer._scratch_gain)
        ramp_id = id(mixer._ramp)

        calls = {"zeros": 0, "empty": 0, "linspace": 0, "arange": 0, "concat": 0}
        real = {
            "zeros": np.zeros,
            "empty": np.empty,
            "linspace": np.linspace,
            "arange": np.arange,
            "concat": np.concatenate,
        }

        def _counting(name, fn):
            def _wrapped(*args, **kwargs):
                calls[name] += 1
                return fn(*args, **kwargs)

            return _wrapped

        tracemalloc.start()
        with mock.patch("core.mp3_mixer.np.zeros", _counting("zeros", real["zeros"])), \
                mock.patch("core.mp3_mixer.np.empty", _counting("empty", real["empty"])), \
                mock.patch("core.mp3_mixer.np.linspace", _counting("linspace", real["linspace"])), \
                mock.patch("core.mp3_mixer.np.arange", _counting("arange", real["arange"])), \
                mock.patch("core.mp3_mixer.np.concatenate", _counting("concat", real["concat"])):
            # База трассировки — уже внутри патчей (их установка сама аллоцирует).
            tracemalloc.reset_peak()
            before_cur, _ = tracemalloc.get_traced_memory()
            for i in range(100):
                if i % 10 == 0:
                    mixer.set_mp3_gain(0.85 if (i // 10) % 2 == 0 else 0.4)
                mixer.mix_into(out, synth, 0, mp3, 0)
            after_cur, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        self.assertEqual(
            sum(calls.values()), 0, "mix_into не должен вызывать аллокаторы: {0}".format(calls)
        )
        self.assertLess(after_cur - before_cur, 4096, "tracemalloc: рост памяти на вызовах mix_into")
        self.assertEqual(id(mixer._scratch_audio), scratch_audio_id, "scratch переиспользуются")
        self.assertEqual(id(mixer._scratch_gain), scratch_gain_id)
        self.assertEqual(id(mixer._ramp), ramp_id)

    def test_gain_ramp_no_click(self):
        mixer = Mp3Mixer()
        mixer.set_mp3_gain(0.0)  # резко «выключаем» громкость
        mp3 = _ones(48000, 0.8)
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        max_step = 0.0
        first_peak = None
        for pos in range(0, BLOCK * 3, BLOCK):
            out.fill(0.0)
            mixer.mix_into(out, None, -1, mp3, pos)
            mono = out[:, 0]
            if first_peak is None:
                first_peak = float(mono[0])
            # плавность внутри блока: шаг громкости на сэмпл ограничен ramp'ом
            max_step = max(max_step, float(np.abs(np.diff(mono)).max()))
        self.assertLess(max_step, 0.01, "скачок громкости на сэмпл должен быть плавным")
        self.assertGreater(first_peak, 0.5, "первый сэмпл ещё на старой громкости (0.85 * 0.8)")
        self.assertAlmostEqual(float(np.abs(out).max()), 0.0, delta=1e-5, msg="после ramp — тишина")

    def test_partial_tail_and_out_of_range(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        mp3 = _ones(500, 0.5)
        mixer.mix_into(out, None, -1, mp3, 0)
        np.testing.assert_allclose(out[:500], np.float32(0.5 * 0.85), atol=1e-5)
        np.testing.assert_allclose(out[500:], 0.0, atol=1e-6)

        out2 = np.zeros((BLOCK, 2), dtype=np.float32)
        mixer.mix_into(out2, None, -1, mp3, 9999)  # позиция за пределами буфера
        self.assertEqual(float(np.abs(out2).max()), 0.0)

    def test_mix_into_safe_on_empty_and_none(self):
        mixer = Mp3Mixer()
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        mixer.mix_into(out, None, -1, None, 0)  # оба буфера None — no-op
        np.testing.assert_allclose(out, 0.0)
        mixer.mix_into(None, None, -1, None, 0)  # output=None — не падаем
        mixer.mix_into(np.zeros((0, 2), dtype=np.float32), None, -1, None, 0)
        mixer.mix_into(np.zeros((BLOCK, 1), dtype=np.float32), None, -1, None, 0)  # mono output
        mixer.mix_into(out, None, -1, _ones(10, 0.5), -5)  # отрицательная позиция mp3
        np.testing.assert_allclose(out, 0.0)

    def test_set_balance_formula(self):
        mixer = Mp3Mixer()
        mixer.set_balance(0.0)
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85)
        self.assertAlmostEqual(mixer.state.mp3_gain, 0.85 * 0.5)
        mixer.set_balance(1.0)
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85 * 0.5)
        self.assertAlmostEqual(mixer.state.mp3_gain, 0.85)
        mixer.set_balance(0.5)
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85 * 0.75)
        self.assertAlmostEqual(mixer.state.mp3_gain, 0.85 * 0.75)
        mixer.set_balance("мусор")
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85 * 0.75)
        mixer.set_mp3_gain(99.0)
        self.assertAlmostEqual(mixer.state.mp3_gain, Mp3Mixer.MAX_GAIN)
        mixer.set_mp3_gain(-5.0)
        self.assertAlmostEqual(mixer.state.mp3_gain, 0.0)
        mixer.set_synth_gain("bad")
        self.assertAlmostEqual(mixer.state.synth_gain, 0.85)

    def test_large_block_grows_scratch(self):
        mixer = Mp3Mixer(max_block=64)
        self.assertEqual(mixer._scratch_audio.shape[0], 64)
        out = np.zeros((BLOCK, 2), dtype=np.float32)
        mixer.mix_into(out, None, -1, _ones(BLOCK, 0.5), 0)
        self.assertEqual(mixer._scratch_audio.shape[0], BLOCK)
        np.testing.assert_allclose(out, np.float32(0.5 * 0.85), atol=1e-5)


if __name__ == "__main__":
    unittest.main()
