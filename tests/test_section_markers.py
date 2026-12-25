import os
import sys
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.gp_importer import (
    RawMeasureHeader,
    RawScore,
    RawTrack,
    _gpif_section_marker,
    _legacy_marker_title,
    build_song,
)
from core.models import Song

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


class SectionMarkerHelpersTests(unittest.TestCase):
    """B5.3: чистые хелперы разбора маркеров секций (без фикстур)."""

    def test_gpif_section_letter_and_title(self):
        xml = (
            "<MasterBar><Section>"
            "<Letter><![CDATA[A]]></Letter>"
            "<Text><![CDATA[ Chorus ]]></Text>"
            "</Section></MasterBar>"
        )
        letter, title = _gpif_section_marker(ET.fromstring(xml))
        self.assertEqual(letter, "A")
        self.assertEqual(title, "Chorus", "пробелы вокруг названия должны обрезаться")

    def test_gpif_section_empty_text(self):
        xml = "<MasterBar><Section><Letter><![CDATA[]]></Letter><Text><![CDATA[  ]]></Text></Section></MasterBar>"
        self.assertEqual(_gpif_section_marker(ET.fromstring(xml)), ("", ""))

    def test_gpif_section_absent(self):
        self.assertEqual(_gpif_section_marker(ET.fromstring("<MasterBar><Bars>0 1</Bars></MasterBar>")), ("", ""))
        self.assertEqual(_gpif_section_marker(None), ("", ""))

    def test_gpif_section_with_namespace(self):
        xml = (
            '<MasterBar xmlns="http://example.com/gpif"><Section>'
            "<Letter>B</Letter><Text>Verse</Text>"
            "</Section></MasterBar>"
        )
        self.assertEqual(_gpif_section_marker(ET.fromstring(xml)), ("B", "Verse"))

    def test_legacy_marker_title_cp1251(self):
        class _Marker:
            title = "Êóïëåò 1"

        self.assertEqual(_legacy_marker_title(_Marker()), "Куплет 1")

    def test_legacy_marker_title_plain_and_none(self):
        class _Marker:
            title = "Intro"

        self.assertEqual(_legacy_marker_title(_Marker()), "Intro")
        self.assertEqual(_legacy_marker_title(None), "")


def _make_raw_score(headers, tempo=120.0):
    track = RawTrack(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures_beats=[[] for _ in headers],
    )
    return RawScore(title="Demo", artist="Test", initial_tempo=tempo, headers=headers, tracks=[track])


class BuildSongSectionsTests(unittest.TestCase):
    """B5.3: build_song переносит маркеры в Song.sections с началом такта в сэмплах."""

    def test_song_without_sections_has_empty_list(self):
        self.assertEqual(Song().sections, [])

    def test_sections_carry_measure_index_and_start_sample(self):
        headers = [
            RawMeasureHeader(index=0, time_sig=(4, 4), tempo_bpm=120.0, section_title="Intro"),
            RawMeasureHeader(index=1, time_sig=(4, 4), tempo_bpm=120.0),
            RawMeasureHeader(index=2, time_sig=(4, 4), tempo_bpm=120.0, section_title="Chorus", section_letter="B"),
            RawMeasureHeader(index=3, time_sig=(4, 4), tempo_bpm=120.0),
        ]
        song = build_song(_make_raw_score(headers), 48000)

        self.assertEqual(len(song.sections), 2)
        first, second = song.sections
        self.assertEqual((first.measure_index, first.title, first.letter), (0, "Intro", ""))
        self.assertEqual((second.measure_index, second.title, second.letter), (2, "Chorus", "B"))

        # 4/4 при 120 BPM = 2 секунды = 96000 сэмплов на такт
        measure_samples = song.tracks[0].measures[2].start_sample
        self.assertEqual(measure_samples, 96000 * 2)
        self.assertEqual(first.start_sample, 0)
        self.assertEqual(second.start_sample, measure_samples)

    def test_sections_repeat_on_unrolled_repeats(self):
        headers = [
            RawMeasureHeader(index=0, time_sig=(4, 4), tempo_bpm=120.0, is_repeat_open=True, section_title="Intro"),
            RawMeasureHeader(index=1, time_sig=(4, 4), tempo_bpm=120.0, repeat_close=2),
            RawMeasureHeader(index=2, time_sig=(4, 4), tempo_bpm=120.0, section_title="Chorus"),
            RawMeasureHeader(index=3, time_sig=(4, 4), tempo_bpm=120.0),
        ]
        song = build_song(_make_raw_score(headers), 48000)

        # Раскрытая аранжировка: такты 0,1,0,1,2,3 → Intro на 0-м и 2-м, Chorus на 4-м
        self.assertEqual(
            [(s.measure_index, s.title) for s in song.sections],
            [(0, "Intro"), (2, "Intro"), (4, "Chorus")],
        )


class FixtureSectionsTests(unittest.TestCase):
    """Информационная проверка на локальных фикстурах (в публичном репо их нет → skip)."""

    def _fixture(self, ext: str):
        if not os.path.isdir(FIXTURES_DIR):
            self.skipTest("нет папки tests/fixtures/")
        for name in sorted(os.listdir(FIXTURES_DIR)):
            if name.lower().endswith(ext):
                return os.path.join(FIXTURES_DIR, name)
        self.skipTest(f"нет фикстуры {ext} в tests/fixtures/")

    def test_gp_fixture_has_sections(self):
        from core.gp_importer import open_gp_file

        path = self._fixture(".gp")
        song = open_gp_file(path, sample_rate=48000).get_song()
        self.assertTrue(song.sections, "в GPIF-фикстуре должны найтись секции <Section><Text>")
        titles = {s.title for s in song.sections}
        self.assertIn("Chorus", titles)

    def test_gtp_fixture_has_cyrillic_sections(self):
        from core.gp_importer import open_gp_file

        path = self._fixture(".gtp")
        song = open_gp_file(path, sample_rate=48000).get_song()
        self.assertTrue(song.sections, "в legacy-фикстуре должны найтись маркеры measureHeader.marker")
        self.assertTrue(any("Куплет" in s.title for s in song.sections), f"ожидались русские названия, получено: {[s.title for s in song.sections]}")


if __name__ == "__main__":
    unittest.main()
