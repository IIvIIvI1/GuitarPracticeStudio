"""C3.3: тесты полосы пиков Tab/MP3 на мини-карте, авто-сдвига MP3 и i18n.

Проверяется: set_peak_envelopes и видимость только в режиме синхронизации,
пересчёт прямоугольников под зум 1x/2x/4x и прокрутку, влияние mp3_offset_ms
и SyncMap на окно MP3, отсутствие Qt-конструкторов в paintEvent, рендер в
бюджете, интеграция Transport.auto_align_mp3_offset (знак и точность),
предупреждение при слабой корреляции, очистка при detach, ключи ru/en.
"""

import inspect
import os
import statistics
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import soundfile as sf
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from core.models import Measure, Song, Track
from core.peak_envelope import (
    DEFAULT_HOP,
    PeakEnvelope,
    compute_peak_envelope,
    tab_onsets_from_segments,
)
from core.sync_map import SyncMap, SyncPoint
from core.transport import Transport
from ui.i18n import STRINGS
from ui.main_window import MainWindow
from ui.widgets.minimap_widget import WIDGET_HEIGHT_SYNC, MinimapWidget
from ui.widgets.sync_points_overlay import SyncPointsOverlay

_app = QApplication.instance() or QApplication([])

SR = 48000
WIDTH = 400
HEIGHT_SYNC = WIDGET_HEIGHT_SYNC  # C3.4: 128 px (две дорожки пиков по 28 px)
TAB_TOTAL = SR * 4
MP3_TOTAL = SR * 4


def _segments(n=8):
    return [
        {"pos": [{"string": 1, "fret": i}], "duration": 1.0, "measure_idx": i}
        for i in range(n)
    ]


def _tab_env(times_ms, total=TAB_TOTAL):
    peaks = np.array(
        [int(round(float(t) * SR / 1000.0)) for t in times_ms], dtype=np.int32
    )
    return PeakEnvelope(
        peaks=peaks,
        strengths=np.ones(peaks.size, dtype=np.float32),
        hop=DEFAULT_HOP,
        sample_rate=SR,
        duration_samples=int(total),
    )


def _click_audio_env(times_ms, seconds=4.0, amp=0.8):
    n = int(round(seconds * SR))
    buf = np.zeros((n, 2), dtype=np.float32)
    for t in times_ms:
        start = int(round(float(t) * SR / 1000.0))
        if 0 <= start < n:
            burst = np.hanning(120).astype(np.float32) * float(amp)
            end = min(n, start + burst.size)
            buf[start:end, :] += burst[: end - start, None]
    return compute_peak_envelope(buf)


class MinimapPeaksBase(unittest.TestCase):
    def setUp(self):
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT_SYNC)
        self.minimap.set_song_data(_segments())
        self.minimap.set_durations(TAB_TOTAL, MP3_TOTAL)
        self.minimap.show()

    def tearDown(self):
        self.minimap.hide()
        self.minimap.deleteLater()

    def _enable_sync(self):
        self.minimap.set_sync_editing_enabled(True)
        self.assertEqual(self.minimap.height(), HEIGHT_SYNC)


class MinimapPeaksVisibilityTests(MinimapPeaksBase):
    def test_peaks_hidden_outside_sync_mode(self):
        tab = _tab_env([500, 1500, 2500])
        mp3 = _click_audio_env([620, 1620, 2620])
        self.minimap.set_peak_envelopes(tab, mp3, 0)
        self.assertFalse(self.minimap.has_peaks(), "вне режима синхронизации пики не строятся")
        self._enable_sync()
        self.minimap.set_peak_envelopes(tab, mp3, 0)
        self.assertTrue(self.minimap.has_peaks(), "в режиме синхронизации пики видны")
        self.minimap.set_sync_editing_enabled(False)
        self.assertFalse(self.minimap.has_peaks(), "после выхода из режима — снова пусто")

    def test_tab_peak_rects_inside_strip(self):
        self._enable_sync()
        self.minimap.set_peak_envelopes(_tab_env([250, 750, 1250, 1750]), None, 0)
        rects = self.minimap.peak_rects_tab
        self.assertGreater(len(rects), 0)
        self.assertEqual(self.minimap.peak_rects_mp3, [])
        x0 = self.minimap._inner_x
        x1 = x0 + self.minimap._inner_w
        strip_top = self.minimap._peak_strip_top
        strip_bottom = self.minimap._peak_strip_bottom
        for r in rects:
            self.assertGreaterEqual(r.left(), x0 - 0.5)
            self.assertLessEqual(r.right(), x1 + 0.5)
            self.assertGreaterEqual(r.top(), strip_top - 0.5)
            self.assertLessEqual(r.bottom(), strip_bottom + 0.5)
            self.assertGreater(r.height(), 0.0)

    def test_both_rows_built(self):
        self._enable_sync()
        self.minimap.set_peak_envelopes(
            _tab_env([500, 1500]), _click_audio_env([620, 1620]), 0
        )
        self.assertGreater(len(self.minimap.peak_rects_tab), 0)
        self.assertGreater(len(self.minimap.peak_rects_mp3), 0)
        tab_tops = {round(r.top(), 2) for r in self.minimap.peak_rects_tab}
        mp3_tops = {round(r.top(), 2) for r in self.minimap.peak_rects_mp3}
        self.assertLess(min(tab_tops), max(mp3_tops), "полоса Tab рисуется выше полосы MP3")


