"""C2: тесты ui/widgets/sync_points_overlay.py (визуальный редактор точек).

Проверяется: добавление точки кликом, hit-test с допуском, clamp монотонности
при перетаскивании верхнего (Tab) и нижнего (MP3) якорей, удаление ПКМ, сброс
двойным кликом, эмит sync_map_changed один раз на mouseRelease, отсутствие
аллокаций Qt-объектов в paintEvent и бюджет отрисовки < 2 мс на 10 точках.
"""

import inspect
import os
import statistics
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from core.sync_map import SyncMap, SyncPoint
from ui.widgets.sync_points_overlay import (
    HIT_TOLERANCE,
    LINE_MP3_Y,
    LINE_TAB_Y,
    PAD_X,
    POINT_RADIUS,
    SyncPointsOverlay,
)

_app = QApplication.instance() or QApplication([])

WIDTH = 400
HEIGHT = 48
TAB_TOTAL = 48000
MP3_TOTAL = 48000


def _x_of(sample, total=TAB_TOTAL, width=WIDTH):
    inner_w = float(width) - 2.0 * PAD_X
    return int(round(PAD_X + (float(sample) / float(total)) * inner_w))


def _move_event(x, y, buttons=Qt.LeftButton):
    pt = QPointF(float(x), float(y))
    return QMouseEvent(QEvent.MouseMove, pt, pt, Qt.NoButton, buttons, Qt.NoModifier)


class OverlayBase(unittest.TestCase):
    def setUp(self):
        self.overlay = SyncPointsOverlay()
        self.overlay.resize(WIDTH, HEIGHT)
        self.overlay.set_song_duration(TAB_TOTAL, MP3_TOTAL)
        self.overlay.show()
        self.signals = []
        self.overlay.sync_map_changed.connect(lambda m: self.signals.append(m))

    def tearDown(self):
        self.overlay.hide()
        self.overlay.deleteLater()

    def _set_map(self, *pairs):
        self.overlay.set_sync_map(
            SyncMap(points=[SyncPoint(t, m) for (t, m) in pairs])
        )
        self.signals.clear()


class AddRemoveTests(OverlayBase):
    def test_add_point_creates_visual(self):
        QTest.mouseClick(self.overlay, Qt.LeftButton, pos=QPoint(200, LINE_TAB_Y))
        points = self.overlay.sync_map.points
        self.assertEqual(len(points), 1, "клик по пустому месту добавляет точку")
        self.assertEqual(len(self.overlay.visuals), 1)
        visual = self.overlay.visuals[0]
        self.assertEqual(visual.index, 0)
        self.assertEqual(visual.tab_sample, points[0].tab_sample)
        self.assertEqual(visual.mp3_sample, points[0].mp3_sample)
        self.assertEqual(visual.y_tab, LINE_TAB_Y)
        self.assertEqual(visual.y_mp3, LINE_MP3_Y)
        self.assertEqual(visual.x, _x_of(points[0].tab_sample))
        self.assertEqual(len(self.signals), 1, "sync_map_changed эмитится один раз")
        self.assertIs(self.signals[0], self.overlay.sync_map)

    def test_add_point_on_empty_map_is_identity(self):
        self.overlay._add_point_at(_x_of(12000))
        p = self.overlay.sync_map.points[0]
        self.assertAlmostEqual(p.tab_sample, 12000, delta=200)
        self.assertEqual(p.mp3_sample, p.tab_sample, "на пустой карте mp3 = tab (identity)")

    def test_add_point_keeps_existing_curve(self):
        # кривая mp3 = tab / 2: новая точка должна лечь НА кривую, а не дать излом
        self._set_map((0, 0), (48000, 24000))
        self.overlay._add_point_at(_x_of(24000))
        points = self.overlay.sync_map.points
        self.assertEqual(len(points), 3)
        mid = points[1]
        self.assertAlmostEqual(mid.tab_sample, 24000, delta=200)
        self.assertAlmostEqual(mid.mp3_sample, 12000, delta=200)

    def test_no_add_without_duration(self):
        overlay = SyncPointsOverlay()
        overlay.resize(WIDTH, HEIGHT)
        overlay.show()
        try:
            self.assertFalse(overlay._add_point_at(200))
            self.assertEqual(len(overlay.sync_map.points), 0)
        finally:
            overlay.hide()
            overlay.deleteLater()

    def test_remove_point_right_click(self):
        self._set_map((24000, 24000))
        center = self.overlay.visuals[0].hit_rect.center()
        QTest.mouseClick(self.overlay, Qt.RightButton, pos=center)
        self.assertEqual(len(self.overlay.sync_map.points), 0, "ПКМ удаляет точку")
        self.assertEqual(len(self.overlay.visuals), 0)
        self.assertEqual(len(self.signals), 1)

    def test_right_click_on_empty_area_does_nothing(self):
        self._set_map((24000, 24000))
        QTest.mouseClick(self.overlay, Qt.RightButton, pos=QPoint(20, LINE_TAB_Y))
        self.assertEqual(len(self.overlay.sync_map.points), 1)
        self.assertEqual(len(self.signals), 0)

    def test_double_click_resets(self):
        self._set_map((12000, 12000), (36000, 36000))
        QTest.mouseDClick(self.overlay, Qt.LeftButton, pos=QPoint(200, LINE_TAB_Y))
        self.assertEqual(len(self.overlay.sync_map.points), 0, "двойной клик сбрасывает карту")
        self.assertEqual(len(self.overlay.visuals), 0)
        self.assertTrue(self.signals, "сброс сообщает sync_map_changed")
        self.assertEqual(len(self.signals[-1].points), 0)


