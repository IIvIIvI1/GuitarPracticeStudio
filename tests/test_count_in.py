"""B5.4: тесты отсчёта (Count-in) и умного разгона петли.

Часть 1 — чистая логика core/count_in.py (без Qt и звуковой карты).
Часть 2 — Transport/AudioOut с фейковым OutputStream (без реального звука).
"""

import os
import sys
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import audio_out as ao
from core.count_in import (
    COUNT_IN_BAR_CHOICES,
    DEFAULT_COUNT_IN_BARS,
    EMPTY_PLAN,
    FAST_BPM,
    LOOP_EVERY,
    LOOP_FIRST,
    LOOP_OFF,
    MAX_COUNT_IN_SECONDS,
    MAX_FAST_BARS,
    MAX_SLOW_CLICKS,
    MODE_CLICKS,
    MODE_PREROLL,
    bar_pulses,
    clamp_count_in_bars,
    count_in_time_sig,
    is_pickup_measure,
    measure_index_at,
    plan_count_in,
    pulse_glyph,
)
from core.models import LoopRegion, Measure, Song, Track
from core.transport import Transport

SR = 48000


def _song(specs, sr=SR):
    """specs: список (time_sig, tempo_bpm, duration_samples)."""
    measures = []
    cur = 0
    for i, (ts, bpm, dur) in enumerate(specs):
        measures.append(
            Measure(
                index=i,
                time_sig=ts,
                start_sample=cur,
                duration_sample=dur,
                tempo_bpm=bpm,
                beats=[],
            )
        )
        cur += dur
    track = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures=measures,
    )
    return Song(title="count-in", artist="test", sample_rate=sr, tracks=[track], is_expanded=True)


def _bar44(bpm=120.0, sr=SR):
    """Длительность такта 4/4 в сэмплах."""
    return int(round((60.0 / bpm) * 4 * sr))


