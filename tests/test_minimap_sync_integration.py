"""C2: интеграция редактора точек синхронизации в MinimapWidget и MainWindow.

Проверяется: включение/выключение режима, отключение drag петли A-B в режиме
синхронизации (в обычном режиме drag работает как раньше), реэмит сигнала
sync_map_changed, геометрия overlay при resize, передача длительностей,
приоритет hit-test (полоса секций и тело петли в обычном режиме), а также
проводка в MainWindow и i18n-ключи C2 (ru + en).
"""

import inspect
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel

from core.sync_map import SyncMap, SyncPoint
from ui.i18n import STRINGS
from ui.main_window import MainWindow
from ui.widgets.minimap_widget import MinimapWidget

_app = QApplication.instance() or QApplication([])

WIDTH = 400
HEIGHT = 58  # C3.2: обычный режим — 58 px (в sync-режиме карта раскрывается до 96 px)
TAB_TOTAL = 48000
MP3_TOTAL = 48000


def _segments(n=8):
    return [
        {"pos": [{"string": 1, "fret": i}], "duration": 1.0, "measure_idx": i}
        for i in range(n)
    ]


def _move_event(x, y, buttons=Qt.LeftButton):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(QEvent.MouseMove, pt, pt, Qt.NoButton, buttons, Qt.NoModifier)


def _press_event(x, y, button=Qt.LeftButton):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(
        QEvent.MouseButtonPress, pt, pt, button, button, Qt.NoModifier
    )


def _release_event(x, y):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(
        QEvent.MouseButtonRelease, pt, pt, Qt.LeftButton, Qt.NoButton, Qt.NoModifier
    )


class MinimapSyncBase(unittest.TestCase):
    def setUp(self):
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT)
        self.minimap.set_song_data(
            _segments(),
            sections=[
                {
                    "title": "Intro",
                    "start_ratio": 0.0,
                    "end_ratio": 0.5,
                    "seg_index": 0,
                    "start_measure": 0,
                    "end_measure": 3,
                },
                {
                    "title": "Chorus",
                    "start_ratio": 0.5,
                    "end_ratio": 1.0,
                    "seg_index": 4,
                    "start_measure": 4,
                    "end_measure": 7,
                },
            ],
            lang="ru",
        )
        self.minimap.show()
        self.seek_segments = []
        self.seek_sections = []
        self.loop_ranges = []
        self.sync_maps = []
        self.minimap.seekSegment.connect(self.seek_segments.append)
        self.minimap.seekSection.connect(self.seek_sections.append)
        self.minimap.loopRangeSelected.connect(
            lambda a, b: self.loop_ranges.append((a, b))
        )
        self.minimap.sync_map_changed.connect(self.sync_maps.append)

    def tearDown(self):
        self.minimap.hide()
        self.minimap.deleteLater()

    def _drag_body(self, x0, x1):
        self.minimap.mousePressEvent(_press_event(x0, 30.0))
        self.minimap.mouseMoveEvent(_move_event(x1, 30.0))
        self.minimap.mouseReleaseEvent(_release_event(x1, 30.0))


