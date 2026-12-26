"""C1: интеграционные тесты Transport + Mp3Loader + TabMp3Store + AudioOut.

Проверяется: attach/detach, сохранение и автовосстановление привязки,
изоляция _mp3_gen от _synth_gen, get_clocks (mp3_sample только от mp3_offset_ms,
visual_sample только от sync_offset_ms), тишина MP3 в preroll (контракт
preroll_mutes_mp3 + реальный AudioOut-колбэк), read-only предупреждение
хранилища, i18n-ключи mp3_* в ru и en.
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import audio_out as ao
from core.models import Measure, Song, Track
from core.mp3_mixer import Mp3Mixer
from core.sync_map import SyncMap, SyncPoint, compute_timeline_sha256
from core.transport import Transport
from storage.tab_mp3_store import Mp3Binding, TabMp3Store

SR = 48000
BLOCK = 1024
SOURCE_SHA = "src-sha-c1"


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    """Минимальный двойник AudioOut: пишет публикации MP3 и отдаёт позицию."""

    def __init__(self, sr=SR):
        self.sample_rate = sr
        self.mp3_mixer = None
        self.mp3_state = None
        self.prepared_calls = []
        self.play_state = (False, 0, 0)
        self.is_running = False

    def set_mp3_mixer(self, mixer):
        self.mp3_mixer = mixer

    def set_mp3_state(self, state):
        self.mp3_state = state

    def set_prepared_audio(self, **kwargs):
        self.prepared_calls.append(kwargs)

    def get_smooth_playback_state(self):
        return self.play_state

    def seek_in_buffer(self, sample):
        pass

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False


def _song(total=SR * 4, bpm=120.0):
    measure = Measure(
        index=0, time_sig=(4, 4), start_sample=0, duration_sample=total, tempo_bpm=bpm
    )
    track = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures=[measure],
    )
    return Song(is_expanded=True, tracks=[track], sample_rate=SR)


def _write_wav(path, seconds=0.25, sr=SR, channels=2, value=0.5):
    n = int(sr * seconds)
    data = np.full((n, channels), value, dtype=np.float32)
    if channels == 1:
        data = data[:, 0]
    sf.write(str(path), data, int(sr), subtype="FLOAT")
    return path


def _wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class TransportMp3Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.song = _song()
        self.wav = _write_wav(os.path.join(self.tmp, "song.wav"))
        self._transports = []

    def tearDown(self):
        for tr in self._transports:
            try:
                tr.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    def _make_transport(self, audio=None, source_sha=SOURCE_SHA):
        tr = Transport(
            _FakeHandle(self.song),
            audio if audio is not None else _FakeAudio(),
            synth=None,
            song_ref="song.gp5",
            storage_dir=self.tmp,
            source_sha256=source_sha,
        )
        self._transports.append(tr)
        return tr

    def _attach_and_wait(self, tr, offset=0, path=None):
        ok = tr.attach_mp3(path or self.wav, offset)
        self.assertTrue(ok, "attach_mp3 должен принять путь")
        self.assertTrue(
            _wait_for(lambda: tr.mp3_available), "MP3 не загрузился за 10 сек"
        )
        return tr


class TransportMp3AttachTests(TransportMp3Base):
    def test_attach_detach_mp3(self):
        tr = self._make_transport()
        self.assertEqual(tr._mp3_gen, 0)
        self.assertFalse(tr.mp3_available)

        tr = self._attach_and_wait(tr)
        self.assertEqual(tr._mp3_gen, 1, "attach_mp3 увеличивает _mp3_gen")
        self.assertTrue(tr.mp3_available)
        self.assertIsNotNone(tr.mp3_binding)
        self.assertAlmostEqual(tr.mp3_duration_seconds, 0.25, delta=0.01)

        tl = compute_timeline_sha256(self.song)
        self.assertIsNotNone(
            TabMp3Store(self.tmp).get_binding(SOURCE_SHA, tl), "привязка сохранена в tab_mp3.json"
        )

        tr.detach_mp3()
        self.assertEqual(tr._mp3_gen, 2, "detach_mp3 увеличивает _mp3_gen")
        self.assertFalse(tr.mp3_available)
        self.assertIsNone(tr._mp3_buf)
        self.assertIsNone(tr.mp3_binding)
        self.assertIsNone(
            TabMp3Store(self.tmp).get_binding(SOURCE_SHA, tl), "привязка удалена из хранилища"
        )

    def test_binding_persisted(self):
        tr = self._make_transport()
        self._attach_and_wait(tr, offset=-150)
        tl = compute_timeline_sha256(self.song)
        binding = TabMp3Store(self.tmp).get_binding(SOURCE_SHA, tl)
        self.assertIsNotNone(binding)
        self.assertEqual(os.path.normcase(binding.mp3_path), os.path.normcase(str(self.wav)))
        self.assertEqual(binding.mp3_offset_ms, -150)
        self.assertIn("points", binding.sync_map)
        self.assertTrue(binding.created_at)

    def test_binding_restored_on_load(self):
        tl = compute_timeline_sha256(self.song)
        TabMp3Store(self.tmp).set_binding(
            SOURCE_SHA,
            tl,
            Mp3Binding(
                mp3_path=str(self.wav),
                mp3_offset_ms=-150,
                sync_map={"points": []},
                created_at="2026-01-01T00:00:00Z",
            ),
        )
        tr = self._make_transport()
        self.assertTrue(tr.restore_mp3_binding(), "привязка должна восстановиться")
        self.assertTrue(_wait_for(lambda: tr.mp3_available))
        self.assertEqual(tr.mp3_offset_ms, -150, "сдвиг восстановлен из привязки")
        self.assertEqual(tr._mp3_gen, 1)
        self.assertFalse(tr.restore_mp3_binding(), "повторное восстановление — no-op")

    def test_restore_missing_file_emits_error(self):
        tl = compute_timeline_sha256(self.song)
        TabMp3Store(self.tmp).set_binding(
            SOURCE_SHA,
            tl,
            Mp3Binding(mp3_path=os.path.join(self.tmp, "gone.mp3"), mp3_offset_ms=0),
        )
        errors = []
        tr = self._make_transport()
        tr.mp3_error.connect(lambda payload: errors.append(payload))
        self.assertFalse(tr.restore_mp3_binding())
        self.assertEqual(errors, ["mp3_err_not_found"])

    def test_demo_without_source_sha_does_not_persist(self):
        tr = self._make_transport(source_sha="")
        self._attach_and_wait(tr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "tab_mp3.json")))
        self.assertFalse(tr.restore_mp3_binding())

    def test_store_warning_surfaces(self):
        with open(os.path.join(self.tmp, "tab_mp3.json"), "w", encoding="utf-8") as f:
            f.write('{"schema_version": 99, "bindings": {}}')
        tr = self._make_transport()
        self.assertTrue(tr.mp3_store_read_only)
        self.assertTrue(tr.mp3_store_warning)


class TransportMp3ClocksTests(TransportMp3Base):
    def _playing(self, tr, audio, state):
        audio.is_running = True
        tr._is_playing = True
        audio.play_state = state

    def test_get_clocks_with_mp3(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        self._playing(tr, audio, (False, 6000, 2))
        clocks = tr.get_clocks()
        self.assertEqual(clocks.audible_sample, 6000)
        self.assertEqual(clocks.visual_sample, 6000)
        self.assertEqual(clocks.mp3_sample, 6000, "пустая SyncMap = identity")
        self.assertEqual(clocks.completed_loops, 2)
        self.assertTrue(clocks.mp3_available)
        self.assertFalse(clocks.in_preroll)

        audio.play_state = (False, 999999, 0)
        self.assertEqual(tr.get_clocks().mp3_sample, 11999, "mp3_sample зажат по длине буфера")

    def test_mp3_offset_applied_only_to_mp3_sample(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        self._playing(tr, audio, (False, 12000, 0))

        gen_before = tr._mp3_gen
        buf_before = tr._mp3_buf
        tr.set_mp3_offset(-150)  # -7200 сэмплов
        self.assertEqual(tr._mp3_gen, gen_before, "сдвиг не перезагружает файл")
        self.assertIs(tr._mp3_buf, buf_before)

        clocks = tr.get_clocks()
        self.assertEqual(clocks.audible_sample, 12000)
        self.assertEqual(clocks.visual_sample, 12000, "mp3_offset не влияет на курсор")
        self.assertEqual(clocks.mp3_sample, 4800, "mp3_offset сдвигает только mp3_sample")

        tr.set_sync_offset_ms(50)  # +2400 сэмплов (положительный = курсор отстаёт)
        clocks = tr.get_clocks()
        self.assertEqual(clocks.visual_sample, 9600, "sync_offset двигает только курсор")
        self.assertEqual(clocks.mp3_sample, 4800, "sync_offset не влияет на MP3")
        self.assertEqual(clocks.audible_sample, 12000)

    def test_mp3_offset_persisted_in_binding(self):
        tr = self._make_transport()
        self._attach_and_wait(tr, offset=0)
        tr.set_mp3_offset(-200)
        tl = compute_timeline_sha256(self.song)
        binding = TabMp3Store(self.tmp).get_binding(SOURCE_SHA, tl)
        self.assertIsNotNone(binding)
        self.assertEqual(binding.mp3_offset_ms, -200)
        self.assertEqual(tr.mp3_offset_ms, -200)

    def test_preroll_contract_and_clocks(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self.assertTrue(tr.preroll_mutes_mp3, "контракт: MP3 молчит в preroll")
        self._attach_and_wait(tr)
        tr._play_start_sample = 12000
        self._playing(tr, audio, (True, 500, 0))
        clocks = tr.get_clocks()
        self.assertTrue(clocks.in_preroll)
        self.assertEqual(clocks.audible_sample, 12000, "во время отсчёта позиция = точка A")
        self.assertEqual(clocks.mp3_sample, 11999, "mp3_sample зажат по длине буфера")

    def test_mp3_gen_isolated_from_synth_gen(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self.assertEqual(tr._synth_gen, 0)
        self._attach_and_wait(tr)
        self.assertEqual(tr._mp3_gen, 1)
        self.assertEqual(tr._synth_gen, 0, "attach_mp3 не трогает генерацию синтезатора")

        tr._synth_gen += 1
        self.assertEqual(tr._mp3_gen, 1, "сборка синтезатора не отменяет MP3")

        tr.detach_mp3()
        self.assertEqual(tr._mp3_gen, 2)
        self.assertEqual(tr._synth_gen, 1, "detach_mp3 не трогает генерацию синтезатора")

        tr.release_buffers()
        self.assertEqual(tr._synth_gen, 2)
        self.assertEqual(tr._mp3_gen, 3)

    def test_mp3_signals_ready_and_error(self):
        from PySide6.QtCore import QCoreApplication

        # Эмит идёт из потока загрузчика -> Qt ставит вызов в очередь главного потока,
        # поэтому в тесте крутим обработку событий (в приложении это делает event loop).
        app = QCoreApplication.instance() or QCoreApplication([])
        ready = []
        errors = []
        tr = self._make_transport()
        tr.mp3_ready.connect(lambda duration: ready.append(duration))
        tr.mp3_error.connect(lambda payload: errors.append(payload))

        self._attach_and_wait(tr)
        deadline = time.time() + 10.0
        while time.time() < deadline and not ready:
            app.processEvents()
            time.sleep(0.01)
        self.assertTrue(ready, "сигнал mp3_ready не пришёл")
        self.assertAlmostEqual(ready[0], 0.25, delta=0.02)

        tr.attach_mp3(os.path.join(self.tmp, "missing.mp3"))
        deadline = time.time() + 10.0
        while time.time() < deadline and not errors:
            app.processEvents()
            time.sleep(0.01)
        self.assertTrue(errors, "сигнал mp3_error не пришёл")
        self.assertEqual(errors[0], "mp3_err_not_found")


class TransportSyncMapTests(TransportMp3Base):
    """C2: карта опорных точек -> сохранение, выравнивание буфера, часы."""

    SONG_TOTAL = SR * 4  # 192000 сэмплов (4 секунды)

    def _playing(self, tr, audio, state):
        audio.is_running = True
        tr._is_playing = True
        audio.play_state = state

    def _two_points(self):
        return SyncMap(points=[SyncPoint(0, 0), SyncPoint(12000, 12000)])

    def test_set_sync_map_persisted_to_store(self):
        tr = self._make_transport()
        self._attach_and_wait(tr)
        tr.set_sync_map(SyncMap(points=[SyncPoint(0, 0), SyncPoint(48000, 24000)]))
        tl = compute_timeline_sha256(self.song)
        binding = TabMp3Store(self.tmp).get_binding(SOURCE_SHA, tl)
        self.assertIsNotNone(binding)
        self.assertEqual(
            binding.sync_map,
            {"points": [{"tab": 0, "mp3": 0}, {"tab": 48000, "mp3": 24000}]},
            "карта сохранена в tab_mp3.json",
        )
        self.assertEqual(len(tr.sync_map.points), 2)

    def test_mp3_gen_unchanged_by_set_sync_map(self):
        tr = self._make_transport()
        self._attach_and_wait(tr)
        gen = tr._mp3_gen
        sync_gen = tr._mp3_sync_gen
        tr.set_sync_map(self._two_points())
        self.assertEqual(tr._mp3_gen, gen, "правка карты не перечитывает MP3")
        self.assertEqual(tr._mp3_sync_gen, sync_gen + 1, "_mp3_sync_gen растёт")

    def test_alignment_produces_aligned_buffer_and_identity_affine(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        self.assertFalse(tr.mp3_aligned_by_sync_map, "без карты играет исходный буфер")
        tr.set_sync_map(self._two_points())
        self.assertTrue(
            _wait_for(lambda: tr.mp3_aligned_by_sync_map),
            "фоновое выравнивание не завершилось за 10 сек",
        )
        state = audio.mp3_state
        self.assertIsNotNone(state)
        buf, slope, intercept = state
        self.assertEqual(slope, 1.0, "после выравнивания снимок identity: slope")
        self.assertEqual(intercept, 0, "после выравнивания снимок identity: intercept")
        self.assertEqual(int(buf.shape[0]), self.SONG_TOTAL, "длина буфера = длина песни")
        self.assertEqual(buf.dtype, np.float32)
        self.assertEqual(int(buf.shape[1]), 2)

    def test_clear_sync_map_restores_raw_buffer(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        tr.set_sync_map(self._two_points())
        self.assertTrue(_wait_for(lambda: tr.mp3_aligned_by_sync_map))

        tr.set_sync_map(SyncMap())
        self.assertFalse(tr.mp3_aligned_by_sync_map)
        self.assertIs(tr._mp3_buf, tr._mp3_raw_buf, "снова играет исходный буфер")
        buf, slope, intercept = audio.mp3_state
        self.assertEqual(int(buf.shape[0]), 12000)
        self.assertEqual(slope, 1.0)
        self.assertEqual(intercept, 0)

    def test_sync_map_restored_on_load(self):
        tl = compute_timeline_sha256(self.song)
        TabMp3Store(self.tmp).set_binding(
            SOURCE_SHA,
            tl,
            Mp3Binding(
                mp3_path=str(self.wav),
                mp3_offset_ms=0,
                sync_map={"points": [{"tab": 0, "mp3": 0}, {"tab": 12000, "mp3": 12000}]},
                created_at="2026-01-01T00:00:00Z",
            ),
        )
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self.assertTrue(tr.restore_mp3_binding())
        self.assertTrue(_wait_for(lambda: tr.mp3_available))
        self.assertEqual(len(tr.sync_map.points), 2, "карта восстановлена из привязки")
        self.assertTrue(
            _wait_for(lambda: tr.mp3_aligned_by_sync_map),
            "выравнивание запускается автоматически после загрузки",
        )
        self.assertEqual(audio.mp3_state[1], 1.0)
        self.assertEqual(audio.mp3_state[2], 0)

    def test_get_clocks_uses_sync_map_before_alignment(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        # белый ящик: карта + «сырой» буфер, фоновое выравнивание не запускалось
        raw = np.zeros((12000, 2), dtype=np.float32)
        tr._mp3_buf = raw
        tr._mp3_raw_buf = raw
        tr._mp3_aligned = False
        tr._sync_map = SyncMap(points=[SyncPoint(0, 0), SyncPoint(self.SONG_TOTAL, 96000)])
        tr._play_start_sample = 12000
        self._playing(tr, audio, (False, 12000, 0))

        clocks = tr.get_clocks()
        self.assertEqual(clocks.audible_sample, 12000)
        self.assertEqual(clocks.mp3_sample, 6000, "mp3_sample считается по SyncMap (1:2)")
        self.assertEqual(tr._mp3_affine(SR), (0.5, 0), "аффинный снимок по карте")

    def test_set_mp3_offset_rebuilds_alignment(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        tr.set_sync_map(self._two_points())
        self.assertTrue(_wait_for(lambda: tr.mp3_aligned_by_sync_map))
        first_buf = audio.mp3_state[0]
        gen = tr._mp3_gen

        tr.set_mp3_offset(-150)
        self.assertEqual(tr._mp3_gen, gen, "сдвиг MP3 не перечитывает файл")
        self.assertTrue(
            _wait_for(
                lambda: tr.mp3_aligned_by_sync_map and audio.mp3_state[0] is not first_buf
            ),
            "выравнивание пересобралось с новым сдвигом",
        )
        self.assertEqual(audio.mp3_state[1], 1.0)
        self.assertEqual(audio.mp3_state[2], 0, "сдвиг запечён в буфер (tab_offset)")

    def test_detach_clears_alignment(self):
        tr = self._make_transport()
        self._attach_and_wait(tr)
        tr.set_sync_map(self._two_points())
        self.assertTrue(_wait_for(lambda: tr.mp3_aligned_by_sync_map))
        tr.detach_mp3()
        self.assertFalse(tr.mp3_aligned_by_sync_map)
        self.assertIsNone(tr._mp3_raw_buf)
        self.assertIsNone(tr._mp3_buf)
        self.assertEqual(len(tr.sync_map.points), 0)

    def test_mp3_duration_samples_property(self):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self.assertEqual(tr.mp3_duration_samples, 0)
        self._attach_and_wait(tr)
        self.assertEqual(tr.mp3_duration_samples, 12000, "0.25 сек @ 48 кГц")
        tr.set_sync_map(self._two_points())
        self.assertTrue(_wait_for(lambda: tr.mp3_aligned_by_sync_map))
        self.assertEqual(
            tr.mp3_duration_samples, 12000, "длительность MP3 не зависит от выравнивания"
        )


class _Status:
    output_underflow = False


class _FakeStream:
    instances: list = []

    def __init__(self, **kw):
        self.kw = kw
        self.latency = 0.01
        self._active = False
        self.callback = kw.get("callback")
        _FakeStream.instances.append(self)

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False

    def close(self) -> None:
        self._active = False


def _tick(stream, frames=BLOCK):
    data = np.zeros((frames, 2), dtype=np.float32)
    stream.callback(data, frames, None, _Status())
    return data


class AudioOutMp3PrerollTests(unittest.TestCase):
    """C1: реальный аудио-колбэк — MP3 молчит в preroll и звучит в теле."""

    def setUp(self):
        _FakeStream.instances = []
        p_stream = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p_dev = mock.patch.object(ao, "resolve_output_device", return_value=(0, SR))
        p_stream.start()
        p_dev.start()
        self.addCleanup(p_stream.stop)
        self.addCleanup(p_dev.stop)

    def test_preroll_mutes_mp3_in_audio_callback(self):
        out = ao.AudioOut("fake-device", blocksize=BLOCK)
        mixer = Mp3Mixer()
        out.set_mp3_mixer(mixer)
        mp3_buf = np.full((4 * BLOCK, 2), 0.40, dtype=np.float32)
        out.set_mp3_state((mp3_buf, 1.0, 0))
        preroll = np.full((BLOCK, 2), 0.10, dtype=np.float32)
        body = np.full((2 * BLOCK, 2), 0.30, dtype=np.float32)
        out.set_prepared_audio(preroll, [body], [1.0], False, 0, 2 * BLOCK, 1.0)
        out.start()
        stream = _FakeStream.instances[-1]

        b1 = _tick(stream)  # блок отсчёта
        b2 = _tick(stream)  # блок тела
        np.testing.assert_allclose(b1, 0.10, atol=1e-5, err_msg="в preroll звучит только preroll")
        self.assertGreater(float(np.abs(b2).max()), 0.5, "в теле MP3 подмешан к синтезатору")
        self.assertLessEqual(float(np.abs(b2).max()), 1.0, "клиппинг не превышает 1.0")
        out.stop()

    def test_no_mp3_state_keeps_old_path(self):
        out = ao.AudioOut("fake-device", blocksize=BLOCK)
        body = np.full((2 * BLOCK, 2), 0.30, dtype=np.float32)
        out.set_prepared_audio(
            np.zeros((0, 2), dtype=np.float32), [body], [1.0], False, 0, 2 * BLOCK, 1.0
        )
        out.start()
        stream = _FakeStream.instances[-1]
        b1 = _tick(stream)
        expected = float(np.tanh(np.float32(0.30) * 0.95) * 1.05)
        self.assertAlmostEqual(float(b1[0, 0]), expected, delta=1e-4)
        out.stop()


class Mp3I18nKeysTests(unittest.TestCase):
    def test_i18n_mp3_keys_ru_en(self):
        from ui.i18n import STRINGS

        keys = (
            "mp3_load_btn",
            "mp3_remove_btn",
            "mp3_no_mp3",
            "mp3_loading",
            "mp3_ready",
            "mp3_error",
            "mp3_balance_synth",
            "mp3_balance_mp3",
            "mp3_menu_title",
            "mp3_menu_attach",
            "mp3_menu_detach",
            "mp3_offset_lbl",
            "mp3_store_ro_warn",
            "mp3_err_not_found",
            "mp3_err_too_long",
            "mp3_err_too_big",
            "mp3_err_format",
        )
        for lang in ("ru", "en"):
            for key in keys:
                value = STRINGS.get(lang, {}).get(key, "")
                self.assertTrue(value, "нет ключа {0} в {1}".format(key, lang))
                self.assertNotEqual(value, key)


if __name__ == "__main__":
    unittest.main()