class CountInPlanTests(unittest.TestCase):
    """Чистая логика: режимы, граничные случаи темпа, пикап, память."""

    def test_default_one_bar_clicks(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar), ((4, 4), 120.0, bar)])
        plan = plan_count_in(song, 0)  # дефолты: 1 такт, клики, 1-й круг

        self.assertEqual(plan.mode, MODE_CLICKS)
        self.assertEqual(plan.clicks, 4)
        self.assertEqual(plan.pulse_samples, 24000)
        self.assertEqual(plan.total_samples, bar)
        self.assertAlmostEqual(plan.beats, 4.0)
        self.assertEqual(plan.pulse_beats, 1.0)
        self.assertFalse(plan.visual_pulse_only)
        self.assertFalse(plan.repeat_each_loop)
        self.assertFalse(plan.fallback_used)
        self.assertEqual(DEFAULT_COUNT_IN_BARS, 1)
        self.assertEqual(COUNT_IN_BAR_CHOICES, (0, 1, 2, 4))

    def test_zero_bars_and_loop_off_are_silent(self):
        song = _song([((4, 4), 120.0, _bar44())])
        self.assertEqual(plan_count_in(song, 0, bars=0), EMPTY_PLAN)
        self.assertEqual(plan_count_in(song, 0, bars=2, loop_mode=LOOP_OFF), EMPTY_PLAN)
        self.assertEqual(
            plan_count_in(song, 0, bars=4, mode=MODE_PREROLL, loop_mode=LOOP_OFF), EMPTY_PLAN
        )

    def test_two_and_four_bars(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar)] * 6)
        self.assertEqual(plan_count_in(song, 0, bars=2).clicks, 8)
        self.assertEqual(plan_count_in(song, 0, bars=4).clicks, 16)
        self.assertEqual(plan_count_in(song, 0, bars=2).total_samples, 2 * bar)

    def test_preroll_falls_back_to_clicks_when_a_is_first_bar(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar), ((4, 4), 120.0, bar)])
        plan = plan_count_in(song, 0, mode=MODE_PREROLL, bars=1)

        self.assertTrue(plan.fallback_used, "A == 0 → автоматический откат на клики")
        self.assertEqual(plan.mode, MODE_CLICKS)
        self.assertEqual(plan.clicks, 4)
        self.assertEqual(plan.preroll_start_sample, 0)
        self.assertEqual(plan.preroll_end_sample, 0)

    def test_preroll_plays_previous_bar(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar)] * 4)
        plan = plan_count_in(song, 2 * bar, mode=MODE_PREROLL, bars=1)

        self.assertFalse(plan.fallback_used)
        self.assertEqual(plan.mode, MODE_PREROLL)
        self.assertEqual(plan.clicks, 0)
        self.assertEqual(plan.preroll_start_sample, bar)       # такт A − 1
        self.assertEqual(plan.preroll_end_sample, 2 * bar)     # ровно точка A
        self.assertEqual(plan.total_samples, bar)
        self.assertAlmostEqual(plan.beats, 4.0)

    def test_preroll_mid_bar_ends_exactly_at_start(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar)] * 4)
        start = 2 * bar + 24000  # середина 3-го такта
        plan = plan_count_in(song, start, mode=MODE_PREROLL, bars=1)

        self.assertEqual(
            plan.preroll_end_sample, start, "разгон обязан закончиться точно в точке старта"
        )
        self.assertEqual(plan.total_samples, bar)
        self.assertEqual(plan.preroll_start_sample, bar + 24000)

    def test_pickup_uses_first_full_bar_time_signature(self):
        # Такт 0 — затакт (1 доля 4/4), такт 1 — полный 3/4
        pickup = 12000
        full34 = int(round((60.0 / 120.0) * 3 * SR))
        song = _song(
            [((4, 4), 120.0, pickup), ((3, 4), 120.0, full34), ((3, 4), 120.0, full34)]
        )

        self.assertTrue(is_pickup_measure(song.tracks[0].measures[0], SR))
        self.assertFalse(is_pickup_measure(song.tracks[0].measures[1], SR))
        self.assertEqual(count_in_time_sig(song, 0), (3, 4))

        plan_pickup = plan_count_in(song, 0, bars=1)
        self.assertEqual(plan_pickup.clicks, 3, "отсчёт по размеру первого полного такта (3/4)")
        plan_full = plan_count_in(song, pickup, bars=1)
        self.assertEqual(plan_full.clicks, 3)

    def test_fast_tempo_uses_large_beats_and_limits_bars(self):
        bar = _bar44(bpm=200.0)
        song = _song([((4, 4), 200.0, bar)] * 6)
        plan = plan_count_in(song, 0, bars=4)

        self.assertTrue(plan.visual_pulse_only, "> 180 BPM: только мягкий пульс без цифр")
        self.assertEqual(plan.pulse_beats, 2.0)
        self.assertEqual(plan.bars, MAX_FAST_BARS, "быстрый темп ограничивает разгон 2 тактами")
        self.assertEqual(plan.clicks, 4, "2 крупные доли × 2 такта")
        self.assertEqual(plan.pulse_samples, int(round((bar / 4.0) * 2)))
        self.assertAlmostEqual(plan.beats, 8.0)
        self.assertGreater(200.0, FAST_BPM)

    def test_slow_tempo_limits_clicks(self):
        bar = _bar44(bpm=50.0)
        song = _song([((4, 4), 50.0, bar)] * 4)
        plan = plan_count_in(song, 0, bars=2)

        self.assertEqual(plan.clicks, MAX_SLOW_CLICKS, "< 60 BPM: не больше 3–4 ударов")
        self.assertFalse(plan.visual_pulse_only)
        self.assertEqual(plan.pulse_samples, int(round(60.0 / 50.0 * SR)))
        self.assertEqual(plan.total_samples, MAX_SLOW_CLICKS * plan.pulse_samples)

    def test_compound_meter_6_8(self):
        self.assertEqual(bar_pulses(6, 8), 2)
        self.assertEqual(bar_pulses(9, 8), 3)
        self.assertEqual(bar_pulses(4, 4), 4)
        bar = int(round((60.0 / 120.0) * 6 * (4.0 / 8.0) * SR))
        song = _song([((6, 8), 120.0, bar)] * 3)
        plan = plan_count_in(song, 0, bars=1)
        self.assertEqual(plan.clicks, 2)
        self.assertAlmostEqual(plan.beats, 3.0, "6/8 = 3 четвертных доли")

    def test_memory_cap(self):
        bar = _bar44(bpm=60.0)
        song = _song([((4, 4), 60.0, bar)] * 6)
        plan = plan_count_in(song, 0, bars=4)
        self.assertLessEqual(plan.total_samples, int(MAX_COUNT_IN_SECONDS * SR))
        self.assertEqual(plan.total_samples, plan.clicks * plan.pulse_samples)

    def test_speed_scales_pulse_and_tempo_edges(self):
        bar130 = _bar44(bpm=130.0)
        song = _song([((4, 4), 130.0, bar130)] * 4)
        normal = plan_count_in(song, 0, bars=1, speed=0.5)   # 65 BPM — не медленный
        self.assertEqual(normal.clicks, 4)
        self.assertFalse(normal.visual_pulse_only)
        self.assertEqual(normal.pulse_samples, int(round((bar130 / 4.0) / 0.5)))

        bar110 = _bar44(bpm=110.0)
        slow = _song([((4, 4), 110.0, bar110)] * 4)
        slow_plan = plan_count_in(slow, 0, bars=2, speed=0.5)  # 55 BPM — медленный
        self.assertEqual(slow_plan.clicks, MAX_SLOW_CLICKS)

    def test_loop_mode_repeat_flag(self):
        bar = _bar44()
        song = _song([((4, 4), 120.0, bar)] * 4)
        self.assertFalse(plan_count_in(song, 0, bars=1, loop_mode=LOOP_FIRST).repeat_each_loop)
        self.assertTrue(plan_count_in(song, 0, bars=1, loop_mode=LOOP_EVERY).repeat_each_loop)
        self.assertTrue(
            plan_count_in(song, bar, bars=1, mode=MODE_PREROLL, loop_mode=LOOP_EVERY).repeat_each_loop
        )

    def test_clamp_bars_and_glyph_and_index(self):
        self.assertEqual(clamp_count_in_bars(0), 0)
        self.assertEqual(clamp_count_in_bars(1), 1)
        self.assertEqual(clamp_count_in_bars(2), 2)
        self.assertEqual(clamp_count_in_bars(4), 4)
        self.assertEqual(clamp_count_in_bars(3), 2)
        self.assertEqual(clamp_count_in_bars(9), 4)
        self.assertEqual(clamp_count_in_bars("abc"), DEFAULT_COUNT_IN_BARS)

        self.assertEqual(pulse_glyph(4.0, 2.0), "●")
        self.assertEqual(pulse_glyph(2.0, 2.0), "○")
        self.assertEqual(pulse_glyph(0.0, 2.0), "●")

        bar = _bar44()
        song = _song([((4, 4), 120.0, bar)] * 3)
        self.assertEqual(measure_index_at(song, 0), 0)
        self.assertEqual(measure_index_at(song, bar + 1), 1)
        self.assertEqual(measure_index_at(song, 3 * bar + 100), 2)