class HitTestTests(OverlayBase):
    def test_hit_test_within_tolerance(self):
        self._set_map((24000, 30000))
        v = self.overlay.visuals[0]
        self.assertEqual(self.overlay._hit_test(QPoint(v.x, LINE_TAB_Y)), 0)
        self.assertEqual(
            self.overlay._hit_test(QPoint(v.x + HIT_TOLERANCE - 1, LINE_TAB_Y)), 0
        )
        self.assertEqual(
            self.overlay._hit_test(QPoint(v.x + HIT_TOLERANCE + 2, LINE_TAB_Y)),
            -1,
            "вне допуска попадания нет",
        )
        mp3_x = _x_of(30000, MP3_TOTAL)
        self.assertEqual(
            self.overlay._hit_test(QPoint(mp3_x + 3, LINE_MP3_Y)),
            0,
            "нижний (MP3) якорь тоже кликабелен",
        )

    def test_hit_anchor_distinguishes_tab_and_mp3(self):
        self._set_map((24000, 12000))
        v = self.overlay.visuals[0]
        self.assertEqual(self.overlay._hit_anchor(QPoint(v.x, LINE_TAB_Y))[1], "tab")
        self.assertEqual(
            self.overlay._hit_anchor(QPoint(_x_of(12000, MP3_TOTAL), LINE_MP3_Y))[1],
            "mp3",
        )

    def test_visuals_follow_resize(self):
        self._set_map((24000, 24000))
        x_before = self.overlay.visuals[0].x
        self.overlay.resize(WIDTH * 2, HEIGHT)
        x_after = self.overlay.visuals[0].x
        self.assertGreater(x_after, x_before, "resize пересчитывает геометрию точек")
        self.assertEqual(x_after, _x_of(24000, TAB_TOTAL, WIDTH * 2))