class MinimapPeaksZoomTests(MinimapPeaksBase):
    def test_zoom_changes_visible_peak_window(self):
        self._enable_sync()
        env = _tab_env([300, 600, 900, 3300, 3600])
        self.minimap.set_peak_envelopes(env, None, 0)
        rects_1x = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_tab
        ]
        self.minimap.set_zoom(4)
        rects_4x = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_tab
        ]
        self.assertNotEqual(rects_1x, rects_4x, "зум 4x пересчитывает видимое окно пиков")
        self.assertTrue(rects_4x)
        self.minimap.scroll_view(int(TAB_TOTAL * 0.6))
        rects_scrolled = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_tab
        ]
        self.assertNotEqual(rects_4x, rects_scrolled, "прокрутка сдвигает окно пиков")
        self.assertTrue(rects_scrolled, "в прокрученном окне видны поздние пики")

    def test_mp3_offset_shifts_mp3_window(self):
        self._enable_sync()
        mp3 = _click_audio_env([400, 1200, 2000], seconds=6.0)
        self.minimap.set_durations(TAB_TOTAL, SR * 6)
        tab = _tab_env([400, 1200, 2000])
        self.minimap.set_peak_envelopes(tab, mp3, 0)
        before = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_mp3
        ]
        self.assertTrue(before)
        self.minimap.set_peak_envelopes(tab, mp3, 500)
        after = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_mp3
        ]
        self.assertNotEqual(before, after, "сдвиг mp3_offset_ms сдвигает окно пиков MP3")

    def test_mp3_peaks_follow_sync_map(self):
        self._enable_sync()
        mp3 = _click_audio_env([620, 1620, 2620])
        self.minimap.set_peak_envelopes(_tab_env([500, 1500, 2500]), mp3, 0)
        identity = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_mp3
        ]
        self.minimap.set_sync_map(
            SyncMap(points=[SyncPoint(0, 0), SyncPoint(TAB_TOTAL, TAB_TOTAL // 2)])
        )
        mapped = [
            (round(r.left(), 1), round(r.height(), 2)) for r in self.minimap.peak_rects_mp3
        ]
        self.assertTrue(mapped)
        self.assertNotEqual(identity, mapped, "SyncMap меняет окно MP3")


class MinimapPeaksPaintTests(MinimapPeaksBase):
    def test_no_qt_constructors_in_paint(self):
        banned = (
            "QPen(",
            "QBrush(",
            "QColor(",
            "QFont(",
            "QRect(",
            "QRectF(",
            "QPoint(",
            "QPolygonF(",
            "QLineF(",
            "QPainterPath(",
            "QFontMetrics(",
        )
        for cls in (MinimapWidget, SyncPointsOverlay):
            src = inspect.getsource(cls.paintEvent)
            for item in banned:
                self.assertNotIn(item, src, f"{cls.__name__}.paintEvent не должен создавать {item}")

    def test_render_with_peaks_under_budget(self):
        self._enable_sync()
        tab = _tab_env([300, 700, 1100, 1500, 1900, 2300, 2700, 3100, 3500])
        mp3 = _click_audio_env([420, 820, 1220, 1620, 2020, 2420, 2820, 3220, 3620])
        self.minimap.set_peak_envelopes(tab, mp3, 120)
        self.assertTrue(self.minimap.has_peaks())
        pix = QPixmap(WIDTH, HEIGHT_SYNC)
        for _ in range(3):
            self.minimap.render(pix)
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            self.minimap.render(pix)
            samples.append((time.perf_counter() - t0) * 1000.0)
        median_ms = statistics.median(samples)
        print(f"\n[C3.3] minimap paint with peaks: {median_ms:.3f} ms")
        self.assertLess(
            median_ms,
            5.0,
            f"медиана кадра мини-карты с пиками {median_ms:.3f} мс (бюджет < 5 мс)",
        )


class MinimapSyncVisualC34Tests(MinimapPeaksBase):
    """C3.4: дорожки пиков 28 px, «шапки», сетка тактов с подписями, бюджет кадра."""

    def _enable_sync_with_grid(self):
        self._enable_sync()
        self.minimap.set_measure_grid(
            [0, SR, SR * 2, SR * 3, SR * 4], [1, 2, 3, 4, 5], sample_rate=SR
        )

    def test_peak_rows_are_28px(self):
        self._enable_sync()
        env = _tab_env([300, 800, 1300, 1800, 2300, 2800, 3300])
        self.minimap.set_peak_envelopes(env, env, 0)
        tab_top = self.minimap._tab_row_top
        mp3_top = self.minimap._mp3_row_top
        self.assertAlmostEqual(tab_top, self.minimap._peak_strip_top, places=3)
        self.assertAlmostEqual(mp3_top - tab_top, 30.0, places=3, msg="28 px дорожка + 2 px зазор")
        self.assertAlmostEqual(
            self.minimap._peak_strip_bottom - self.minimap._peak_strip_top, 58.0, places=3
        )
        rects = self.minimap.peak_rects_tab
        self.assertTrue(rects)
        for r in rects:
            self.assertGreaterEqual(r.top(), tab_top - 0.01)
            self.assertLessEqual(r.bottom(), tab_top + 28.01)
            self.assertGreaterEqual(r.height(), 1.5)
        self.assertTrue(self.minimap.peak_caps_tab, "громкие пики получают яркую «шапку»")
        for r in self.minimap.peak_rects_mp3:
            self.assertGreaterEqual(r.top(), mp3_top - 0.01)
            self.assertLessEqual(r.bottom(), mp3_top + 28.01)

    def test_bar_grid_lines_and_labels(self):
        self._enable_sync_with_grid()
        self.minimap.set_peak_envelopes(_tab_env([300, 800]), None, 0)
        lines = self.minimap.bar_lines
        labels = self.minimap.bar_labels
        self.assertEqual(len(lines), 5, "по риске на каждый такт в видимом окне")
        self.assertEqual([t for _, t in labels], ["Т.1", "Т.2", "Т.3", "Т.4", "Т.5"])
        strip_h = self.minimap._peak_strip_bottom - self.minimap._peak_strip_top
        for r in lines:
            self.assertAlmostEqual(r.top(), self.minimap._peak_strip_top, places=3)
            self.assertAlmostEqual(r.height(), strip_h, places=3)
        # Подписи не налезают друг на друга
        xs = [r.left() for r, _ in labels]
        for a, b in zip(xs, xs[1:]):
            self.assertGreaterEqual(b - a, 20.0)
        # Английский язык -> «B.N»
        self.minimap.set_language("en")
        self.assertEqual([t for _, t in self.minimap.bar_labels][0], "B.1")

    def test_bar_grid_rebuilds_on_zoom_and_scroll(self):
        self._enable_sync_with_grid()
        self.minimap.set_peak_envelopes(_tab_env([300, 800]), None, 0)
        before = [t for _, t in self.minimap.bar_labels]
        self.minimap.set_zoom(4)
        zoomed = [t for _, t in self.minimap.bar_labels]
        self.assertNotEqual(before, zoomed, "зум 4x пересчитывает сетку тактов")
        self.assertIn("Т.1", zoomed)
        self.assertNotIn("Т.4", zoomed, "в окне 4x видны только первые такты")
        self.minimap.scroll_view(SR * 2)
        scrolled = [t for _, t in self.minimap.bar_labels]
        self.assertIn("Т.3", scrolled, "прокрутка показывает подписи своего окна")
        self.assertNotIn("Т.1", scrolled)

    def test_overlay_anchors_on_peak_rows(self):
        self._enable_sync()
        overlay = self.minimap.sync_overlay
        self.assertEqual(overlay._y_tab, int(round(self.minimap._tab_row_top + 14.0)))
        self.assertEqual(overlay._y_mp3, int(round(self.minimap._mp3_row_top + 14.0)))
        self.minimap.set_sync_editing_enabled(False)
        # Вне sync-режима карта снова 58 px: якоря возвращаются к формуле по высоте
        self.assertEqual(overlay._y_tab, max(24, int(round(58 * 0.5))))

    def test_render_with_grid_and_peaks_under_budget(self):
        self._enable_sync_with_grid()
        tab = _tab_env([300, 700, 1100, 1500, 1900, 2300, 2700, 3100, 3500])
        mp3 = _click_audio_env([420, 820, 1220, 1620, 2020, 2420, 2820, 3220, 3620])
        self.minimap.set_peak_envelopes(tab, mp3, 120)
        self.assertTrue(self.minimap.bar_lines)
        self.assertTrue(self.minimap.bar_labels)
        pix = QPixmap(WIDTH, HEIGHT_SYNC)
        for _ in range(3):
            self.minimap.render(pix)
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            self.minimap.render(pix)
            samples.append((time.perf_counter() - t0) * 1000.0)
        median_ms = statistics.median(samples)
        print(f"\n[C3.4] minimap paint with grid+peaks: {median_ms:.3f} ms")
        self.assertLess(
            median_ms,
            5.0,
            f"медиана кадра мини-карты с сеткой и пиками {median_ms:.3f} мс (бюджет < 5 мс)",
        )


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    def __init__(self, sr=SR):
        self.sample_rate = sr
        self.mp3_mixer = None
        self.mp3_state = None
        self.play_state = (False, 0, 0)
        self.is_running = False

    def set_mp3_mixer(self, mixer):
        self.mp3_mixer = mixer

    def set_mp3_state(self, state):
        self.mp3_state = state

    def set_prepared_audio(self, **kwargs):
        pass

    def get_smooth_playback_state(self):
        return self.play_state

    def seek_in_buffer(self, sample):
        pass

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False


def _song(seconds=3):
    total = SR * seconds
    measure = Measure(
        index=0, time_sig=(4, 4), start_sample=0, duration_sample=total, tempo_bpm=120.0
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


def _write_clicks_wav(path, times_ms, seconds=3.2, amp=0.8):
    n = int(round(seconds * SR))
    buf = np.zeros((n, 2), dtype=np.float32)
    for t in times_ms:
        start = int(round(float(t) * SR / 1000.0))
        if 0 <= start < n:
            burst = np.hanning(240).astype(np.float32) * float(amp)
            end = min(n, start + burst.size)
            buf[start:end, :] += burst[: end - start, None]
    sf.write(str(path), buf, SR, subtype="FLOAT")
    return path


def _wait_for(predicate, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class TransportAutoAlignTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.song = _song()
        self._transports = []
        self.segments = [{"pos": [(1, 0)]} for _ in range(4)]
        self.starts = [int(SR * t / 1000.0) for t in (500, 1000, 1500, 2000)]

    def tearDown(self):
        for tr in self._transports:
            try:
                tr.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    def _make_transport(self):
        tr = Transport(
            _FakeHandle(self.song),
            _FakeAudio(),
            synth=None,
            song_ref="peaks.gp5",
            storage_dir=self.tmp,
            source_sha256="sha-c33",
        )
        self._transports.append(tr)
        return tr

    def _attach_and_wait_peaks(self, tr, path):
        self.assertTrue(tr.attach_mp3(path, 0))
        self.assertTrue(_wait_for(lambda: tr.mp3_available), "MP3 не загрузился")
        self.assertTrue(
            _wait_for(lambda: tr.mp3_peak_envelope is not None),
            "огибающая пиков MP3 не посчиталась за 10 сек",
        )

    def _tab_env(self):
        return tab_onsets_from_segments(
            self.segments, self.starts, total_samples=SR * 3, hop=DEFAULT_HOP
        )

    def test_auto_align_applies_positive_shift(self):
        wav = _write_clicks_wav(
            os.path.join(self.tmp, "shifted.wav"), [620, 1120, 1620, 2120]
        )
        tr = self._make_transport()
        self._attach_and_wait_peaks(tr, wav)
        tr.set_tab_peak_envelope(self._tab_env())
        offset = tr.auto_align_mp3_offset()
        self.assertIsNotNone(offset)
        self.assertAlmostEqual(
            offset, 120, delta=25.0, msg="положительный сдвиг = пропустить начало MP3"
        )
        self.assertEqual(tr.mp3_offset_ms, offset, "сдвиг применён через set_mp3_offset")
        self.assertGreater(tr.last_auto_offset_score, 0.30)

    def test_auto_align_low_correlation_warns(self):
        # частый «чужой» ритм: много пиков, с атаками табулатуры не совпадает
        dense = [100 + i * 61 for i in range(48)]
        wav = _write_clicks_wav(os.path.join(self.tmp, "unrelated.wav"), dense)
        tr = self._make_transport()
        self._attach_and_wait_peaks(tr, wav)
        tr.set_tab_peak_envelope(self._tab_env())
        offset = tr.auto_align_mp3_offset()
        self.assertIsNotNone(offset)
        self.assertLess(
            tr.last_auto_offset_score,
            0.30,
            "при чужом ритме совпадение пиков должно быть ниже порога предупреждения",
        )

    def test_auto_align_none_without_envelopes(self):
        tr = self._make_transport()
        self.assertIsNone(tr.auto_align_mp3_offset())

    def test_detach_clears_mp3_envelope(self):
        wav = _write_clicks_wav(os.path.join(self.tmp, "clear.wav"), [620, 1120])
        tr = self._make_transport()
        self._attach_and_wait_peaks(tr, wav)
        self.assertIsNotNone(tr.mp3_peak_envelope)
        tr.detach_mp3()
        self.assertIsNone(tr.mp3_peak_envelope)


class _PeaksFakeTransport:
    def __init__(self):
        self.tab_env = None
        self.tab_peak_envelope = None
        self.mp3_peak_envelope = None
        self.mp3_offset_ms = 0

    def set_tab_peak_envelope(self, env):
        self.tab_env = env
        self.tab_peak_envelope = env


class _PeaksHost:
    _sync_peaks_to_minimap = MainWindow._sync_peaks_to_minimap
    _update_tab_peak_envelope = MainWindow._update_tab_peak_envelope

    def __init__(self, minimap, transport):
        self.minimap = minimap
        self.transport = transport
        self.mp3_offset_ms = 0
        self.segments = [{"pos": [(1, 0)]} for _ in range(3)]
        self.sample_starts = [0, 24000, 48000]

    def _tab_total_samples(self):
        return 96000


class MainWindowPeaksWiringTests(unittest.TestCase):
    def test_tab_envelope_built_and_forwarded(self):
        minimap = MinimapWidget()
        minimap.resize(WIDTH, HEIGHT_SYNC)
        minimap.set_song_data(_segments())
        minimap.set_durations(96000, 0)
        minimap.set_sync_editing_enabled(True)
        fake = _PeaksFakeTransport()
        host = _PeaksHost(minimap, fake)
        try:
            host._update_tab_peak_envelope()
            self.assertIsNotNone(fake.tab_env)
            self.assertEqual(list(fake.tab_env.peaks), [0, 24000, 48000])
            self.assertTrue(minimap.has_peaks(), "огибающая табов попала в мини-карту")
        finally:
            minimap.hide()
            minimap.deleteLater()


class PeaksI18nTests(unittest.TestCase):
    KEYS = (
        "sync_auto_offset",
        "sync_auto_offset_hint",
        "sync_auto_offset_result",
        "sync_auto_offset_low",
        "sync_auto_offset_pending",
    )

    def test_i18n_keys_ru_en(self):
        for key in self.KEYS:
            for lang in ("ru", "en"):
                value = STRINGS.get(lang, {}).get(key, "")
                self.assertTrue(value, f"ключ {key} должен быть в {lang}")

    def test_main_window_uses_safe_tr_keys(self):
        with open(os.path.join(ROOT, "ui", "main_window.py"), "r", encoding="utf-8") as f:
            source = f.read()
        for key in self.KEYS:
            self.assertIn(f'"{key}"', source, f"ключ {key} не используется в main_window.py")
        self.assertIn("_on_auto_align_mp3", source)
        self.assertIn("set_peak_envelopes", source)
        self.assertIn("auto_align_mp3_offset", source)


if __name__ == "__main__":
    unittest.main()


