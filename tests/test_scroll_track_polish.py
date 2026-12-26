"""C3.1: визуальная полировка дорожки табулатур (ui/widgets/scroll_track_widget.py).

Проверяется: 3 видимых такта на ширине дорожки, цвета капсул совпадают с
палитрой струн грифа (STRING_COLORS из fretboard_widget.py), в исходнике
paintEvent нет конструкторов QPen(/QBrush(/QColor(/QFont(/QLinearGradient(,
рендер в QPixmap проходит без ошибок, медиана кадра < 16.6 мс.
"""

import ast
import os
import statistics
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

from ui.widgets import fretboard_widget, scroll_track_widget
from ui.widgets.scroll_track_widget import ScrollTrackWidget

_app = QApplication.instance() or QApplication([])

WIDTH = 1200
HEIGHT = 400


def _items(count=40, step=0.5, dur=0.45):
    """Сегменты в формате main_window: (offset, [(string, fret)], dur, tech)."""
    out = []
    for i in range(count):
        string = (i % 6) + 1
        fret = (i * 3) % 12
        out.append((i * step, [(string, fret)], dur, {}))
    return out


class ScrollTrackPolishBase(unittest.TestCase):
    def setUp(self):
        self.widget = ScrollTrackWidget()
        self.widget.resize(WIDTH, HEIGHT)
        self.widget.set_beats_per_bar(4.0)
        self.widget.set_auto_zoom_enabled(True)

    def tearDown(self):
        self.widget.deleteLater()


class StringPaletteTests(ScrollTrackPolishBase):
    def test_string_colors_match_fretboard(self):
        self.assertEqual(
            scroll_track_widget.STRING_COLORS,
            fretboard_widget.STRING_COLORS,
            "палитра струн дорожки должна совпадать с палитрой грифа",
        )
        self.assertEqual(
            [c.name() for c in self.widget._qcolors],
            [QColor(c).name() for c in fretboard_widget.STRING_COLORS],
        )

    def test_capsule_colors_calm_palette(self):
        """C3.2: будущие ноты — спокойные монохромные капсулы, цвет струны — у активных/прошедших."""
        w = self.widget
        self.assertEqual(w._cap_future_fill.color().name(), QColor("#1e1a17").name())
        self.assertEqual(w._cap_future_pen.color().name(), QColor("#362f29").name())
        self.assertAlmostEqual(w._cap_future_pen.widthF(), 1.0, places=3)
        self.assertEqual(w._cap_future_text.name(), QColor("#d8d0c5").name())
        self.assertFalse(hasattr(w, "_cap_played_pen"), "у прошедших капсул нет рамки")
        self.assertFalse(hasattr(w, "_pen_act_halo"), "внешняя рамка-ореол удалена")

        for ci, hex_color in enumerate(fretboard_widget.STRING_COLORS):
            base = QColor(hex_color)
            played = w._cap_played_fill[ci]
            self.assertEqual(played.alpha(), 40, "прошедшая нота — затухание alpha ~40")
            self.assertEqual(
                (played.red(), played.green(), played.blue()),
                (base.red(), base.green(), base.blue()),
            )
            self.assertEqual(
                w._cap_active_fill[ci].name(),
                base.name(),
                "активная нота — яркая заливка цветом струны",
            )
            text = w._cap_active_text[ci].name()
            self.assertIn(text, (QColor("#12100e").name(), QColor("#f5eee6").name()))
            lum = 0.299 * base.red() + 0.587 * base.green() + 0.114 * base.blue()
            expected = QColor("#12100e").name() if lum >= 140.0 else QColor("#f5eee6").name()
            self.assertEqual(text, expected, "контрастный текст по яркости струны")

    def test_future_capsule_is_monochrome(self):
        """C3.2: будущие капсулы не зависят от струны — цвет струны не «шумит» заранее."""
        w = self.widget
        self.assertNotIsInstance(w._cap_future_pen, list, "одно перо на все струны")
        self.assertNotIsInstance(w._cap_future_text, list, "один цвет текста на все струны")
        for hex_color in fretboard_widget.STRING_COLORS:
            base = QColor(hex_color)
            self.assertNotEqual(w._cap_future_pen.color().name(), base.name())
            self.assertNotEqual(w._cap_future_text.name(), base.name())

    def test_active_string_highlight_is_delicate(self):
        """C3.2: линия 1.5 px alpha 150 + локальный ореол 56×12 px (без «шпал» на всю ширину)."""
        w = self.widget
        self.assertAlmostEqual(w.STR_GLOW_HALF, 28.0, places=3)
        for ci in range(len(fretboard_widget.STRING_COLORS)):
            pen = w._str_hl_pen[ci]
            self.assertAlmostEqual(pen.widthF(), 1.5, places=3)
            self.assertLessEqual(pen.color().alpha(), 160)
            grad = w._str_glow_brush[ci].gradient()
            self.assertAlmostEqual(grad.finalStop().x(), w.STR_GLOW_HALF * 2.0, places=3)

    def test_no_future_tail_and_no_outer_outline_in_paint_event(self):
        with open(scroll_track_widget.__file__, encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src)
        cls = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScrollTrackWidget"
        )
        paint = next(
            n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "paintEvent"
        )
        body = ast.get_source_segment(src, paint) or ""
        self.assertNotIn("_tail_future", body, "у будущих нот нет хвоста-полосы")
        self.assertNotIn("_pen_act_halo", body, "нет второй (внешней) рамки вокруг капсулы")
        self.assertNotIn("glow_w", body, "нет широкой полосы-ореола на всю дорожку")

    def test_capsule_geometry_constants(self):
        w = self.widget
        self.assertEqual(w.CAPSULE_R, min(6.0, w.CAPSULE_H / 2.0))
        rect = w._capsule_rect(100.0, 100.0, 5)
        self.assertAlmostEqual(rect.height(), w.CAPSULE_H)
        self.assertAlmostEqual(rect.width(), w.CAPSULE_W_NARROW)
        wide = w._capsule_rect(100.0, 100.0, 12)
        self.assertAlmostEqual(wide.width(), w.CAPSULE_W_WIDE, "двузначный лад — шире")


