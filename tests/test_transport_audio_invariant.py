"""Регрессионные тесты аудио-инварианта Transport/AudioOut.

Воспроизводят два бага из реального прогона:
  1. самопроизвольный звук, когда транспорт остановлен (seek / смена трека / пересборка);
  2. двоение и ускорение 2x после повторного нажатия «Старт».

Тесты работают без звуковой карты: sd.OutputStream подменяется фейком.
"""

import os
import sys
import threading
import time
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import audio_out as ao
from core.models import LoopRegion, Measure, Song, Track
from core.transport import Transport

BLOCK = 1024


class _Status:
    """Заглушка sd.CallbackFlags."""

    output_underflow = False


class _FakeStream:
    """Заглушка sounddevice.OutputStream: считает потоки и умеет «тикать» колбэком."""

    instances: list["_FakeStream"] = []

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


def _live_streams() -> list:
    return [s for s in _FakeStream.instances if s.active]


def _tick(out: ao.AudioOut, stream: _FakeStream, frames: int = BLOCK) -> np.ndarray:
    """Один блок «звуковой карты»: PortAudio вызывает колбэк живого потока."""
    data = np.zeros((frames, 2), dtype=np.float32)
    stream.callback(data, frames, None, _Status())
    return data


def _tone(samples: int) -> np.ndarray:
    return np.full((samples, 2), 0.4, dtype=np.float32)


def _make_song(total: int = 48000 * 4) -> Song:
    measure = Measure(
        index=0,
        time_sig=(4, 4),
        start_sample=0,
        duration_sample=total,
        tempo_bpm=120.0,
    )
    track = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        volume=1.0,
        is_muted=False,
        measures=[measure],
    )
    return Song(title="inv", artist="test", sample_rate=48000, tracks=[track], is_expanded=True)


class _FakeHandle:
    def __init__(self, song: Song) -> None:
        self._song = song

    def get_song(self) -> Song:
        return self._song


class _AudioInvariantBase(unittest.TestCase):
    """Общая обвязка: подменяем звуковое устройство и поток."""

    def setUp(self) -> None:
        _FakeStream.instances = []
        p_stream = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p_dev = mock.patch.object(ao, "resolve_output_device", return_value=(0, 48000))
        p_stream.start()
        p_dev.start()
        self.addCleanup(p_stream.stop)
        self.addCleanup(p_dev.stop)

    def _make_audio(self) -> ao.AudioOut:
        return ao.AudioOut("fake-device", blocksize=BLOCK)

    def _make_transport(self) -> Transport:
        song = _make_song()
        tr = Transport(_FakeHandle(song), self._make_audio(), synth=None)
        tr.metro_mode = "off"
        tr._track_buffers_1x = [_tone(song.total_samples())]
        tr._track_volumes = [1.0]
        tr._track_muted = [False]
        tr._solo_idx = None
        tr._tracks_ready = True
        return tr


class AudioOutInvariantTests(_AudioInvariantBase):
    """Баг 1 (звук в паузе) и баг 2 (два потока, 2x) на уровне AudioOut."""

    def test_seek_while_stopped_keeps_silence(self) -> None:
        out = self._make_audio()
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(2048)], [1.0], False, 0, 2048, 1.0)
        out.start()
        self.assertEqual(len(_FakeStream.instances), 1)
        stream = _FakeStream.instances[0]

        # Проигрываем до естественного конца трека (не петля).
        self.assertGreater(float(np.abs(_tick(out, stream)).max()), 0.0)
        _tick(out, stream)
        _tick(out, stream)
        self.assertFalse(out.is_running, "после конца трека воспроизведение должно остановиться")

        # В паузе пользователь кликает по табу (seek) и переключает партию.
        out.seek_in_buffer(0)
        out.set_track_gains([1.0])
        silent = _tick(out, stream)
        self.assertEqual(float(np.abs(silent).max()), 0.0, "seek при остановке не должен включать звук")

    def test_repeated_start_does_not_create_second_stream(self) -> None:
        out = self._make_audio()
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(4096)], [1.0], True, 0, 4096, 1.0)
        out.start()
        out.start()
        out.start()
        self.assertEqual(len(_FakeStream.instances), 1, "повторный start() не должен плодить OutputStream")
        self.assertEqual(len(_live_streams()), 1)

    def test_play_after_natural_end_reuses_single_stream(self) -> None:
        out = self._make_audio()
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(2048)], [1.0], False, 0, 2048, 1.0)
        out.start()
        stream = _FakeStream.instances[0]
        for _ in range(3):
            _tick(out, stream)
        self.assertFalse(out.is_running)

        # Нажали «Старт» после конца трека: поток один, скорость 1x.
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(2048)], [1.0], False, 0, 2048, 1.0)
        out.start()
        self.assertEqual(len(_FakeStream.instances), 1, "второй OutputStream создавать нельзя")
        self.assertEqual(len(_live_streams()), 1)
        out.seek_in_buffer(0)
        self.assertGreater(float(np.abs(_tick(out, stream)).max()), 0.0)
        self.assertEqual(out.play_cursor, BLOCK, "один колбэк = один блок (нет 2x скорости)")

    def test_stop_closes_stream_and_is_idempotent(self) -> None:
        out = self._make_audio()
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(4096)], [1.0], True, 0, 4096, 1.0)
        out.start()
        out.stop()
        out.stop()
        self.assertFalse(out.is_running)
        self.assertEqual(len(_live_streams()), 0, "stop() обязан закрыть OutputStream")

    def test_callback_is_silent_when_stopped(self) -> None:
        out = self._make_audio()
        out.set_prepared_audio(np.zeros((0, 2), np.float32), [_tone(4096)], [1.0], True, 0, 4096, 1.0)
        out.start()
        stream = _FakeStream.instances[0]
        out.stop()
        # Даже если «карта» дёрнет колбэк уже закрытого потока — только тишина.
        data = np.zeros((BLOCK, 2), dtype=np.float32)
        stream.callback(data, BLOCK, None, _Status())
        self.assertEqual(float(np.abs(data).max()), 0.0)


