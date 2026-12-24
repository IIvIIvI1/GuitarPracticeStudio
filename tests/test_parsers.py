import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.gp_importer import open_gp_file

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")

EXPECTED_FORMATS = {
    ".gp3": "Guitar Pro 3 (legacy)",
    ".gp4": "Guitar Pro 4 (legacy)",
    ".gp5": "Guitar Pro 5 (legacy)",
    ".gpx": "Guitar Pro 6 (BCFZ)",
    ".gp":  "Guitar Pro 7/8 (ZIP+GPIF)",
    ".gtp": "Guitar Pro wrapper (any)",
}


def _find_fixtures(ext: str) -> list[str]:
    if not os.path.isdir(FIXTURES_DIR):
        return []
    return [
        os.path.join(FIXTURES_DIR, name)
        for name in sorted(os.listdir(FIXTURES_DIR))
        if name.lower().endswith(ext)
    ]


class ParserFormatTests(unittest.TestCase):
    """Парсер должен читать каждый поддерживаемый формат без ошибок."""

    def _test_format(self, ext: str):
        paths = _find_fixtures(ext)
        if not paths:
            self.skipTest(f"нет фикстуры {ext} в tests/fixtures/")

        for path in paths:
            with self.subTest(file=os.path.basename(path)):
                handle = open_gp_file(path, sample_rate=48000)
                song = handle.get_song()

                self.assertTrue(song.tracks, f"{ext}: нет треков")
                nonempty_tracks = [
                    t for t in song.tracks if any(m.beats for m in t.measures)
                ]
                self.assertTrue(nonempty_tracks, f"{ext}: все треки пустые")

                total_notes = sum(
                    len(b.notes)
                    for t in song.tracks
                    for m in t.measures
                    for b in m.beats
                )
                self.assertGreater(total_notes, 0, f"{ext}: нет ни одной ноты")


for _ext in EXPECTED_FORMATS:
    _safe = _ext.lstrip(".").replace(".", "_")
    setattr(
        ParserFormatTests,
        f"test_{_safe}",
        lambda self, e=_ext: self._test_format(e),
    )


class FormatCoverageReport(unittest.TestCase):
    """Информационный тест: печатает, какие форматы есть в фикстурах."""

    def test_report(self):
        print("\n=== Покрытие форматов ===")
        missing = []
        for ext, label in EXPECTED_FORMATS.items():
            count = len(_find_fixtures(ext))
            if count == 0:
                status = "НЕТ ФИКСТУРЫ"
                missing.append(ext)
            else:
                status = f"{count} файл(ов)"
            print(f"  {ext:<5}  {label:<30}  {status}")
        if missing:
            print(f"\n  Добавьте в tests/fixtures/ файлы для: {', '.join(missing)}")
        print()