class PaintDisciplineTests(ScrollTrackPolishBase):
    def test_paint_event_has_no_qt_constructors(self):
        with open(scroll_track_widget.__file__, encoding="utf-8") as fh:
            src = fh.read()
        tree = ast.parse(src)
        cls = next(
            n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ScrollTrackWidget"
        )
        paint = next(
            n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "paintEvent"
        )
        body = ast.get_source_segment(src, paint) or ""
        for banned in ("QPen(", "QBrush(", "QColor(", "QFont(", "QLinearGradient("):
            self.assertNotIn(banned, body, f"paintEvent не должен создавать {banned}")

    def test_three_bars_visible(self):
        w = self.widget
        w.resize(WIDTH, HEIGHT)
        w.set_beats_per_bar(4.0)
        w.set_auto_zoom_enabled(True)
        ppb = w.px_per_beat
        bars = (WIDTH - 56.0) / ppb / 4.0
        self.assertAlmostEqual(bars, 3.0, delta=0.15, msg=f"видимых тактов {bars:.2f}, ждём ~3")
        self.assertAlmostEqual(w.zoom_factor * 100.0, 95.3, delta=1.0)

    def test_active_strings_tracking(self):
        w = self.widget
        w.set_window(_items())
        w.set_position(0.0, 120)
        self.assertEqual(w._active_strings, (0,), "нота на 1-й струне в начале — активна")
        w.set_position(0.5, 120)
        self.assertEqual(w._active_strings, (1,), "на 0.5 доли активна 2-я струна")

    def test_render_in_pixmap_no_errors(self):
        w = self.widget
        w.set_window(_items())
        w.set_position(0.25, 120)
        w.set_loop_zone(0.5, 2.0, True)
        pix = QPixmap(WIDTH, HEIGHT)
        w.render(pix)
        self.assertEqual((pix.width(), pix.height()), (WIDTH, HEIGHT))
        self.assertTrue(w._active_strings, "под курсором есть активная струна")


class FrameBudgetTests(ScrollTrackPolishBase):
    def test_frame_median_under_16_6_ms(self):
        w = self.widget
        w.set_window(_items())
        w.set_position(1.0, 120)
        pix = QPixmap(WIDTH, HEIGHT)
        for _ in range(3):  # прогрев
            w.render(pix)
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            w.render(pix)
            samples.append((time.perf_counter() - t0) * 1000.0)
        median_ms = statistics.median(samples)
        self.assertLess(
            median_ms,
            16.6,
            f"медиана кадра {median_ms:.2f} мс (бюджет 60 FPS < 16.6 мс)",
        )


if __name__ == "__main__":
    unittest.main()