class DragTests(OverlayBase):
    def test_monotonicity_clamp_on_drag(self):
        self._set_map((12000, 12000), (36000, 36000))
        # тянем левую точку далеко вправо — она не должна перепрыгнуть соседа
        self.overlay._move_point(0, _x_of(40000))
        points = self.overlay.sync_map.points
        self.assertEqual(points[0].tab_sample, points[1].tab_sample - 1)
        self.assertEqual(points[1].tab_sample, 36000)
        # тянем правую точку влево за соседа
        self.overlay._move_point(1, _x_of(0))
        points = self.overlay.sync_map.points
        self.assertEqual(points[1].tab_sample, points[0].tab_sample + 1)
        self.assertLess(points[0].tab_sample, points[1].tab_sample)

    def test_mp3_anchor_drag_clamps_monotonically(self):
        self._set_map((12000, 8000), (36000, 30000))
        self.overlay._move_mp3_point(0, _x_of(40000, MP3_TOTAL))
        points = self.overlay.sync_map.points
        self.assertEqual(points[0].mp3_sample, 29999, "clamp по следующей точке")
        self.assertEqual(points[0].tab_sample, 12000, "tab_sample не меняется")
        self.overlay._move_mp3_point(1, _x_of(0, MP3_TOTAL))
        points = self.overlay.sync_map.points
        self.assertEqual(points[1].mp3_sample, points[0].mp3_sample + 1)
        self.assertEqual(points[1].tab_sample, 36000)

    def test_mp3_anchor_drag_moves_to_clicked_position(self):
        self._set_map((0, 0), (24000, 12000))
        self.overlay._move_mp3_point(1, _x_of(20000, MP3_TOTAL))
        p = self.overlay.sync_map.points[1]
        self.assertAlmostEqual(p.mp3_sample, 20000, delta=250)
        self.assertEqual(p.tab_sample, 24000)

    def test_drag_emits_once_on_release(self):
        self._set_map((24000, 24000))
        v = self.overlay.visuals[0]
        QTest.mousePress(self.overlay, Qt.LeftButton, pos=QPoint(v.x, LINE_TAB_Y))
        self.assertEqual(self.overlay._drag_index, 0, "нажатие на якорь начинает drag")

        target_x = _x_of(32000)
        self.overlay.mouseMoveEvent(_move_event(target_x, LINE_TAB_Y))
        self.assertAlmostEqual(
            self.overlay.sync_map.points[0].tab_sample, 32000, delta=250
        )
        self.assertEqual(len(self.signals), 0, "во время перетаскивания сигнала нет")

        QTest.mouseRelease(self.overlay, Qt.LeftButton, pos=QPoint(target_x, LINE_TAB_Y))
        self.assertEqual(len(self.signals), 1, "на отпускание — ровно один сигнал")
        self.assertAlmostEqual(self.signals[0].points[0].tab_sample, 32000, delta=250)

    def test_set_sync_map_does_not_emit(self):
        self.overlay.set_sync_map(SyncMap(points=[SyncPoint(100, 200)]))
        self.assertEqual(len(self.signals), 0, "программная установка карты молчит")
        self.assertEqual(len(self.overlay.visuals), 1)

    def test_set_sync_map_copies_input(self):
        src = SyncMap(points=[SyncPoint(100, 200)])
        self.overlay.set_sync_map(src)
        src.add_point(500, 600)
        self.assertEqual(
            len(self.overlay.sync_map.points), 1, "оверлей работает со своей копией карты"
        )


class HoverAndRenderTests(OverlayBase):
    def test_hover_signal(self):
        self._set_map((24000, 24000))
        hovered = []
        self.overlay.point_hovered.connect(hovered.append)
        v = self.overlay.visuals[0]
        self.overlay.mouseMoveEvent(_move_event(v.x, LINE_TAB_Y, buttons=Qt.NoButton))
        self.assertEqual(hovered[-1], 0)
        self.overlay.mouseMoveEvent(_move_event(10, LINE_TAB_Y, buttons=Qt.NoButton))
        self.assertEqual(hovered[-1], -1)

    def test_no_qt_object_allocations_in_paint(self):
        src = inspect.getsource(SyncPointsOverlay.paintEvent)
        for banned in (
            "QPen(",
            "QBrush(",
            "QColor(",
            "QFont(",
            "QRect(",
            "QRectF(",
            "QPoint(",
        ):
            self.assertNotIn(banned, src, f"paintEvent не должен создавать {banned}")

    def test_paint_10_points_under_2_ms(self):
        pairs = [(i * 4000 + 1000, i * 4000 + 1500) for i in range(10)]
        self._set_map(*pairs)
        self.assertEqual(len(self.overlay.visuals), 10)
        pix = QPixmap(WIDTH, HEIGHT)
        for _ in range(3):  # прогрев
            self.overlay.render(pix)
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            self.overlay.render(pix)
            samples.append((time.perf_counter() - t0) * 1000.0)
        median_ms = statistics.median(samples)
        self.assertLess(
            median_ms,
            2.0,
            f"медиана отрисовки 10 точек {median_ms:.3f} мс (бюджет < 2 мс)",
        )

    def test_point_radius_constant(self):
        self.assertEqual(POINT_RADIUS, 6)


if __name__ == "__main__":
    unittest.main()
