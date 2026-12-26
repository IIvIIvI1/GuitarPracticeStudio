import os
import sys
import unittest

# Тесты виджета работают без реального экрана
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from core.models import Measure, SectionMark, Song, Track
from ui.song_adapter import sections_to_minimap, track_to_view_segments
from ui.widgets.minimap_widget import MinimapWidget, section_palette_id

_app = QApplication.instance() or QApplication([])


def _make_song(measure_durations: list[int], sections: list[tuple[int, str, str]]):
    """Синтетическая песня: такты заданной длительности (в сэмплах) + маркеры секций."""
    measures = []
    cur = 0
    for i, dur in enumerate(measure_durations):
        measures.append(
            Measure(
                index=i,
                time_sig=(4, 4),
                start_sample=cur,
                duration_sample=dur,
                tempo_bpm=120.0,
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
    marks = [
        SectionMark(
            measure_index=m_idx,
            title=title,
            letter=letter,
            start_sample=measures[m_idx].start_sample,
        )
        for (m_idx, title, letter) in sections
    ]
    song = Song(
        title="Test",
        artist="Test",
        sample_rate=1000,
        tracks=[track],
        is_expanded=True,
        sections=marks,
    )
    return song, track


class SectionNormalizationTests(unittest.TestCase):
    """B5.3: секции нормализуются по ДЛИТЕЛЬНОСТИ песни (сэмплы), а не по номеру такта."""

    def test_equal_measures_ratios_and_segment_index(self):
        song, track = _make_song([1000, 1000, 1000, 1000], [(0, "Intro", ""), (2, "Chorus", "B")])
        segments, _beats, sample_starts = track_to_view_segments(song, track)

        out = sections_to_minimap(song, track, segments, sample_starts)

        self.assertEqual([s["title"] for s in out], ["Intro", "Chorus"])
        self.assertAlmostEqual(out[0]["start_ratio"], 0.0)
        self.assertAlmostEqual(out[0]["end_ratio"], 0.5)
        self.assertAlmostEqual(out[1]["start_ratio"], 0.5)
        self.assertAlmostEqual(out[1]["end_ratio"], 1.0)
        self.assertEqual([s["seg_index"] for s in out], [0, 2])
        self.assertEqual(out[1]["letter"], "B")

    def test_uneven_measures_normalized_by_duration(self):
        # Первый такт 1000 сэмплов, второй 3000: маркер на такте 1 = 25% песни, а не 50%
        song, track = _make_song([1000, 3000], [(0, "Intro", ""), (1, "Verse", "")])
        segments, _beats, sample_starts = track_to_view_segments(song, track)

        out = sections_to_minimap(song, track, segments, sample_starts)

        self.assertAlmostEqual(out[1]["start_ratio"], 0.25)
        self.assertAlmostEqual(out[0]["end_ratio"], 0.25)
        self.assertAlmostEqual(out[1]["end_ratio"], 1.0)

    def test_ratios_are_monotonic_and_contiguous(self):
        song, track = _make_song([500, 1500, 700, 1300, 1000], [(0, "Intro", ""), (1, "Verse", ""), (3, "Chorus", "")])
        segments, _beats, sample_starts = track_to_view_segments(song, track)

        out = sections_to_minimap(song, track, segments, sample_starts)

        self.assertEqual(len(out), 3)
        self.assertAlmostEqual(out[0]["start_ratio"], 0.0)
        for i in range(len(out) - 1):
            self.assertAlmostEqual(out[i]["end_ratio"], out[i + 1]["start_ratio"])
        self.assertAlmostEqual(out[-1]["end_ratio"], 1.0)
        for s in out:
            self.assertGreaterEqual(s["start_ratio"], 0.0)
            self.assertLessEqual(s["end_ratio"], 1.0)
            self.assertLess(s["start_ratio"], s["end_ratio"])

    def test_empty_cases(self):
        song, track = _make_song([1000, 1000], [])
        segments, _beats, sample_starts = track_to_view_segments(song, track)
        self.assertEqual(sections_to_minimap(song, track, segments, sample_starts), [])

        song2, track2 = _make_song([1000, 1000], [(1, "Verse", "")])
        segments2, _b2, _starts2 = track_to_view_segments(song2, track2)
        # Без сегментов функция не падает и отдаёт seg_index = 0
        out = sections_to_minimap(song2, track2, segments2, [])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["seg_index"], 0)

    def test_invalid_and_duplicate_sections_skipped(self):
        song, track = _make_song([1000, 1000, 1000], [(0, "Intro", ""), (1, "  ", ""), (2, "Outro", "")])
        # Маркер вне диапазона тактов и дубликат на том же такте
        song.sections.append(SectionMark(measure_index=99, title="Ghost"))
        song.sections.append(SectionMark(measure_index=0, title="Dup"))
        segments, _beats, sample_starts = track_to_view_segments(song, track)

        out = sections_to_minimap(song, track, segments, sample_starts)

        self.assertEqual([s["title"] for s in out], ["Intro", "Outro"])


class _StubMouseEvent:
    """Мини-заглушка QMouseEvent: виджету нужны только button/buttons/position."""

    def __init__(self, pos, button=Qt.LeftButton, buttons=Qt.NoButton):
        self._pos = QPointF(pos)
        self._button = button
        self._buttons = buttons

    def button(self):
        return self._button

    def buttons(self):
        return self._buttons

    def position(self):
        return self._pos


def _demo_segments(count=8):
    return [{"pos": [(1, 0)], "measure_idx": i // 2} for i in range(count)]


def _demo_sections():
    return [
        {"title": "Intro", "letter": "", "start_ratio": 0.0, "end_ratio": 0.5, "seg_index": 0},
        {"title": "Chorus", "letter": "B", "start_ratio": 0.5, "end_ratio": 1.0, "seg_index": 4},
    ]


class MinimapHitTestTests(unittest.TestCase):
    """B5.3: приоритет hit-test — верхняя полоса (секции) над телом (петля A-B)."""

    def _widget(self):
        w = MinimapWidget()
        w.resize(400, 48)
        w.set_song_data(_demo_segments(), _demo_sections())
        return w

    def test_palette_keywords(self):
        self.assertEqual(section_palette_id("Intro"), 0)
        self.assertEqual(section_palette_id("Куплет 1"), 1)
        self.assertEqual(section_palette_id("Chorus"), 2)
        self.assertEqual(section_palette_id("Solo 1"), 4)
        self.assertEqual(section_palette_id("Нечто непонятное"), 5)

    def test_section_rects_follow_normalized_ratios(self):
        w = self._widget()
        self.assertEqual(len(w._sec_rects), 2)
        inner_x = w._inner_x
        inner_w = w._inner_w
        self.assertAlmostEqual(w._sec_rects[0].left(), inner_x, places=3)
        self.assertAlmostEqual(w._sec_rects[1].left(), inner_x + 0.5 * inner_w, places=3)
        self.assertAlmostEqual(w._sec_rects[1].right(), inner_x + inner_w, delta=1.5)

    def test_strip_click_has_priority_over_body(self):
        w = self._widget()
        seen = {"section": [], "segment": [], "loop": []}
        w.seekSection.connect(lambda i: seen["section"].append(i))
        w.seekSegment.connect(lambda i: seen["segment"].append(i))
        w.loopRangeSelected.connect(lambda a, b: seen["loop"].append((a, b)))

        # x=250 → доля 0.63 (Chorus), y=10 → полоса секций
        w.mousePressEvent(_StubMouseEvent(QPointF(250.0, 10.0), Qt.LeftButton, Qt.LeftButton))

        self.assertEqual(seen["section"], [4], "клик по полосе должен перейти к началу Chorus")
        self.assertEqual(seen["segment"], [], "клик по полосе не должен срабатывать как клик по телу")
        self.assertEqual(seen["loop"], [], "клик по полосе не должен выделять петлю")
        self.assertIsNone(w._drag_anchor, "клик по секции не начинает drag петли A-B")

    def test_strip_click_does_not_touch_loop_state(self):
        w = self._widget()
        w.set_state(3, 2, 6)
        before = (w._loop_start, w._loop_end, w._loop_rect is not None)
        self.assertTrue(before[2])

        w.mousePressEvent(_StubMouseEvent(QPointF(100.0, 8.0), Qt.LeftButton, Qt.LeftButton))

        after = (w._loop_start, w._loop_end, w._loop_rect is not None)
        self.assertEqual(before, after, "петля A-B не должна сбрасываться/сдвигаться от клика по секции")

    def test_body_click_goes_to_segment_not_section(self):
        w = self._widget()
        seen = {"section": [], "segment": [], "loop": []}
        w.seekSection.connect(lambda i: seen["section"].append(i))
        w.seekSegment.connect(lambda i: seen["segment"].append(i))
        w.loopRangeSelected.connect(lambda a, b: seen["loop"].append((a, b)))

        # Та же x, но y=30 — тело карты
        w.mousePressEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.LeftButton, Qt.LeftButton))

        self.assertEqual(seen["segment"], [5], "клик в теле переходит к сегменту под курсором")
        self.assertEqual(seen["section"], [], "клик в теле не должен выбирать секцию")
        self.assertEqual(w._drag_anchor, 5)


    def test_strip_hit_only_inside_strip_band(self):
        w = self._widget()
        self.assertIsNotNone(w.section_index_at(QPointF(250.0, 10.0)))
        self.assertIsNone(w.section_index_at(QPointF(250.0, 30.0)), "в теле секций нет")
        self.assertIsNone(w.section_index_at(QPointF(2.0, 10.0)), "вне внутренней области секций нет")
        self.assertTrue(w.in_section_strip(QPointF(250.0, 10.0)))
        self.assertFalse(w.in_section_strip(QPointF(250.0, 30.0)))

    def test_tooltip_shows_section_title_on_hover(self):
        w = self._widget()
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Chorus")
        w.mouseMoveEvent(_StubMouseEvent(QPointF(100.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Intro")
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "", "в теле карты тултип секции убирается")

    def test_tooltip_includes_measure_range(self):
        """B5.4: tooltip плашки секции показывает диапазон тактов (1-based, ru/en)."""
        w = MinimapWidget()
        w.resize(400, 48)
        sections = [
            {"title": "Intro", "start_ratio": 0.0, "end_ratio": 0.4, "seg_index": 0,
             "start_measure": 0, "end_measure": 3},
            {"title": "Chorus", "start_ratio": 0.4, "end_ratio": 1.0, "seg_index": 4,
             "start_measure": 16, "end_measure": 23},
        ]
        w.set_song_data(_demo_segments(), sections, lang="ru")
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Chorus (такты 17–24)")

        w.mouseMoveEvent(_StubMouseEvent(QPointF(50.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Intro (такты 1–4)")

        # Переключение языка меняет подпись диапазона без перезагрузки песни
        w.set_language("en")
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Chorus (bars 17–24)")

        w.set_language("ru")
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 10.0), Qt.NoButton, Qt.NoButton))
        self.assertEqual(w.toolTip(), "Chorus (такты 17–24)")

    def test_drag_in_body_emits_loop_range(self):
        w = self._widget()
        seen = {"section": [], "segment": [], "loop": []}
        w.seekSection.connect(lambda i: seen["section"].append(i))
        w.seekSegment.connect(lambda i: seen["segment"].append(i))
        w.loopRangeSelected.connect(lambda a, b: seen["loop"].append((a, b)))

        w.mousePressEvent(_StubMouseEvent(QPointF(60.0, 30.0), Qt.LeftButton, Qt.LeftButton))   # сегмент 1
        w.mouseMoveEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.NoButton, Qt.LeftButton))     # сегмент 5
        self.assertTrue(w._dragging)
        self.assertIsNotNone(w._preview_rect, "во время перетаскивания видно превью петли")
        w.mouseReleaseEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.LeftButton, Qt.NoButton))

        self.assertEqual(seen["loop"], [(1, 5)], "перетаскивание задаёт диапазон петли A-B")
        self.assertEqual(seen["section"], [])
        self.assertIsNone(w._preview_rect, "после отпускания превью убирается")

    def test_simple_body_click_without_move_emits_no_loop(self):
        w = self._widget()
        loop_hits = []
        w.loopRangeSelected.connect(lambda a, b: loop_hits.append((a, b)))

        w.mousePressEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.LeftButton, Qt.LeftButton))
        w.mouseReleaseEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.LeftButton, Qt.NoButton))

        self.assertEqual(loop_hits, [], "обычный клик без движения петлю не меняет")

    def test_narrow_section_has_no_label(self):
        w = self._widget()
        w.set_song_data(
            _demo_segments(),
            [
                {"title": "Intro", "start_ratio": 0.0, "end_ratio": 0.02, "seg_index": 0},
                {"title": "Very Long Section Name", "start_ratio": 0.02, "end_ratio": 1.0, "seg_index": 1},
            ],
        )
        self.assertEqual(w._sec_labels[0], "", "узкая плашка подпись не рисует")
        self.assertTrue(w._sec_labels[1].startswith("Very"))
        self.assertLessEqual(len(w._sec_labels[1]), len("Very Long Section Name"))

    def test_set_song_data_without_sections_keeps_old_behaviour(self):
        w = MinimapWidget()
        w.resize(400, 48)
        w.set_song_data(_demo_segments())
        self.assertEqual(w._sections, [])
        self.assertEqual(w._sec_rects, [])

        hits = []
        w.seekSegment.connect(lambda i: hits.append(i))
        w.mousePressEvent(_StubMouseEvent(QPointF(250.0, 30.0), Qt.LeftButton, Qt.LeftButton))
        self.assertEqual(hits, [5], "без секций поведение тела прежнее")

    def test_paint_does_not_crash(self):
        w = self._widget()
        w.set_state(2, 4, 8)
        w.mark_error(1)
        w.mark_error(1)
        pix = w.grab()
        self.assertEqual((pix.width(), pix.height()), (400, 96))  # C3.1: высота мини-карты 96 px

        w.set_song_data([], [])
        w.grab()  # пустые данные — тоже без падения


if __name__ == "__main__":
    unittest.main()