class TransportInvariantTests(_AudioInvariantBase):
    """Сценарии из видео: seek/смена трека в паузе и повторный «Старт»."""

    def test_seek_and_track_change_while_stopped_never_start_audio(self) -> None:
        tr = self._make_transport()
        self.assertFalse(tr.is_playing)
        # Петля на половину песни: seek за её пределами запускает пересборку буфера.
        tr.loop = LoopRegion(0, 96000, 1.0, 0.05, 0)

        tr.seek_to_sample(150000)
        deadline = time.time() + 5.0
        while tr.is_rebuilding_buffer and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(tr.is_rebuilding_buffer, "пересборка буфера должна завершиться")

        # Клик по табу (предпросмотр) и смена активной партии в списке.
        tr.preview_segment_notes(48000, 12000)
        tr.target_track_idx = 0
        tr.audio.set_track_gains(tr._compute_effective_gains())

        self.assertFalse(tr.is_playing)
        self.assertFalse(tr.audio.is_running)
        self.assertEqual(_FakeStream.instances, [], "в паузе OutputStream не создаётся")

    def test_repeated_play_does_not_double_streams_or_speed(self) -> None:
        tr = self._make_transport()
        tr.play()
        self.assertTrue(tr.is_playing)
        tr.play()
        tr.play()
        self.assertEqual(len(_FakeStream.instances), 1)
        self.assertEqual(len(_live_streams()), 1)
        stream = _FakeStream.instances[0]
        tr.audio.seek_in_buffer(0)
        self.assertGreater(float(np.abs(_tick(tr.audio, stream)).max()), 0.0)
        self.assertEqual(tr.audio.play_cursor, BLOCK, "один колбэк = один блок (нет 2x скорости)")

    def test_seek_after_natural_end_then_start_keeps_single_stream(self) -> None:
        tr = self._make_transport()
        tr.play()
        stream = _FakeStream.instances[0]
        total = tr.song_handle.get_song().total_samples()
        # B5.4: перед телом песни по умолчанию звучит 1 такт отсчёта (preroll),
        # поэтому доигрываем preroll + трек.
        preroll = tr.preroll_total_samples
        for _ in range((preroll + total) // BLOCK + 3):
            _tick(tr.audio, stream)
        self.assertFalse(tr.is_playing, "после конца трека транспорт сам уходит в паузу")

        # Клик по табу в паузе: тишина, звук не запускается.
        tr.seek_to_sample(48000)
        self.assertEqual(float(np.abs(_tick(tr.audio, stream)).max()), 0.0)

        # Нажали «Старт»: поток остаётся один, звук пошёл.
        tr.play()
        self.assertTrue(tr.is_playing)
        self.assertEqual(len(_FakeStream.instances), 1, "второй OutputStream создавать нельзя")
        self.assertEqual(len(_live_streams()), 1)
        self.assertGreater(float(np.abs(_tick(tr.audio, stream)).max()), 0.0)

    def test_stop_closes_stream(self) -> None:
        tr = self._make_transport()
        tr.play()
        self.assertEqual(len(_live_streams()), 1)
        tr.stop()
        tr.stop()
        self.assertEqual(len(_live_streams()), 0)
        self.assertFalse(tr.is_playing)

    def test_stop_during_rebuild_does_not_freeze_transport(self) -> None:
        tr = self._make_transport()
        tr.loop = LoopRegion(0, 96000, 1.0, 0.05, 0)
        original = tr._slice_tracks_and_metro
        started = threading.Event()

        def slow_slice(*args, **kwargs):
            started.set()
            time.sleep(0.2)
            return original(*args, **kwargs)

        tr._slice_tracks_and_metro = slow_slice
        tr.seek_to_sample(150000)  # запускает фоновую пересборку
        self.assertTrue(started.wait(2.0), "фоновая пересборка должна была стартовать")
        tr.stop()  # инвалидирует поколение сборки

        deadline = time.time() + 5.0
        while tr.is_rebuilding_buffer and time.time() < deadline:
            time.sleep(0.01)
        self.assertFalse(tr.is_rebuilding_buffer, "флаг пересборки не должен залипать после stop()")


if __name__ == "__main__":
    unittest.main()
