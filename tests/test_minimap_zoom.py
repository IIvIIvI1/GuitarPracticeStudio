"""C3.1: мини-карта 96 px, зум 1x/2x/4x, прокрутка окна и крупный баннер синхронизации.

Проверяется: высота 96 px и пропорциональный масштаб полосы секций/тела,
переключение зума 1x/2x/4x (MinimapWidget + MinimapZoomBar), возврат в 1x
двойным кликом по панели зума, прокрутка view_start_sample колесом мыши,
hit-test точек SyncPointsOverlay в координатах видимого окна, видимость и
i18n крупного баннера-подсказки над мини-картой (ru + en).
"""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QScrollBar

from core.sync_map import SyncMap, SyncPoint
from ui.i18n import STRINGS
from ui.main_window import MainWindow
from ui.widgets.minimap_widget import (
    PEAK_STRIP_H,
    STRIP_H_MAX,
    STRIP_H_REF,
    WIDGET_HEIGHT,
    WIDGET_HEIGHT_SYNC,
    MinimapWidget,
)
from ui.widgets.minimap_zoom_bar import MinimapZoomBar
from ui.widgets.sync_points_overlay import SyncPointsOverlay

_app = QApplication.instance() or QApplication([])

WIDTH = 400
HEIGHT = WIDGET_HEIGHT_SYNC  # C3.4: 128 px в режиме синхронизации
TAB_TOTAL = 48000
MP3_TOTAL = 48000


def _segments(n=8):
    return [
        {"pos": [{"string": 1, "fret": i}], "duration": 1.0, "measure_idx": i}
        for i in range(n)
    ]


def _dclick_event(x=10, y=10):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(
        QEvent.MouseButtonDblClick, pt, pt, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier
    )


def _wheel_event(delta_y):
    pt = QPointF(200.0, 50.0)
    return QWheelEvent(
        pt, pt, QPoint(0, 0), QPoint(0, int(delta_y)),
        Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False,
    )


class MinimapZoomBase(unittest.TestCase):
    def setUp(self):
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT)
        self.minimap.set_song_data(_segments())
        self.minimap.set_durations(TAB_TOTAL, MP3_TOTAL)
        self.minimap.set_sync_editing_enabled(True)
        self.minimap.show()

    def tearDown(self):
        self.minimap.hide()
        self.minimap.deleteLater()


class MinimapGeometryTests(MinimapZoomBase):
    def test_widget_height_adaptive(self):
        """C3.2/C3.4: 58 px в обычном режиме, 128 px только в режиме синхронизации."""
        self.assertEqual(WIDGET_HEIGHT, 58)
        self.assertEqual(WIDGET_HEIGHT_SYNC, 128)
        m = MinimapWidget()
        self.assertEqual(m.height(), 58, "обычный режим — компактная высота")
        self.assertEqual(m.minimumHeight(), 58)
        self.assertEqual(m.maximumHeight(), 58)

        m.set_sync_editing_enabled(True)
        self.assertEqual(m.height(), 128, "режим синхронизации раскрывает карту")
        self.assertEqual(m.maximumHeight(), 128)

        m.set_sync_editing_enabled(False)
        self.assertEqual(m.height(), 58, "после выхода из режима — снова 58 px")
        self.assertEqual(m.maximumHeight(), 58)
        m.deleteLater()

        # База тестов работает в режиме синхронизации → 128 px
        self.assertEqual(self.minimap.height(), HEIGHT)

    def test_strip_and_body_scale_with_height(self):
        strip_h = min(STRIP_H_MAX, max(12.0, STRIP_H_REF * (HEIGHT / 96.0)))
        self.assertAlmostEqual(self.minimap._strip_bottom, 3.0 + strip_h, places=3)
        self.assertAlmostEqual(self.minimap._body_top, 3.0 + strip_h + 2.0, places=3)
        # C3.3/C3.4: снизу полоса пиков Tab/MP3 (58 px) + 1 px зазор до дорожек
        self.assertAlmostEqual(
            self.minimap._body_bottom, HEIGHT - 6.0 - PEAK_STRIP_H - 1.0, places=3
        )
        self.assertTrue(self.minimap.in_section_strip(QPointF(200.0, 10.0)))
        self.assertFalse(
            self.minimap.in_section_strip(QPointF(200.0, 30.0)),
            "при 128 px тело карты начинается ниже полосы секций",
        )

        # Обычный режим 58 px: полоса секций и тело масштабируются пропорционально
        m = MinimapWidget()
        self.assertEqual(m.height(), WIDGET_HEIGHT)
        strip_h58 = min(STRIP_H_MAX, max(12.0, STRIP_H_REF * (WIDGET_HEIGHT / 96.0)))
        self.assertAlmostEqual(m._strip_bottom, 3.0 + strip_h58, places=3)
        self.assertAlmostEqual(m._body_top, 3.0 + strip_h58 + 2.0, places=3)
        self.assertAlmostEqual(m._body_bottom, WIDGET_HEIGHT - 6.0, places=3)
        self.assertTrue(m.in_section_strip(QPointF(200.0, 10.0)))
        self.assertFalse(m.in_section_strip(QPointF(200.0, 30.0)))
        m.deleteLater()


