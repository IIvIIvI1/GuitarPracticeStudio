"""C1: тесты фонового загрузчика MP3/WAV (core/mp3_loader.py).

Фикстуры создаются на лету (soundfile.write) в TemporaryDirectory — бинарники
в репозиторий не попадают. Проверяется: numpy-ресемплинг (44.1/96/22.05 -> 48),
mono -> stereo, отмена по gen_id, лимиты памяти и длительности, ошибки файлов,
отсутствие scipy/librosa в исходнике, а также C3.3-пиковая нормализация
(тихий сигнал -> TARGET_PEAK, сверхтихий ограничен MAX_NORM_GAIN, тишина безопасна).
"""

import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.mp3_loader import LoadState, Mp3Loader, Mp3LoadResult


def _write_wav(path, sr, channels, seconds=0.5, freq=440.0, amplitude=0.5):
    """Создаёт тестовый WAV (float32) с синусоидой заданной амплитуды."""
    n = max(1, int(round(sr * seconds)))
    t = np.arange(n, dtype=np.float64) / float(sr)
    wave = (amplitude * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    if channels > 1:
        data = np.column_stack([wave] * channels)
    else:
        data = wave
    sf.write(str(path), data, int(sr), subtype="FLOAT")
    return path


def _wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class Mp3LoaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self._loaders = []
        self._ready = []
        self._errors = []
        self._progress = []
        self._lock = threading.Lock()

    def tearDown(self):
        for loader in self._loaders:
            try:
                loader.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    # --- Вспомогательное ---

    def _make_loader(self):
        def _on_ready(result):
            with self._lock:
                self._ready.append(result)

        def _on_error(result):
            with self._lock:
                self._errors.append(result)

        def _on_progress(value):
            with self._lock:
                self._progress.append(value)

        loader = Mp3Loader(on_ready=_on_ready, on_error=_on_error, on_progress=_on_progress)
        self._loaders.append(loader)
        return loader

    def _load(self, path, gen_id=1, loader=None):
        loader = loader or self._make_loader()
        loader.load_async(path, gen_id)
        ok = _wait_for(
            lambda: loader.state in (LoadState.READY, LoadState.ERROR, LoadState.CANCELLED)
        )
        self.assertTrue(ok, "загрузка не завершилась за 10 сек")
        return loader

    # --- Ресемплинг и каналы ---

    def test_load_wav_44100_mono(self):
        path = _write_wav(os.path.join(self.tmp, "mono_441.wav"), 44100, 1, seconds=0.5)
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        res = loader.result
        self.assertIsNotNone(res.buffer)
        buf = res.buffer
        self.assertEqual(buf.dtype, np.float32)
        self.assertEqual(buf.ndim, 2)
        self.assertEqual(buf.shape[1], 2, "mono должен дублироваться в оба канала")
        self.assertAlmostEqual(buf.shape[0], 24000, delta=100)
        np.testing.assert_allclose(buf[:, 0], buf[:, 1], atol=1e-6)
        self.assertEqual(res.original_sample_rate, 44100)
        self.assertEqual(res.original_channels, 1)
        self.assertAlmostEqual(res.duration_seconds, 0.5, delta=0.01)
        self.assertEqual(res.duration_samples, buf.shape[0])
        self.assertEqual(res.memory_bytes, buf.nbytes)

    def test_load_wav_48000_stereo_no_resample(self):
        path = _write_wav(os.path.join(self.tmp, "stereo_480.wav"), 48000, 2, seconds=0.25)
        src, sr = sf.read(str(path), dtype="float32", always_2d=True)
        self.assertEqual(sr, 48000)
        loader = self._load(path)
        res = loader.result
        self.assertIs(loader.state, LoadState.READY)
        self.assertEqual(res.duration_samples, src.shape[0], "без ресемплинга длина не меняется")
        self.assertEqual(res.original_sample_rate, 48000)
        self.assertEqual(res.original_channels, 2)
        # C3.3: буфер нормализуется по пику к TARGET_PEAK (амплитуда 0.5 -> 0.89)
        src_peak = float(np.max(np.abs(src)))
        expected = src * min(Mp3Loader.TARGET_PEAK / src_peak, Mp3Loader.MAX_NORM_GAIN)
        np.testing.assert_allclose(res.buffer, expected, atol=1e-5)

    def test_load_96k_halves_length(self):
        path = _write_wav(os.path.join(self.tmp, "mono_96.wav"), 96000, 1, seconds=0.25)
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        self.assertAlmostEqual(loader.result.duration_samples, 12000, delta=50)
        self.assertEqual(loader.result.original_sample_rate, 96000)

    def test_load_22k_doubles_length(self):
        # 0.25 с при 22.05 кГц = 5512 кадров -> 0.25 с при 48 кГц = 12000 сэмплов
        path = _write_wav(os.path.join(self.tmp, "mono_22.wav"), 22050, 1, seconds=0.25)
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        self.assertAlmostEqual(loader.result.duration_samples, 12000, delta=50)
        self.assertEqual(loader.result.original_sample_rate, 22050)

    def test_resample_sine_pitch_kept(self):
        path = _write_wav(os.path.join(self.tmp, "sine.wav"), 44100, 1, seconds=1.0, freq=440.0)
        loader = self._load(path)
        buf = loader.result.buffer
        mono = buf[:, 0].astype(np.float64)
        spectrum = np.abs(np.fft.rfft(mono))
        freqs = np.fft.rfftfreq(mono.shape[0], 1.0 / 48000.0)
        peak = float(freqs[int(np.argmax(spectrum))])
        self.assertAlmostEqual(peak, 440.0, delta=3.0)

    def test_multichannel_takes_left_right(self):
        path = os.path.join(self.tmp, "multi.wav")
        n = 4800
        left = np.full(n, 0.25, dtype=np.float32)
        right = np.full(n, -0.25, dtype=np.float32)
        third = np.full(n, 0.9, dtype=np.float32)
        sf.write(str(path), np.column_stack([left, right, third]), 48000, subtype="FLOAT")
        loader = self._load(path)
        res = loader.result
        self.assertEqual(res.buffer.shape[1], 2)
        self.assertEqual(res.original_channels, 3)
        # C3.3: амплитуда 0.25 после нормализации поднята до TARGET_PEAK
        gain = min(Mp3Loader.TARGET_PEAK / 0.25, Mp3Loader.MAX_NORM_GAIN)
        np.testing.assert_allclose(res.buffer[:, 0], left * gain, atol=1e-5)
        np.testing.assert_allclose(res.buffer[:, 1], right * gain, atol=1e-5)

    # --- C3.3: пиковая нормализация ---

    def test_peak_normalization_quiet_signal(self):
        path = _write_wav(
            os.path.join(self.tmp, "quiet.wav"), 48000, 2, seconds=0.25, amplitude=0.15
        )
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        peak = float(np.max(np.abs(loader.result.buffer)))
        self.assertAlmostEqual(
            peak,
            Mp3Loader.TARGET_PEAK,
            delta=0.005,
            msg="тихий сигнал (peak 0.15) должен нормализоваться до TARGET_PEAK = 0.89",
        )

    def test_peak_normalization_very_quiet_clamped(self):
        path = os.path.join(self.tmp, "very_quiet_noise.wav")
        rng = np.random.default_rng(7)
        noise = rng.uniform(-1.0, 1.0, size=(4800, 2)).astype(np.float32)
        noise *= np.float32(0.01 / float(np.max(np.abs(noise))))
        sf.write(str(path), noise, 48000, subtype="FLOAT")
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        peak = float(np.max(np.abs(loader.result.buffer)))
        expected = 0.01 * Mp3Loader.MAX_NORM_GAIN
        self.assertAlmostEqual(
            peak,
            expected,
            delta=0.002,
            msg="сверхтихий шум ограничен MAX_NORM_GAIN = 6.0 (+15.5 дБ)",
        )

    def test_peak_normalization_silence_and_loud_safe(self):
        zero_path = os.path.join(self.tmp, "silence.wav")
        sf.write(
            str(zero_path),
            np.zeros((4800, 2), dtype=np.float32),
            48000,
            subtype="FLOAT",
        )
        loader = self._load(zero_path)
        self.assertIs(loader.state, LoadState.READY)
        buf = loader.result.buffer
        self.assertEqual(float(np.max(np.abs(buf))), 0.0, "тишина не меняется (нет NaN/деления на ноль)")
        self.assertTrue(np.all(np.isfinite(buf)))

        loud_path = _write_wav(
            os.path.join(self.tmp, "loud.wav"), 48000, 2, seconds=0.25, amplitude=1.0
        )
        loader2 = self._load(loud_path, gen_id=2)
        self.assertIs(loader2.state, LoadState.READY)
        peak = float(np.max(np.abs(loader2.result.buffer)))
        self.assertAlmostEqual(
            peak,
            Mp3Loader.TARGET_PEAK,
            delta=0.005,
            msg="сигнал громче TARGET_PEAK ослабляется до 0.89",
        )

    # --- Отмена по gen_id ---

    def test_load_cancel_by_gen_id(self):
        big = _write_wav(os.path.join(self.tmp, "big.wav"), 96000, 2, seconds=4.0)
        small = _write_wav(os.path.join(self.tmp, "small.wav"), 48000, 2, seconds=0.25)
        loader = self._make_loader()
        loader.load_async(big, 1)
        loader.load_async(small, 2)
        ok = _wait_for(lambda: len(self._ready) > 0)
        self.assertTrue(ok, "второй запрос не завершился")
        time.sleep(0.3)  # даём первому (отменённому) воркеру завершиться
        self.assertEqual(len(self._ready), 1, "публикуется только последний gen_id")
        self.assertAlmostEqual(self._ready[0].duration_seconds, 0.25, delta=0.02)
        self.assertEqual(self._ready[0].duration_samples, 12000)
        self.assertEqual(self._errors, [])

    def test_cancel_stops_callbacks(self):
        big = _write_wav(os.path.join(self.tmp, "big2.wav"), 96000, 2, seconds=4.0)
        loader = self._make_loader()
        loader.load_async(big, 1)
        loader.cancel()
        self.assertIs(loader.state, LoadState.CANCELLED)
        time.sleep(0.5)
        self.assertEqual(self._ready, [], "отменённая загрузка не должна публиковать результат")
        self.assertEqual(self._errors, [])
        self.assertIs(loader.state, LoadState.CANCELLED)

    def test_stale_gen_ignored(self):
        path = _write_wav(os.path.join(self.tmp, "ok.wav"), 48000, 2, seconds=0.1)
        loader = self._make_loader()
        loader.load_async(path, 5)
        loader.load_async(path, 3)  # устаревший gen — игнорируется
        ok = _wait_for(lambda: loader.state is LoadState.READY)
        self.assertTrue(ok)
        self.assertEqual(loader.active_gen, 5)

    # --- Лимиты и ошибки ---

    def test_memory_limit_exceeded(self):
        path = _write_wav(os.path.join(self.tmp, "mem.wav"), 48000, 2, seconds=1.0)
        with mock.patch.object(Mp3Loader, "MAX_MEMORY_BYTES", 1000):
            loader = self._load(path)
        self.assertIs(loader.state, LoadState.ERROR)
        res = loader.result
        self.assertEqual(res.error_key, "mp3_err_too_big")
        self.assertTrue(res.error_message)
        self.assertIsNone(res.buffer)
        self.assertEqual(len(self._errors), 1)

    def test_duration_limit_exceeded(self):
        path = _write_wav(os.path.join(self.tmp, "long.wav"), 48000, 2, seconds=0.5)
        with mock.patch.object(Mp3Loader, "MAX_DURATION_SECONDS", 0.1):
            loader = self._load(path)
        self.assertIs(loader.state, LoadState.ERROR)
        self.assertEqual(loader.result.error_key, "mp3_err_too_long")
        self.assertIsNone(loader.result.buffer)

    def test_default_limits(self):
        self.assertEqual(Mp3Loader.MAX_DURATION_SECONDS, 900.0)
        self.assertEqual(Mp3Loader.MAX_MEMORY_BYTES, 500 * 1024 * 1024)

    def test_file_not_found(self):
        loader = self._load(os.path.join(self.tmp, "nope.mp3"))
        self.assertIs(loader.state, LoadState.ERROR)
        self.assertEqual(loader.result.error_key, "mp3_err_not_found")
        self.assertEqual(len(self._errors), 1)
        self.assertEqual(self._ready, [])

    def test_unsupported_format(self):
        bad = os.path.join(self.tmp, "broken.mp3")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("это не аудио")
        loader = self._load(bad)
        self.assertIs(loader.state, LoadState.ERROR)
        self.assertEqual(loader.result.error_key, "mp3_err_format")

    # --- Прочее ---

    def test_progress_reported(self):
        path = _write_wav(os.path.join(self.tmp, "prog.wav"), 44100, 1, seconds=0.5)
        loader = self._load(path)
        self.assertIs(loader.state, LoadState.READY)
        self.assertTrue(self._progress, "прогресс должен публиковаться")
        self.assertLessEqual(max(self._progress), 1.0)
        self.assertGreaterEqual(min(self._progress), 0.0)
        self.assertAlmostEqual(self._progress[-1], 1.0, delta=1e-6)

    def test_unload_frees_buffer(self):
        path = _write_wav(os.path.join(self.tmp, "free.wav"), 48000, 2, seconds=0.25)
        loader = self._load(path)
        self.assertIsNotNone(loader.result.buffer)
        loader.unload()
        self.assertIs(loader.state, LoadState.IDLE)
        self.assertIsNone(loader.result.buffer)

    def test_result_dataclass_defaults(self):
        res = Mp3LoadResult()
        self.assertIs(res.state, LoadState.IDLE)
        self.assertIsNone(res.buffer)
        self.assertEqual(res.duration_samples, 0)
        self.assertEqual(res.error_key, "")

    def test_resample_numpy_only(self):
        for rel in ("core/mp3_loader.py", "core/time_stretch.py"):
            with open(os.path.join(ROOT, rel), "r", encoding="utf-8") as f:
                source = f.read()
            self.assertIsNone(
                re.search(r"^\s*(import|from)\s+scipy", source, re.MULTILINE),
                "scipy запрещён в {0}".format(rel),
            )
            self.assertIsNone(
                re.search(r"^\s*(import|from)\s+librosa", source, re.MULTILINE),
                "librosa запрещён в {0}".format(rel),
            )


if __name__ == "__main__":
    unittest.main()
