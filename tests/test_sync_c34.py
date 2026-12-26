"""C3.4: тесты наглядной синхронизации MP3.

Проверяется: format_mmss_d / measure_number_at / point_tooltip (ru+en),
tooltip при наведении и перетаскивании, сигнал point_released, якоря
set_anchor_ys; кнопки Mp3ControlsWidget (сигналы, set_sync_checked,
set_sync_available, язык); проводка MainWindow (_on_sync_toggle_ui,
_on_sync_point_released, _on_check_sync_junction, sync_steps); широкий
авто-подгон Transport.auto_align_mp3_offset (±3500 / −4200 мс), аффинный
снимок при отрицательном offset, тишина в AudioOut при mp3_pos < 0;
i18n-ключи ru/en.
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import soundfile as sf
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel

from core import audio_out as ao
from core.models import Measure, Song, Track
from core.mp3_mixer import Mp3Mixer
from core.peak_envelope import DEFAULT_HOP, tab_onsets_from_segments
from core.sync_map import SyncMap, SyncPoint
from core.transport import Transport
from ui.i18n import STRINGS
from ui.main_window import STUDIO_QSS, MainWindow
from ui.widgets.minimap_widget import WIDGET_HEIGHT_SYNC, MinimapWidget
from ui.widgets.mixer_widget import MixerWidget
from ui.widgets.mp3_controls_widget import Mp3ControlsWidget
from ui.widgets.sync_points_overlay import (
    SyncPointsOverlay,
    format_mmss_d,
    measure_number_at,
)

_app = QApplication.instance() or QApplication([])

SR = 48000
BLOCK = 1024
WIDTH = 400
HEIGHT = WIDGET_HEIGHT_SYNC


def _move_event(x, y, buttons=Qt.LeftButton):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(QEvent.MouseMove, pt, pt, Qt.NoButton, buttons, Qt.NoModifier)


class OverlayC34Tests(unittest.TestCase):
    def setUp(self):
        self.overlay = SyncPointsOverlay()
        self.overlay.resize(WIDTH, HEIGHT)
        self.overlay.set_song_duration(SR * 8, SR * 8)
        self.overlay.show()

    def tearDown(self):
        self.overlay.hide()
        self.overlay.deleteLater()

    def _grid(self):
        self.overlay.set_measure_grid(
            [0, SR, SR * 2, SR * 3], [1, 2, 3, 4], sample_rate=SR
        )

    def test_format_mmss_d(self):
        self.assertEqual(format_mmss_d(0, SR), "00:00.0")
        self.assertEqual(format_mmss_d(int(round(83.4 * SR)), SR), "01:23.4")
        self.assertEqual(format_mmss_d(-100, SR), "00:00.0")
        self.assertEqual(format_mmss_d(None, SR), "00:00.0")

    def test_measure_number_at(self):
        starts = [0, SR, SR * 2]
        numbers = [1, 2, 3]
        self.assertEqual(measure_number_at(starts, numbers, 0), 1)
        self.assertEqual(measure_number_at(starts, numbers, SR - 1), 1)
        self.assertEqual(measure_number_at(starts, numbers, SR), 2)
        self.assertEqual(measure_number_at(starts, numbers, SR * 5), 3)
        self.assertIsNone(measure_number_at(starts, numbers, -1))
        self.assertIsNone(measure_number_at([], [], 10))
        self.assertEqual(measure_number_at(starts, [], SR), 2, "номера по умолчанию 1..N")

    def test_point_tooltip_ru_en(self):
        self._grid()
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(SR, int(round(1.5 * SR)))]))
        self.assertEqual(self.overlay.point_tooltip(0), "Такт 2 (00:01.0) ↔ MP3 00:01.5")
        self.overlay.set_language("en")
        self.assertEqual(self.overlay.point_tooltip(0), "Bar 2 (00:01.0) ↔ MP3 00:01.5")
        self.assertEqual(self.overlay.point_tooltip(5), "", "индекс вне диапазона -> пусто")

    def test_point_tooltip_without_grid(self):
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(SR, SR)]))
        text = self.overlay.point_tooltip(0)
        self.assertIn("—", text)
        self.assertIn("MP3", text)

    def test_tooltip_on_hover_and_drag(self):
        self._grid()
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(SR * 2, SR * 2)]))
        visual = self.overlay.visuals[0]
        self.overlay.mouseMoveEvent(_move_event(visual.x, visual.y_tab, buttons=Qt.NoButton))
        self.assertIn("Такт 3", self.overlay.toolTip(), "tooltip появляется при наведении")
        # Перетаскивание: подпись обновляется на каждом движении
        press = QMouseEvent(
            QEvent.MouseButtonPress,
            QPointF(float(visual.x), float(visual.y_tab)),
            QPointF(float(visual.x), float(visual.y_tab)),
            Qt.LeftButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        self.overlay.mousePressEvent(press)
        self.overlay.mouseMoveEvent(_move_event(visual.x + 60, visual.y_tab))
        self.assertIn("MP3", self.overlay.toolTip())
        self.assertNotEqual(self.overlay.toolTip(), "", "tooltip живой во время drag")
        release = QMouseEvent(
            QEvent.MouseButtonRelease,
            QPointF(float(visual.x + 60), float(visual.y_tab)),
            QPointF(float(visual.x + 60), float(visual.y_tab)),
            Qt.LeftButton,
            Qt.NoButton,
            Qt.NoModifier,
        )
        self.overlay.mouseReleaseEvent(release)

    def test_point_released_signal(self):
        released = []
        self.overlay.point_released.connect(lambda idx: released.append(int(idx)))
        QTest.mouseClick(self.overlay, Qt.LeftButton, pos=QPoint(200, self.overlay._y_tab))
        self.assertEqual(released, [0], "отпускание точки эмитит point_released(0)")

    def test_set_anchor_ys(self):
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(SR, SR)]))
        self.overlay.set_anchor_ys(78, 108)
        visual = self.overlay.visuals[0]
        self.assertEqual((visual.y_tab, visual.y_mp3), (78, 108))
        self.overlay.set_anchor_ys(0, 0)
        visual = self.overlay.visuals[0]
        self.assertEqual(visual.y_tab, HEIGHT // 2, "без якорей — прежняя формула по высоте")
        self.assertEqual(visual.y_mp3, int(round(HEIGHT * 0.75)))


class Mp3ControlsC34Tests(unittest.TestCase):
    def setUp(self):
        self.widget = Mp3ControlsWidget()
        self.events = []
        self.widget.sync_toggle_requested.connect(lambda v: self.events.append(("toggle", bool(v))))
        self.widget.sync_auto_align_requested.connect(lambda: self.events.append(("auto",)))
        self.widget.sync_reset_requested.connect(lambda: self.events.append(("reset",)))
        self.widget.sync_check_requested.connect(lambda: self.events.append(("check",)))

    def tearDown(self):
        self.widget.deleteLater()

    def test_buttons_emit_signals(self):
        self.widget.set_sync_available(True)
        self.widget.chk_sync.click()
        self.widget.btn_auto_align.click()
        self.widget.btn_reset_sync.click()
        self.widget.btn_check_junction.click()
        self.assertEqual(
            self.events, [("toggle", True), ("auto",), ("reset",), ("check",)]
        )

    def test_set_sync_checked_without_signal(self):
        self.widget.set_sync_checked(True)
        self.assertTrue(self.widget.is_sync_checked())
        self.widget.set_sync_checked(False)
        self.assertFalse(self.widget.is_sync_checked())
        self.assertEqual(self.events, [], "программная установка не эмитит сигнал")

    def test_set_sync_available_toggles_buttons(self):
        self.widget.set_sync_available(False)
        self.assertFalse(self.widget.btn_auto_align.isEnabled())
        self.assertFalse(self.widget.btn_reset_sync.isEnabled())
        self.assertFalse(self.widget.btn_check_junction.isEnabled())
        self.widget.set_sync_available(True)
        self.assertTrue(self.widget.btn_auto_align.isEnabled())
        self.assertTrue(self.widget.btn_reset_sync.isEnabled())
        self.assertTrue(self.widget.btn_check_junction.isEnabled())

    def test_language_ru_en(self):
        # C3.4.1: компактная карточка — короткие подписи, полные названия в tooltip
        self.widget.set_language("ru")
        self.assertEqual(self.widget.lbl_synth.text(), "Синт")
        self.assertEqual(self.widget.lbl_mp3.text(), "Ориг")
        self.assertEqual(self.widget.chk_sync.text(), "Синхр.")
        self.assertEqual(self.widget.btn_auto_align.text(), "")
        self.assertEqual(self.widget.btn_reset_sync.text(), "")
        self.assertEqual(self.widget.btn_check_junction.text(), "")
        self.assertIn("Авто-подгон", self.widget.btn_auto_align.toolTip())
        self.assertIn("±15 с", self.widget.btn_auto_align.toolTip())
        self.assertIn("Сброс точек", self.widget.btn_reset_sync.toolTip())
        self.assertIn("Проверить стык", self.widget.btn_check_junction.toolTip())
        self.widget.set_language("en")
        self.assertEqual(self.widget.lbl_synth.text(), "Synth")
        self.assertEqual(self.widget.lbl_mp3.text(), "Orig")
        self.assertEqual(self.widget.chk_sync.text(), "Sync")
        self.assertEqual(self.widget.btn_auto_align.text(), "")
        self.assertIn("Auto-fit", self.widget.btn_auto_align.toolTip())
        self.assertIn("Reset points", self.widget.btn_reset_sync.toolTip())
        self.assertIn("Check junction", self.widget.btn_check_junction.toolTip())

    def test_compact_height_and_layout(self):
        """C3.4.1: карточка MP3 строго в 2 строки — высота ≤ 72 px."""
        self.widget.set_language("ru")
        self.assertLessEqual(
            self.widget.sizeHint().height(),
            72,
            "sizeHint().height() карточки MP3 должен быть ≤ 72 px",
        )
        self.widget.set_loading(0.5)
        self.assertLessEqual(
            self.widget.sizeHint().height(),
            72,
            "с видимым прогрессом высота тоже ≤ 72 px",
        )
        self.assertLessEqual(self.widget.progress.height(), 4)
        self.assertGreaterEqual(self.widget.balance_slider.width(), 80)
        self.assertLessEqual(self.widget.balance_slider.width(), 90)
        for btn in (
            self.widget.btn_auto_align,
            self.widget.btn_reset_sync,
            self.widget.btn_check_junction,
        ):
            self.assertEqual(btn.text(), "", "иконные кнопки синхронизации без текста")
            self.assertTrue(btn.toolTip(), "у иконной кнопки есть подробный tooltip")
            self.assertFalse(btn.icon().isNull(), "у иконной кнопки есть иконка")


class MixerCardLayoutC34Tests(unittest.TestCase):
    """C3.4.1: карточка MP3 не обрезается и не перекрывается скроллбаром микшера."""

    def setUp(self):
        self.mixer = MixerWidget()
        self.mixer.setStyleSheet(
            STUDIO_QSS + "\nQScrollArea { background: transparent; border: none; }"
        )
        # Узкое окно -> гарантированно появляется горизонтальный скроллбар
        self.mixer.resize(420, 84)
        self.mixer.show()
        _app.processEvents()

    def tearDown(self):
        self.mixer.hide()
        self.mixer.deleteLater()

    def test_mp3_card_width_in_range(self):
        self.assertGreaterEqual(self.mixer._mp3_card.width(), 380)
        self.assertLessEqual(self.mixer._mp3_card.width(), 410)

    def test_card_fits_above_horizontal_scrollbar(self):
        bar = self.mixer.horizontalScrollBar()
        self.assertTrue(bar.isVisible(), "при узком окне горизонтальный скроллбар виден")
        viewport_h = self.mixer.viewport().height()
        self.assertLessEqual(
            self.mixer._mp3_card.geometry().bottom(),
            viewport_h,
            "карточка MP3 не заходит на горизонтальный скроллбар",
        )
        panel = self.mixer.mp3_panel
        panel.set_loading(0.5)
        _app.processEvents()
        self.assertGreaterEqual(
            panel.height(),
            panel.sizeHint().height(),
            "панель MP3 целиком помещается в карточку (с прогрессом)",
        )
        self.assertGreaterEqual(
            self.mixer._mp3_card.height(),
            panel.sizeHint().height() + 10,
            "в карточке хватает места с учётом полей",
        )

    def test_mixer_height_has_headroom(self):
        # 84 px: даже без QSS-скроллбара (15 px системного) хватает на 2 строки
        self.assertGreaterEqual(self.mixer.height(), 84)
        panel = self.mixer.mp3_panel
        self.assertLessEqual(panel.sizeHint().height(), self.mixer.height() - 15 - 12)


class _FakeTransportC34:
    """Двойник Transport для проверки стыка."""

    def __init__(self, mp3_available=True, playing=False):
        self.mp3_available = bool(mp3_available)
        self.is_playing = bool(playing)
        self.seeks = []
        self.plays = 0

    def seek_to_sample(self, sample):
        self.seeks.append(int(sample))

    def play(self):
        self.plays += 1
        self.is_playing = True


class _HostC34:
    """Носитель методов MainWindow C3.4 без звука, SF2 и окна."""

    def __init__(self, transport, points=None, lang="ru"):
        self.lang = lang
        self.sync_edit_mode = False
        self.focus_mode = False
        self.transport = transport
        self.song_handle = None
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT)
        self.minimap.show()
        self.minimap.set_song_data(
            [{"pos": [(1, 0)], "measure_idx": i} for i in range(8)]
        )
        self.minimap.set_durations(SR * 4, SR * 4)
        self.minimap.set_measure_grid([0, SR, SR * 2, SR * 3, SR * 4], [1, 2, 3, 4, 5], SR)
        self.minimap.set_sync_editing_enabled(True)
        if points:
            self.minimap.set_sync_map(
                SyncMap(points=[SyncPoint(t, m) for (t, m) in points])
            )
        self.pos_lbl = QLabel("")
        self.warn_lbl = QLabel("")
        self.warn_banner = QFrame()
        self.warn_banner.setVisible(False)
        self.sync_banner = QFrame()
        self.sync_banner.setVisible(False)
        self.sync_banner_lbl = QLabel("")
        self.status_info_lbl = QLabel("")
        self.track_mix_mode = 0
        self.metro_mode_idx = 0
        self.count_in_bars = 1
        self.count_in_loop_mode = "first"
        self.listen_play_mode = False
        self.sync_offset_ms = 0
        self.mp3_offset_ms = 0
        self.pitch_semitones = 0
        self._last_sync_point_index = -1

    _clean_btn_text = staticmethod(MainWindow._clean_btn_text)
    _safe_tr = MainWindow._safe_tr
    _count_in_suffix = MainWindow._count_in_suffix
    _update_mix_summary = MainWindow._update_mix_summary
    _sync_sync_banner = MainWindow._sync_sync_banner
    _sync_panel_sync_checkbox = MainWindow._sync_panel_sync_checkbox
    _sync_point_tooltip_text = MainWindow._sync_point_tooltip_text
    _on_sync_toggle_ui = MainWindow._on_sync_toggle_ui
    _on_sync_point_released = MainWindow._on_sync_point_released
    _on_check_sync_junction = MainWindow._on_check_sync_junction


class MainWindowSyncC34Tests(unittest.TestCase):
    def _host(self, playing=False, points=((SR, SR),), mp3_available=True):
        tr = _FakeTransportC34(mp3_available=mp3_available, playing=playing)
        host = _HostC34(tr, points=points)
        self.addCleanup(lambda: (host.minimap.hide(), host.minimap.deleteLater()))
        return host, tr

    def test_point_released_while_playing_seeks(self):
        host, tr = self._host(playing=True)
        host._on_sync_point_released(0)
        self.assertEqual(tr.seeks, [SR], "при игре отпускание точки перескакивает на такт")
        self.assertIn("Такт 2", host.pos_lbl.text())
        self.assertIn("MP3", host.pos_lbl.text())
        self.assertEqual(host._last_sync_point_index, 0)

    def test_point_released_while_paused_only_updates_label(self):
        host, tr = self._host(playing=False)
        host._on_sync_point_released(0)
        self.assertEqual(tr.seeks, [])
        self.assertIn("Такт 2", host.pos_lbl.text())

    def test_check_junction_starts_playback(self):
        host, tr = self._host(playing=False)
        host._on_check_sync_junction()
        self.assertEqual(tr.seeks, [SR])
        self.assertEqual(tr.plays, 1)
        self.assertIn("Такт 2", host.pos_lbl.text())

    def test_check_junction_without_mp3_warns(self):
        host, tr = self._host(playing=False, mp3_available=False)
        host._on_check_sync_junction()
        self.assertTrue(host.warn_banner.isVisible())
        self.assertIn("MP3", host.warn_lbl.text())
        self.assertEqual(tr.plays, 0)

    def test_toggle_ui_forwards_to_set_sync_edit_mode(self):
        host, _tr = self._host()
        calls = []
        host._set_sync_edit_mode = lambda enabled: calls.append(bool(enabled))
        host._on_sync_toggle_ui(True)
        host._on_sync_toggle_ui(False)
        self.assertEqual(calls, [True, False])

    def test_banner_uses_steps_ru_en(self):
        host, _tr = self._host()
        host.sync_edit_mode = True
        host._sync_sync_banner()
        self.assertTrue(host.sync_banner.isVisible())
        self.assertIn("Авто-подгон", host.sync_banner_lbl.text())
        self.assertIn("1.", host.sync_banner_lbl.text())
        host.lang = "en"
        host._sync_sync_banner()
        self.assertIn("Auto-fit", host.sync_banner_lbl.text())
        self.assertIn("Sync", host.sync_banner_lbl.text())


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


def _song(seconds=8):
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


def _write_clicks_wav(path, times_ms, seconds, amp=0.8):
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


class TransportWideAutoAlignTests(unittest.TestCase):
    """C3.4: авто-подгон ±15 с и корректный знак отрицательного сдвига."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.song = _song(8)
        self.transports = []
        self.audios = []

    def tearDown(self):
        for tr in self.transports:
            try:
                tr.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    def _make_transport(self):
        audio = _FakeAudio()
        tr = Transport(
            _FakeHandle(self.song),
            audio,
            synth=None,
            song_ref="c34.gp5",
            storage_dir=self.tmp,
            source_sha256="sha-c34",
        )
        self.transports.append(tr)
        self.audios.append(audio)
        return tr

    def _attach_and_wait_peaks(self, tr, path):
        self.assertTrue(tr.attach_mp3(path, 0))
        self.assertTrue(_wait_for(lambda: tr.mp3_available), "MP3 не загрузился")
        self.assertTrue(
            _wait_for(lambda: tr.mp3_peak_envelope is not None),
            "огибающая пиков MP3 не посчиталась за 10 сек",
        )

    def _tab_env(self, times_ms, total_seconds):
        segs = [{"pos": [(1, 0)]} for _ in times_ms]
        starts = [int(SR * t / 1000.0) for t in times_ms]
        return tab_onsets_from_segments(
            segs, starts, total_samples=SR * total_seconds, hop=DEFAULT_HOP
        )

    def test_auto_align_positive_3500ms(self):
        wav = _write_clicks_wav(
            os.path.join(self.tmp, "p3500.wav"), [4000, 4500, 5000, 5500], 6.2
        )
        tr = self._make_transport()
        self._attach_and_wait_peaks(tr, wav)
        tr.set_tab_peak_envelope(self._tab_env([500, 1000, 1500, 2000], 3.0))
        offset = tr.auto_align_mp3_offset()
        self.assertIsNotNone(offset)
        self.assertAlmostEqual(offset, 3500, delta=25.0)
        self.assertEqual(tr.mp3_offset_ms, offset, "сдвиг применён через set_mp3_offset")

    def test_auto_align_negative_4200ms_and_affine(self):
        wav = _write_clicks_wav(
            os.path.join(self.tmp, "m4200.wav"), [800, 1300, 1800, 2300], 7.0
        )
        tr = self._make_transport()
        self._attach_and_wait_peaks(tr, wav)
        tr.set_tab_peak_envelope(self._tab_env([5000, 5500, 6000, 6500], 7.0))
        offset = tr.auto_align_mp3_offset()
        self.assertIsNotNone(offset)
        self.assertAlmostEqual(offset, -4200, delta=25.0)
        self.assertEqual(tr.mp3_offset_ms, offset)
        audio = self.audios[-1]
        state = audio.mp3_state
        self.assertIsNotNone(state)
        _buf, slope, intercept = state
        self.assertEqual(slope, 1.0, "без SyncMap сдвиг — чистый intercept")
        self.assertEqual(intercept, int(round(offset * SR / 1000.0)))

    def test_affine_negative_offset_keeps_sign(self):
        tr = self._make_transport()
        tr.set_mp3_offset(-1500)
        self.assertEqual(tr._mp3_affine(SR), (1.0, -1500 * 48))
        tr.set_sync_map(SyncMap(points=[SyncPoint(SR, SR // 2)]))
        self.assertEqual(tr._mp3_affine(SR), (1.0, SR // 2 - SR - 1500 * 48))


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


class AudioOutNegativeOffsetTests(unittest.TestCase):
    """C3.4: mp3_pos < 0 -> тишина до начала MP3 (без «стуттера»)."""

    def setUp(self):
        _FakeStream.instances = []
        p_stream = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p_dev = mock.patch.object(ao, "resolve_output_device", return_value=(0, SR))
        p_stream.start()
        p_dev.start()
        self.addCleanup(p_stream.stop)
        self.addCleanup(p_dev.stop)

    def _make_out(self, intercept):
        out = ao.AudioOut("fake-device", blocksize=BLOCK)
        out.set_mp3_mixer(Mp3Mixer())
        mp3_buf = np.full((8 * BLOCK, 2), 0.40, dtype=np.float32)
        out.set_mp3_state((mp3_buf, 1.0, int(intercept)))
        body = np.zeros((8 * BLOCK, 2), dtype=np.float32)
        out.set_prepared_audio(
            np.zeros((0, 2), dtype=np.float32), [body], [1.0], False, 0, 8 * BLOCK, 1.0
        )
        out.start()
        return out, _FakeStream.instances[-1]

    def test_negative_mp3_position_is_silence_then_mp3(self):
        out, stream = self._make_out(-2 * BLOCK)
        b1 = _tick(stream)
        b2 = _tick(stream)
        b3 = _tick(stream)
        self.assertLess(float(np.abs(b1).max()), 1e-6, "до начала MP3 — тишина (блок 1)")
        self.assertLess(float(np.abs(b2).max()), 1e-6, "до начала MP3 — тишина (блок 2)")
        self.assertGreater(float(np.abs(b3).max()), 0.05, "с 3-го блока звучит MP3 с начала")
        out.stop()

    def test_partial_block_skip(self):
        out, stream = self._make_out(-(BLOCK // 2))
        b1 = _tick(stream)
        half = BLOCK // 2
        self.assertLess(
            float(np.abs(b1[:half]).max()), 1e-6, "первая половина блока — до начала MP3"
        )
        self.assertGreater(
            float(np.abs(b1[half:]).max()), 0.05, "вторая половина блока — MP3 с нуля"
        )
        out.stop()


class SyncC34I18nTests(unittest.TestCase):
    KEYS = (
        "mp3_sync_btn",
        "mp3_auto_fit_btn",
        "mp3_sync_reset_btn",
        "mp3_check_junction_btn",
        "sync_steps",
        "sync_point_tooltip",
        "sync_bar_short",
        "sync_auto_offset_hint",
        "mp3_synth_short",
        "mp3_orig_short",
        "mp3_sync_short",
        "mp3_check_junction_hint",
    )

    def test_i18n_keys_ru_en(self):
        for key in self.KEYS:
            for lang in ("ru", "en"):
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"ключ {key} должен быть в {lang}")
                self.assertNotEqual(val, key, f"raw-ключ {key} в {lang}")
        self.assertIn("±15", STRINGS["ru"]["sync_auto_offset_hint"])
        self.assertIn("±15", STRINGS["en"]["sync_auto_offset_hint"])
        self.assertIn("{0}", STRINGS["ru"]["sync_point_tooltip"])
        self.assertIn("↔", STRINGS["ru"]["sync_point_tooltip"])

    def test_minimap_uses_sync_bar_short(self):
        import inspect

        src = inspect.getsource(MinimapWidget._rebuild_bar_grid)
        self.assertIn("sync_bar_short", src)


if __name__ == "__main__":
    unittest.main()