class SyncEditingModeTests(MinimapSyncBase):
    def test_toggle_sync_editing_mode(self):
        overlay = self.minimap.sync_overlay
        self.assertFalse(self.minimap.is_sync_editing())
        self.assertFalse(overlay.isVisible())
        self.assertTrue(self.minimap._loop_dragging_enabled)

        self.minimap.set_sync_editing_enabled(True)
        self.assertTrue(self.minimap.is_sync_editing())
        self.assertTrue(overlay.isVisible(), "overlay показывается в режиме синхронизации")
        self.assertFalse(self.minimap._loop_dragging_enabled, "drag петли отключён")

        self.minimap.set_sync_editing_enabled(False)
        self.assertFalse(self.minimap.is_sync_editing())
        self.assertFalse(overlay.isVisible())
        self.assertTrue(self.minimap._loop_dragging_enabled)

    def test_overlay_geometry_follows_resize(self):
        self.minimap.set_sync_editing_enabled(True)
        self.assertEqual(self.minimap.sync_overlay.geometry(), self.minimap.rect())
        self.minimap.resize(WIDTH + 120, HEIGHT)
        self.assertEqual(
            self.minimap.sync_overlay.geometry(),
            self.minimap.rect(),
            "overlay растягивается вместе с мини-картой",
        )

    def test_durations_propagate(self):
        self.minimap.set_durations(TAB_TOTAL, MP3_TOTAL)
        self.assertEqual(self.minimap.sync_overlay._tab_total, TAB_TOTAL)
        self.assertEqual(self.minimap.sync_overlay._mp3_total, MP3_TOTAL)

    def test_loop_drag_disabled_in_sync_mode(self):
        self.minimap.set_sync_editing_enabled(True)
        self._drag_body(100, 300)
        self.assertEqual(self.loop_ranges, [], "в режиме синхронизации петля не выделяется")
        self.assertEqual(
            self.seek_segments,
            [],
            "клик по карте в режиме синхронизации не переключает сегмент",
        )

    def test_loop_drag_works_when_not_editing(self):
        self._drag_body(100, 300)
        self.assertEqual(len(self.loop_ranges), 1, "обычный режим: петля A-B выделяется")
        a, b = self.loop_ranges[0]
        self.assertLess(a, b)
        self.assertTrue(self.seek_segments, "клик в теле по-прежнему переключает сегмент")

    def test_section_strip_still_works_when_not_editing(self):
        self.minimap.mousePressEvent(_press_event(300.0, 8.0))
        self.assertEqual(self.seek_sections, [4], "клик по плашке Chorus ведёт в секцию")
        self.assertEqual(self.loop_ranges, [])

    def test_sync_map_changed_signal(self):
        self.minimap.set_sync_editing_enabled(True)
        self.minimap.set_durations(TAB_TOTAL, MP3_TOTAL)
        self.minimap.set_sync_map(SyncMap())
        self.assertEqual(self.sync_maps, [], "программная установка карты молчит")

        overlay = self.minimap.sync_overlay
        # C3.4: якорь Tab лежит в центре дорожки пиков Tab (высота 128 px)
        QTest.mouseClick(overlay, Qt.LeftButton, pos=QPoint(200, overlay._y_tab))
        self.assertEqual(len(self.sync_maps), 1, "мини-карта реэмитит sync_map_changed")
        self.assertIsInstance(self.sync_maps[0], SyncMap)
        self.assertEqual(len(self.sync_maps[0].points), 1)
        self.assertEqual(len(self.minimap.sync_overlay.visuals), 1)

    def test_set_sync_map_copies_points_into_overlay(self):
        smap = SyncMap(points=[SyncPoint(1000, 2000), SyncPoint(24000, 20000)])
        self.minimap.set_sync_editing_enabled(True)
        self.minimap.set_durations(TAB_TOTAL, MP3_TOTAL)
        self.minimap.set_sync_map(smap)
        visuals = self.minimap.sync_overlay.visuals
        self.assertEqual([v.tab_sample for v in visuals], [1000, 24000])
        self.assertEqual([v.mp3_sample for v in visuals], [2000, 20000])


class _FakeTransport:
    """Минимальный двойник Transport для проводки редактора точек."""

    def __init__(self, mp3_available=True, points=None):
        self.mp3_available = bool(mp3_available)
        self.sync_map = SyncMap(points=[SyncPoint(t, m) for (t, m) in (points or [])])
        self.mp3_duration_samples = 48000 if mp3_available else 0
        self.set_calls = []

    def set_sync_map(self, sync_map):
        self.sync_map = SyncMap.from_dict(sync_map.to_dict())
        self.set_calls.append(sync_map)
        return True


class _SyncHost:
    """Носитель методов MainWindow C2 без звука, SF2 и окна."""

    def __init__(self, transport=None, lang="ru"):
        self.lang = lang
        self.sync_edit_mode = False
        self.focus_mode = False
        self.transport = transport
        self.song_handle = None
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT)
        self.minimap.show()  # isVisible() у дочернего overlay требует видимого родителя
        self.warn_lbl = QLabel("")
        self.warn_banner = QFrame()
        self.warn_banner.setVisible(False)
        # C3.1: крупный баннер-подсказка режима синхронизации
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

    _clean_btn_text = staticmethod(MainWindow._clean_btn_text)
    _safe_tr = MainWindow._safe_tr
    _count_in_suffix = MainWindow._count_in_suffix
    _update_mix_summary = MainWindow._update_mix_summary
    _tab_total_samples = MainWindow._tab_total_samples
    _sync_sync_overlay_from_transport = MainWindow._sync_sync_overlay_from_transport
    _on_minimap_sync_map_changed = MainWindow._on_minimap_sync_map_changed
    _on_toggle_sync_edit_mode = MainWindow._on_toggle_sync_edit_mode
    _set_sync_edit_mode = MainWindow._set_sync_edit_mode
    _sync_panel_sync_checkbox = MainWindow._sync_panel_sync_checkbox
    _on_reset_sync_points = MainWindow._on_reset_sync_points
    _sync_sync_banner = MainWindow._sync_sync_banner
    _sync_minimap_zoom_controls = MainWindow._sync_minimap_zoom_controls