# --- Часть 2: AudioOut / Transport с фейковым OutputStream (без звуковой карты) ---

BLOCK = 1024


class _Status:
    """Заглушка sd.CallbackFlags."""

    output_underflow = False


class _FakeStream:
    """Заглушка sounddevice.OutputStream: считает потоки и умеет «тикать» колбэком."""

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


class _FakeAudioBase(unittest.TestCase):
    def setUp(self):
        _FakeStream.instances = []
        p_stream = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p_dev = mock.patch.object(ao, "resolve_output_device", return_value=(0, SR))
        p_stream.start()
        p_dev.start()
        self.addCleanup(p_stream.stop)
        self.addCleanup(p_dev.stop)

    def _make_audio(self):
        return ao.AudioOut("fake-device", blocksize=BLOCK)


class PrerollEachLoopTests(_FakeAudioBase):
    """B5.4: preroll повторяется перед каждым кругом только по флагу."""

    def _prepare(self, each_loop):
        out = self._make_audio()
        preroll = np.full((BLOCK, 2), 0.10, dtype=np.float32)
        body = np.full((2 * BLOCK, 2), 0.50, dtype=np.float32)
        out.set_prepared_audio(
            preroll, [body], [1.0], True, 0, 2 * BLOCK, 1.0, preroll_each_loop=each_loop
        )
        out.start()
        return out, _FakeStream.instances[0]

    def test_preroll_repeats_each_loop_when_enabled(self):
        out, stream = self._prepare(True)
        b1 = _tick(stream)  # preroll
        b2 = _tick(stream)  # тело 1
        _tick(stream)       # тело 2 → конец круга, сброс preroll
        b4 = _tick(stream)  # снова preroll
        self.assertLess(float(np.abs(b1).max()), 0.2, "первый блок — тихий preroll")
        self.assertGreater(float(np.abs(b2).max()), 0.3, "далее — громкое тело петли")
        self.assertEqual(out.loops_completed, 1)
        self.assertLess(float(np.abs(b4).max()), 0.2, "на 2-м круге снова играет preroll")

    def test_preroll_plays_once_by_default(self):
        out, stream = self._prepare(False)
        _tick(stream)
        _tick(stream)
        _tick(stream)
        b4 = _tick(stream)
        self.assertEqual(out.loops_completed, 1)
        self.assertGreater(float(np.abs(b4).max()), 0.3, "без флага 2-й круг идёт без разгона")


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class CountInTransportTests(_FakeAudioBase):
    """B5.4: Transport исполняет план отсчёта и НЕ сдвигает audible_sample_pos."""

    def _make_transport(self, bars=1, mode=MODE_CLICKS, loop_mode=LOOP_FIRST, bpm=120.0):
        bar = _bar44(bpm)
        song = _song([((4, 4), bpm, bar)] * 4)
        tr = Transport(_FakeHandle(song), self._make_audio(), synth=None)
        tr.metro_mode = "off"
        total = song.total_samples()
        tr._track_buffers_1x = [np.full((total, 2), 0.4, dtype=np.float32)]
        tr._track_volumes = [1.0]
        tr._track_muted = [False]
        tr._solo_idx = None
        tr._tracks_ready = True
        tr.set_count_in_settings(bars, mode, loop_mode)
        return tr, bar

    def test_clicks_count_in_does_not_shift_audible_position(self):
        tr, bar = self._make_transport(bars=1)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()

        self.assertTrue(tr.is_playing)
        self.assertEqual(tr.preroll_total_samples, bar, "1 такт отсчёта = длина такта 4/4")
        self.assertTrue(tr.is_in_preroll)
        self.assertEqual(
            tr.audible_sample_pos, bar, "во время отсчёта позиция = точка A (без сдвига)"
        )
        self.assertLess(tr.preroll_beat_offset, 0.0, "курсор плавно подходит к точке A")

        stream = _FakeStream.instances[0]
        for _ in range(bar // BLOCK + 1):
            _tick(stream)
        self.assertFalse(tr.is_in_preroll, "после отсчёта начинается музыка")
        self.assertGreaterEqual(tr.audible_sample_pos, bar)

    def test_preroll_music_buffer_uses_previous_bar(self):
        tr, bar = self._make_transport(bars=1, mode=MODE_PREROLL)
        tr.loop = LoopRegion(2 * bar, 3 * bar, 1.0, 0.05, 0)
        tr.play()

        self.assertEqual(tr.preroll_total_samples, bar)
        self.assertTrue(tr.is_in_preroll)
        stream = _FakeStream.instances[0]
        data = _tick(stream)
        self.assertGreater(
            float(np.abs(data[0]).max()), 0.05, "музыкальный разгон стартует сразу с нот такта A − 1"
        )

    def test_preroll_falls_back_to_clicks_at_song_start(self):
        tr, bar = self._make_transport(bars=1, mode=MODE_PREROLL)
        tr.loop = LoopRegion(0, 4 * bar, 1.0, 0.05, 0)
        tr.play()

        self.assertEqual(tr.preroll_total_samples, bar)
        self.assertEqual(tr._preroll_clicks, 4, "A == 0 → откат на пустые клики")
        stream = _FakeStream.instances[0]
        data = _tick(stream)
        self.assertLess(
            float(np.abs(data[0]).max()), 0.05, "в кликах первый сэмпл тишина (атака палочки)"
        )

    def test_preroll_every_loop_restarts_count_in(self):
        tr, bar = self._make_transport(bars=1, loop_mode=LOOP_EVERY)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()
        stream = _FakeStream.instances[0]

        for _ in range((2 * bar) // BLOCK + 1):  # отсчёт + полный круг петли
            _tick(stream)

        self.assertEqual(tr.audio.loops_completed, 1)
        self.assertTrue(tr.is_in_preroll, "на 2-м круге снова идёт отсчёт")
        self.assertEqual(tr.audible_sample_pos, bar, "позиция снова на точке A")

    def test_preroll_first_loop_plays_once(self):
        tr, bar = self._make_transport(bars=1, loop_mode=LOOP_FIRST)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()
        stream = _FakeStream.instances[0]

        for _ in range((2 * bar) // BLOCK + 1):
            _tick(stream)

        self.assertEqual(tr.audio.loops_completed, 1)
        self.assertFalse(tr.is_in_preroll, "далее бесшовное зацикливание без отсчёта")

    def test_no_count_in_when_bars_zero_or_loop_off(self):
        tr, bar = self._make_transport(bars=0)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()
        self.assertEqual(tr.preroll_total_samples, 0)
        self.assertFalse(tr.is_in_preroll)

        tr2, bar2 = self._make_transport(bars=2, loop_mode=LOOP_OFF)
        tr2.loop = LoopRegion(bar2, 2 * bar2, 1.0, 0.05, 0)
        tr2.play()
        self.assertEqual(tr2.preroll_total_samples, 0, "«Без отсчёта» → старт без разгона")

    def test_stop_during_count_in_is_instant_and_keeps_position(self):
        tr, bar = self._make_transport(bars=1)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()
        stream = _FakeStream.instances[0]
        _tick(stream)
        _tick(stream)

        tr.stop()

        self.assertFalse(tr.is_playing)
        self.assertFalse(stream.active, "стоп во время отсчёта закрывает поток сразу")
        self.assertEqual(tr.audible_sample_pos, bar, "позиция остаётся на точке A")
        tr.play()
        self.assertTrue(tr.is_playing, "перезапуск после отмены отсчёта работает")
        self.assertEqual(tr.preroll_total_samples, bar)

    def test_fast_tempo_exposes_visual_pulse_flag(self):
        tr, bar = self._make_transport(bars=1, bpm=200.0)
        song = tr.song_handle.get_song()
        plan = tr._count_in_plan(song, 0, 1.0)
        self.assertTrue(plan.visual_pulse_only)
        tr.loop = LoopRegion(bar, 2 * bar, 1.0, 0.05, 0)
        tr.play()
        self.assertTrue(tr.count_in_visual_pulse, "> 180 BPM: UI показывает пульс без цифр")
        self.assertEqual(tr.count_in_pulse_beats, 2.0)


class CountInI18nTests(unittest.TestCase):
    """B5.4: все подписи отсчёта есть в ru и en, без raw-ключей."""

    def test_count_in_keys_present_in_both_languages(self):
        from ui.i18n import STRINGS

        ru_keys = sorted(k for k in STRINGS["ru"] if k.startswith("count_in_"))
        en_keys = sorted(k for k in STRINGS["en"] if k.startswith("count_in_"))
        self.assertGreaterEqual(len(ru_keys), 11)
        self.assertEqual(ru_keys, en_keys, "наборы ключей отсчёта в ru и en должны совпадать")
        for key in ru_keys:
            for lang in ("ru", "en"):
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"{key} пуст в {lang}")
                self.assertNotEqual(val, key, f"{key} — raw-ключ в {lang}")

    def test_loop_start_is_not_shifted_by_lead_in_bars(self):
        """B5.4: разгон — отдельный preroll-буфер, петля = ровно [A..B]."""
        import inspect

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from ui.main_window import MainWindow

        self.assertNotIn(
            "self.loop_m_start - self.lead_in_bars",
            inspect.getsource(MainWindow._apply_transport_settings),
        )
        self.assertIn(
            "set_count_in_settings", inspect.getsource(MainWindow._apply_transport_settings)
        )
        self.assertNotIn(
            "self.loop_m_start - self.lead_in_bars",
            inspect.getsource(MainWindow._sync_minimap_loop_visuals),
        )
        self.assertNotIn(
            "self.loop_m_start - self.lead_in_bars",
            inspect.getsource(MainWindow._loop_duration_sec),
        )