class MinimapZoomLevelTests(MinimapZoomBase):
    def test_zoom_levels_1_2_4(self):
        m = self.minimap
        self.assertEqual(m.zoom_level(), 1)
        self.assertEqual(m.view_span_samples(), TAB_TOTAL)

        m.set_zoom(2)
        self.assertEqual(m.zoom_level(), 2)
        self.assertEqual(m.view_span_samples(), TAB_TOTAL // 2)
        self.assertEqual(m.sync_overlay._view_span, TAB_TOTAL // 2)

        m.set_zoom(4)
        self.assertEqual(m.zoom_level(), 4)
        self.assertEqual(m.view_span_samples(), TAB_TOTAL // 4)
        self.assertEqual(m.sync_overlay._view_span, TAB_TOTAL // 4)

        m.set_zoom(1)
        self.assertEqual(m.zoom_level(), 1)
        self.assertEqual(m.view_span_samples(), TAB_TOTAL)
        self.assertEqual(m.view_start_sample(), 0)
        self.assertEqual(m.sync_overlay._view_span, 0, "1x = весь диапазон")

    def test_zoom_disabled_outside_sync_mode(self):
        m = MinimapWidget()
        m.resize(WIDTH, HEIGHT)
        m.set_durations(TAB_TOTAL, MP3_TOTAL)
        m.set_zoom(4)
        self.assertEqual(m.zoom_level(), 1, "вне режима синхронизации зум всегда 1x")

        m.set_sync_editing_enabled(True)
        m.set_zoom(4)
        self.assertEqual(m.zoom_level(), 4)
        m.scroll_view(4000)
        self.assertEqual(m.view_start_sample(), 4000)

        m.set_sync_editing_enabled(False)
        self.assertEqual(m.zoom_level(), 1, "выход из режима сбрасывает зум")
        self.assertEqual(m.view_start_sample(), 0)
        m.deleteLater()

    def test_scroll_view_clamps_and_wheel_scrolls(self):
        m = self.minimap
        m.set_zoom(2)
        m.scroll_view(10 ** 7)
        self.assertEqual(m.view_start_sample(), TAB_TOTAL - TAB_TOTAL // 2, "clamp справа")
        m.scroll_view(-10 ** 7)
        self.assertEqual(m.view_start_sample(), 0, "clamp слева")

        m.wheelEvent(_wheel_event(-120))
        step = max(1, int(m.view_span_samples() * 0.1))
        self.assertEqual(m.view_start_sample(), step, "колесо вниз — окно вперёд")
        m.wheelEvent(_wheel_event(120))
        self.assertEqual(m.view_start_sample(), 0, "колесо вверх — окно назад")


class ZoomBarTests(unittest.TestCase):
    def test_zoom_bar_click_emits_and_double_click_resets(self):
        bar = MinimapZoomBar()
        seen = []
        bar.zoom_changed.connect(seen.append)
        self.assertEqual(bar.zoom(), 1)

        bar._buttons[2].click()
        self.assertEqual(seen, [2])
        self.assertEqual(bar.zoom(), 2)
        bar._buttons[4].click()
        self.assertEqual(seen, [2, 4])
        self.assertEqual(bar.zoom(), 4)

        bar.mouseDoubleClickEvent(_dclick_event())
        self.assertEqual(seen, [2, 4, 1], "двойной клик по линейке зума = 1x")
        self.assertEqual(bar.zoom(), 1)
        self.assertTrue(bar._buttons[1].isChecked())

        bar.set_zoom(4)
        self.assertEqual(seen, [2, 4, 1], "set_zoom — программно, без эмита")
        self.assertEqual(bar.zoom(), 4)
        bar.deleteLater()


class OverlayZoomHitTestTests(unittest.TestCase):
    def setUp(self):
        self.overlay = SyncPointsOverlay()
        self.overlay.resize(WIDTH, HEIGHT)
        self.overlay.set_song_duration(TAB_TOTAL, MP3_TOTAL)
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(24000, 24000)]))
        self.overlay.show()

    def tearDown(self):
        self.overlay.hide()
        self.overlay.deleteLater()

    def test_hit_test_respects_zoom(self):
        ov = self.overlay
        y_tab = ov._y_tab
        self.assertEqual(ov._hit_test(QPoint(200, y_tab)), 0, "1x: точка в центре карты")

        # 2x: вторая половина песни — точка на 24000 слева окна
        ov.set_view(24000, 24000)
        v = ov.visuals[0]
        self.assertTrue(v.visible)
        self.assertEqual(ov._hit_test(QPoint(v.x, y_tab)), 0)

        # 2x: первая половина песни — точка вне окна (не рисуется и не хит-тестится)
        ov.set_view(0, 24000)
        v = ov.visuals[0]
        self.assertFalse(v.visible, "точка вне видимого окна скрыта")
        self.assertEqual(ov._hit_test(QPoint(v.x, y_tab)), -1)
        self.assertEqual(ov._hit_test(QPoint(394, y_tab)), -1)

        # Клик по пустому месту в окне создаёт точку в сэмплах окна (0..24000)
        ov._add_point_at(200)
        self.assertEqual(len(ov.sync_map.points), 2)
        self.assertLess(ov.sync_map.points[0].tab_sample, 24000, "точка внутри окна 0..24000")


class _FakeTransport:
    def __init__(self):
        self.mp3_available = True
        self.sync_map = SyncMap()
        self.mp3_duration_samples = MP3_TOTAL

    def set_sync_map(self, sync_map):
        self.sync_map = SyncMap.from_dict(sync_map.to_dict())
        return True


class _ZoomHost:
    """Двойник MainWindow C3.1 без звука, SF2 и окна (баннер + панель зума)."""

    def __init__(self, lang="ru"):
        self.lang = lang
        self.sync_edit_mode = False
        self.focus_mode = False
        self.transport = _FakeTransport()
        self.song_handle = None
        self.minimap = MinimapWidget()
        self.minimap.resize(WIDTH, HEIGHT)
        self.minimap.show()
        self.minimap_zoom = MinimapZoomBar()
        self.minimap_zoom.setVisible(False)
        self.minimap_scroll = QScrollBar(Qt.Horizontal)
        self.minimap_scroll.setVisible(False)
        # Проводка как в MainWindow._build_ui
        self.minimap.zoom_changed.connect(self._on_minimap_zoom_changed)
        self.minimap.view_changed.connect(self._on_minimap_view_changed)
        self.minimap_zoom.zoom_changed.connect(self._on_zoom_bar_changed)
        self.minimap_scroll.valueChanged.connect(self._on_minimap_scrollbar_moved)
        self.sync_banner = QFrame()
        self.sync_banner.setVisible(False)
        self.sync_banner_lbl = QLabel("")
        self.warn_lbl = QLabel("")
        self.warn_banner = QFrame()
        self.warn_banner.setVisible(False)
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
    _sync_sync_overlay_from_transport = MainWindow._sync_sync_overlay_from_transport

    def _tab_total_samples(self) -> int:
        """Двойник: песня уже загружена, длительность табулатуры = TAB_TOTAL."""
        return TAB_TOTAL

    _on_minimap_sync_map_changed = MainWindow._on_minimap_sync_map_changed
    _on_toggle_sync_edit_mode = MainWindow._on_toggle_sync_edit_mode
    _set_sync_edit_mode = MainWindow._set_sync_edit_mode
    _sync_panel_sync_checkbox = MainWindow._sync_panel_sync_checkbox
    _sync_sync_banner = MainWindow._sync_sync_banner
    _sync_minimap_zoom_controls = MainWindow._sync_minimap_zoom_controls
    _on_minimap_zoom_changed = MainWindow._on_minimap_zoom_changed
    _on_zoom_bar_changed = MainWindow._on_zoom_bar_changed
    _on_minimap_view_changed = MainWindow._on_minimap_view_changed
    _on_minimap_scrollbar_moved = MainWindow._on_minimap_scrollbar_moved


class SyncBannerTests(unittest.TestCase):
    def test_banner_visible_only_in_sync_mode(self):
        host = _ZoomHost(lang="ru")
        self.assertFalse(host.sync_banner.isVisible(), "до включения режима баннера нет")
        self.assertFalse(host.minimap_zoom.isVisible())

        host._set_sync_edit_mode(True)
        self.assertTrue(host.sync_banner.isVisible(), "баннер показан в режиме синхронизации")
        self.assertIn("Синхронизация", host.sync_banner_lbl.text())
        # C3.4: пошаговая подсказка из sync_steps (ru)
        self.assertIn("Авто-подгон", host.sync_banner_lbl.text())
        self.assertIn("1.", host.sync_banner_lbl.text())
        self.assertTrue(host.minimap_zoom.isVisible(), "панель зума видна в режиме синхронизации")
        self.assertFalse(host.minimap_scroll.isVisible(), "при 1x скроллбар не нужен")

        # Клик «2x» на панели зума → зум мини-карты и появление скроллбара
        host.minimap_zoom._buttons[2].click()
        self.assertEqual(host.minimap.zoom_level(), 2)
        self.assertTrue(host.minimap_scroll.isVisible(), "при зуме > 1 виден скроллбар")
        self.assertEqual(host.minimap_scroll.maximum(), TAB_TOTAL // 2)

        # Смена языка — баннер обновляется без перезапуска
        host.lang = "en"
        host._update_mix_summary()
        self.assertIn("Sync", host.sync_banner_lbl.text())
        self.assertIn("Auto-fit", host.sync_banner_lbl.text())

        host._set_sync_edit_mode(False)
        self.assertFalse(host.sync_banner.isVisible(), "баннер скрыт при выходе из режима")
        self.assertFalse(host.minimap_zoom.isVisible())
        self.assertFalse(host.minimap_scroll.isVisible())
        self.assertEqual(host.minimap.zoom_level(), 1)
        host.minimap.hide()


class ZoomI18nTests(unittest.TestCase):
    KEYS = ("sync_mode_hint", "sync_zoom_label", "sync_zoom_hint", "sync_banner_prefix")

    def test_i18n_keys_ru_en(self):
        for lang in ("ru", "en"):
            for key in self.KEYS:
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"нет ключа {key} в {lang}")
                self.assertNotEqual(val, key, f"raw-ключ {key} в {lang}")


if __name__ == "__main__":
    unittest.main()