class SyncModeWiringTests(unittest.TestCase):
    def test_sync_mode_requires_mp3(self):
        host = _SyncHost(transport=_FakeTransport(mp3_available=False))
        host._set_sync_edit_mode(True)
        self.assertFalse(host.sync_edit_mode, "без MP3 режим не включается")
        self.assertFalse(host.minimap.is_sync_editing())
        self.assertTrue(host.warn_banner.isVisible(), "показана подсказка «привяжите MP3»")
        self.assertIn("MP3", host.warn_lbl.text())

    def test_sync_mode_enables_overlay_and_status_hint(self):
        tr = _FakeTransport(mp3_available=True, points=[(0, 0), (24000, 24000)])
        host = _SyncHost(transport=tr)
        host._set_sync_edit_mode(True)
        self.assertTrue(host.sync_edit_mode)
        self.assertTrue(host.minimap.is_sync_editing())
        self.assertTrue(host.minimap.sync_overlay.isVisible())
        self.assertEqual(len(host.minimap.sync_overlay.visuals), 2)
        text = host.status_info_lbl.text()
        self.assertIn("Точек синхронизации: 2", text, "счётчик точек в статус-баре")
        self.assertNotIn("ЛКМ", text, "C3.1: подсказка больше не дублируется в статус-баре")
        self.assertTrue(host.sync_banner.isVisible(), "C3.1: крупный баннер показан")
        # C3.4: в баннере — пошаговая подсказка sync_steps
        self.assertIn("Авто-подгон", host.sync_banner_lbl.text(), "шаги синхронизации — в баннере")

        host._set_sync_edit_mode(False)
        self.assertFalse(host.sync_edit_mode)
        self.assertFalse(host.minimap.sync_overlay.isVisible())
        self.assertFalse(host.sync_banner.isVisible(), "C3.1: баннер скрыт при выходе из режима")
        self.assertNotIn("Точек синхронизации", host.status_info_lbl.text())

    def test_minimap_change_forwards_to_transport(self):
        tr = _FakeTransport(mp3_available=True)
        host = _SyncHost(transport=tr)
        host._set_sync_edit_mode(True)
        new_map = SyncMap(points=[SyncPoint(1000, 2000), SyncPoint(9000, 9500)])
        host._on_minimap_sync_map_changed(new_map)
        self.assertEqual(len(tr.set_calls), 1, "карта ушла в Transport")
        self.assertEqual(len(tr.sync_map.points), 2)
        self.assertEqual(tr.sync_map.points[1].mp3_sample, 9500)

    def test_reset_clears_map(self):
        tr = _FakeTransport(mp3_available=True, points=[(0, 0), (24000, 24000)])
        host = _SyncHost(transport=tr)
        host._set_sync_edit_mode(True)
        host._on_reset_sync_points()
        self.assertEqual(len(tr.sync_map.points), 0, "Transport получил пустую карту")
        self.assertEqual(len(host.minimap.sync_overlay.sync_map.points), 0)
        self.assertEqual(len(host.minimap.sync_overlay.visuals), 0)

    def test_toggle_slot_forwards_checked_state(self):
        tr = _FakeTransport(mp3_available=True)
        host = _SyncHost(transport=tr)
        host._on_toggle_sync_edit_mode(True)
        self.assertTrue(host.sync_edit_mode)
        host._on_toggle_sync_edit_mode(False)
        self.assertFalse(host.sync_edit_mode)


class SyncI18nTests(unittest.TestCase):
    SYNC_KEYS = (
        "sync_menu_title",
        "sync_menu_toggle",
        "sync_menu_reset",
        "sync_mode_hint",
        "sync_need_mp3",
        "sync_points_count",
    )

    def test_sync_keys_in_ru_and_en(self):
        for key in self.SYNC_KEYS:
            for lang in ("ru", "en"):
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"нет ключа {key} в {lang}")
                self.assertNotEqual(val, key, f"raw-ключ {key} в {lang}")
        self.assertIn("{0}", STRINGS["ru"]["sync_points_count"])
        self.assertIn("{0}", STRINGS["en"]["sync_points_count"])

    def test_menu_uses_safe_tr_keys(self):
        src = inspect.getsource(MainWindow._on_show_audio_menu)
        for token in (
            "sync_menu_toggle",
            "sync_menu_reset",
            "_on_toggle_sync_edit_mode",
            "_on_reset_sync_points",
            "setCheckable(True)",
        ):
            self.assertIn(token, src, f"в меню MP3 нет {token}")

    def test_main_window_wires_sync_overlay(self):
        self.assertIn(
            "sync_map_changed",
            inspect.getsource(MainWindow._build_ui),
            "мини-карта подключена к MainWindow",
        )
        mix_src = inspect.getsource(MainWindow._update_mix_summary)
        # C3.1: подсказка переехала в крупный баннер, в статус-баре — только счётчик
        self.assertIn("sync_points_count", mix_src)
        self.assertNotIn("sync_mode_hint", mix_src)
        # C3.4: в баннере — пошаговая подсказка sync_steps
        self.assertIn("sync_steps", inspect.getsource(MainWindow._sync_sync_banner))
        self.assertIn(
            "set_sync_editing_enabled",
            inspect.getsource(MainWindow._set_sync_edit_mode),
        )
        self.assertIn(
            "set_sync_map",
            inspect.getsource(MainWindow._on_minimap_sync_map_changed),
        )


if __name__ == "__main__":
    unittest.main()


