import os
import sys
import time
import unittest

# Тесты виджета работают без реального экрана
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

from ui.widgets.fretboard_widget import FretboardWidget

_app = QApplication.instance() or QApplication([])


class FretboardAfterglowTests(unittest.TestCase):
    def _widget(self):
        w = FretboardWidget()
        w.resize(900, 130)
        return w

    def test_no_own_timer(self):
        """B5.2: у виджета нет собственного QTimer — кадры приходят от MainWindow."""
        w = self._widget()
        self.assertFalse(hasattr(w, "_timer"), "FretboardWidget не должен владеть QTimer")

    def test_render_emits_animation_requested(self):
        w = self._widget()
        hits = []
        w.animationRequested.connect(lambda: hits.append(1))
        w.render([(2, 3)])
        self.assertEqual(len(hits), 1)

    def test_render_creates_afterglow(self):
        w = self._widget()
        w.render([(2, 3)])
        self.assertEqual(w._afterglow, [])
        w.render([(3, 5)])
        self.assertEqual(w._afterglow, [(2, 3)])
        self.assertTrue(w.has_active_animation())

    def test_advance_frame_expires_afterglow(self):
        w = self._widget()
        w.render([(2, 3)])
        w.render([(3, 5)])
        w.advance_frame(time.perf_counter() + 0.5)
        self.assertEqual(w._afterglow, [])
        self.assertFalse(w.has_active_animation())

    def test_no_animation_after_view_done(self):
        w = self._widget()
        w.render([(2, 3)])
        w.advance_frame(time.perf_counter() + 0.5)
        self.assertFalse(w.has_active_animation())

    def test_fade_dirty_rect_inside_widget(self):
        w = self._widget()
        w.render([(2, 3)])
        w.render([(3, 5)])
        r = w._fade_dirty_rect()
        self.assertTrue(r.isValid())
        self.assertGreaterEqual(r.left(), 0)
        self.assertGreaterEqual(r.top(), 0)
        self.assertLessEqual(r.right(), w.width())
        self.assertLessEqual(r.bottom(), w.height())

    def test_paint_stats_collected_and_reset(self):
        w = self._widget()
        w.render([(2, 3)])
        w.grab()
        n, total, mx = w.take_paint_stats()
        self.assertGreaterEqual(n, 1)
        self.assertGreater(total, 0.0)
        self.assertGreaterEqual(mx, 0.0)
        self.assertEqual(w.take_paint_stats(), (0, 0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
