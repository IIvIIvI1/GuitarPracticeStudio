"""C3.2: поддержка каподастра — парсинг, звук (note_to_midi) и отметка на грифе.

Проверяется: GPIF <CapoFret> (.gp/.gpx) и legacy track.offset (.gp5) → Track.capo;
учёт capo в core/synth_engine.note_to_midi (не-ударные +capo полутонов, ударные — без);
FretboardWidget.set_capo (clamp 0..24, подпись «Капо N» / «Capo N», рендер без ошибок);
спокойный цвет струн в покое (#3a332c, alpha 110) и нейтральные preview-точки;
i18n-ключ capo_badge (ru + en).
"""

import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

from core.gp_importer import _gpif_track_capo, open_gp_file
from core.models import Note, Track
from core.synth_engine import note_to_midi
from ui.i18n import STRINGS
from ui.widgets.fretboard_widget import FretboardWidget

_app = QApplication.instance() or QApplication([])

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")


def _fixture(ext: str):
    if not os.path.isdir(FIXTURES_DIR):
        return None
    for name in sorted(os.listdir(FIXTURES_DIR)):
        if name.lower().endswith(ext):
            return os.path.join(FIXTURES_DIR, name)
    return None


def _make_gpif_xml(capo_tag: str) -> str:
    """Минимальный score.gpif: 1 трек, 1 такт 4/4, одна нота (струна 1, лад 3)."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<GPIF><Score><Title>Capo test</Title></Score>"
        '<Tracks><Track id="0"><Name>Guitar</Name>'
        f"{capo_tag}"
        '<Properties><Property name="Tuning"><Pitches>40 45 50 55 59 64</Pitches></Property>'
        "</Properties></Track></Tracks>"
        "<MasterBars><MasterBar><Time>4/4</Time><Bars><Bar>0</Bar></Bars></MasterBar></MasterBars>"
        '<Bars><Bar id="0"><Voices><Voice>0</Voice></Voices></Bar></Bars>'
        '<Voices><Voice id="0"><Beats><Beat>0</Beat></Beats></Voice></Voices>'
        '<Beats><Beat id="0"><Rhythm ref="0"/><Notes><Note>0</Note></Notes></Beat></Beats>'
        '<Rhythms><Rhythm id="0"><NoteValue>Whole</NoteValue></Rhythm></Rhythms>'
        '<Notes><Note id="0"><Properties>'
        '<Property name="String"><String>5</String></Property>'
        '<Property name="Fret"><Fret>3</Fret></Property>'
        "</Properties></Note></Notes>"
        "</GPIF>"
    )


def _write_gp(tmpdir: str, xml: str, name: str = "capo_synthetic.gp") -> str:
    path = os.path.join(tmpdir, name)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("VERSION", "7.0.0")
        zf.writestr("Content/score.gpif", xml)
    return path


class GpifCapoTests(unittest.TestCase):
    def test_gpif_capofret_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, _make_gpif_xml("<CapoFret>3</CapoFret>"))
            song = open_gp_file(path, sample_rate=48000).get_song()
            self.assertEqual(song.tracks[0].capo, 3, "GPIF <CapoFret> → Track.capo")

    def test_gpif_without_capofret_is_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, _make_gpif_xml(""))
            song = open_gp_file(path, sample_rate=48000).get_song()
            self.assertEqual(song.tracks[0].capo, 0)

    def test_gpif_capo_helper_edge_cases(self):
        self.assertEqual(_gpif_track_capo(None), 0)
        self.assertEqual(_gpif_track_capo(ET.fromstring("<Track/>")), 0)
        self.assertEqual(_gpif_track_capo(ET.fromstring("<Track><CapoFret>4</CapoFret></Track>")), 4)
        self.assertEqual(
            _gpif_track_capo(ET.fromstring("<Track><CapoFret>-2</CapoFret></Track>")),
            0,
            "отрицательный каподастр → 0",
        )
        self.assertEqual(
            _gpif_track_capo(
                ET.fromstring(
                    '<Track><Properties><Property name="CapoFret">2</Property></Properties></Track>'
                )
            ),
            2,
            "fallback: <Property name=CapoFret>",
        )


class LegacyCapoTests(unittest.TestCase):
    def test_legacy_offset_parsed(self):
        """Legacy .gp5: track.offset (каподастр) → Track.capo (round-trip через PyGuitarPro)."""
        fixture = _fixture(".gp5")
        if not fixture:
            self.skipTest("нет .gp5 фикстуры")
        import guitarpro

        gp = guitarpro.parse(fixture)
        gp.tracks[0].offset = 2
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "capo_legacy.gp5")
            guitarpro.write(gp, path)
            song = open_gp_file(path, sample_rate=48000).get_song()
            self.assertEqual(song.tracks[0].capo, 2, "legacy track.offset → Track.capo")

    def test_legacy_fixture_offset_zero(self):
        fixture = _fixture(".gp5")
        if not fixture:
            self.skipTest("нет .gp5 фикстуры")
        song = open_gp_file(fixture, sample_rate=48000).get_song()
        self.assertEqual(song.tracks[0].capo, 0, "в фикстуре каподастра нет")


class NoteToMidiCapoTests(unittest.TestCase):
    GUITAR_TUNING = (64, 59, 55, 50, 45, 40)

    def _track(self, capo=0, role="guitar"):
        return Track(
            index=0,
            name="Guitar",
            instrument_role=role,
            program=25,
            channel_hint=0,
            tuning=self.GUITAR_TUNING,
            capo=capo,
        )

    def _note(self, string=1, fret=0):
        return Note(string=string, fret=fret, start_sample=0, duration_sample=480)

    def test_note_to_midi_with_capo(self):
        tr = self._track(capo=2)
        self.assertEqual(note_to_midi(tr, self._note(1, 0)), 66, "1-я струна 0 лад + 2 = F#4")
        self.assertEqual(note_to_midi(tr, self._note(1, 3)), 69)
        self.assertEqual(note_to_midi(tr, self._note(6, 0)), 42, "6-я открытая + 2 = F#2")

    def test_note_to_midi_capo_zero_unchanged(self):
        tr = self._track(capo=0)
        self.assertEqual(note_to_midi(tr, self._note(1, 0)), 64)
        self.assertEqual(note_to_midi(tr, self._note(6, 0)), 40)

    def test_drums_ignore_capo(self):
        tr = Track(
            index=1,
            name="Drums",
            instrument_role="drums",
            program=0,
            channel_hint=9,
            capo=5,
        )
        self.assertEqual(note_to_midi(tr, self._note(1, 36)), 36, "ударные не транспонируются")
        self.assertEqual(note_to_midi(tr, self._note(1, 42)), 42)


class FretboardCapoTests(unittest.TestCase):
    def _widget(self):
        w = FretboardWidget()
        w.resize(900, 130)
        return w

    def test_fretboard_set_capo_clamps_and_paints(self):
        w = self._widget()
        self.assertEqual(w._capo, 0)
        w.set_capo(3)
        self.assertEqual(w._capo, 3)
        self.assertEqual(w._capo_label(), "Капо 3", "подпись на русском")
        w.render([(2, 3)])
        w.grab()  # планка каподастра рисуется без ошибок

        w.set_language("en")
        self.assertEqual(w._capo_label(), "Capo 3")

        w.set_capo(-5)
        self.assertEqual(w._capo, 0, "отрицательный каподастр → 0")
        w.set_capo(99)
        self.assertEqual(w._capo, 24, "clamp 0..24")
        w.set_capo("bad")
        self.assertEqual(w._capo, 0)
        w.deleteLater()

    def test_fretboard_note_label_with_capo(self):
        w = self._widget()
        w.set_capo(2)
        self.assertEqual(w._note_label(1, 0), "F#", "открытая 1-я + каподастр 2 = F#")
        self.assertEqual(w._note_label(6, 0), "F#", "открытая 6-я + каподастр 2 = F#")
        w.set_capo(0)
        self.assertEqual(w._note_label(1, 0), "E")
        w.deleteLater()

    def test_fretboard_strings_idle_color(self):
        """C3.2: в покое струны графитовые (#3a332c, alpha 110), preview-точки нейтральные."""
        w = self._widget()
        idle = w._c_string_idle
        self.assertEqual((idle.red(), idle.green(), idle.blue(), idle.alpha()), (58, 51, 44, 110))
        self.assertTrue(w._preview_pens, "кэш preview-перьев существует")
        for pen in w._preview_pens:
            self.assertEqual(
                pen.color().name(), "#3a332c", "будущие позиции без цвета струны"
            )
        w.deleteLater()


class CapoI18nTests(unittest.TestCase):
    def test_i18n_capo_badge_ru_en(self):
        for lang in ("ru", "en"):
            val = STRINGS[lang].get("capo_badge", "")
            self.assertTrue(val, f"нет ключа capo_badge в {lang}")
            self.assertNotEqual(val, "capo_badge")
            self.assertIn("{0}", val, "шаблон содержит номер лада")
        self.assertEqual(STRINGS["ru"]["capo_badge"], "Капо {0}")
        self.assertEqual(STRINGS["en"]["capo_badge"], "Capo {0}")


if __name__ == "__main__":
    unittest.main()
