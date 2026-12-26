"""Нумерация струн и строй: .gp3/.gp4/.gp5/.gtp (legacy) и .gp/.gpx (GPIF).

Регрессия на критический баг: в GPIF <String> 0-базовый от САМОЙ НИЗКОЙ струны,
а <Property name="Tuning"><Pitches> идёт от нижней к верхней (40 45 50 55 59 64).
Внутренний формат GPS: 1-базовая нумерация от САМОЙ ВЫСОКОЙ струны,
tuning[0] = 1-я (верхняя).

Эталон из задачи: аккорд Cm (C3, G3, C4, D#4) на стандартном строе E-A-D-G-B-E
лежит на струнах 5-4-3-2 с ладами 3-5-5-4.
"""

import os
import sys
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.gp_importer import (  # noqa: E402
    STANDARD_TUNING,
    _decompress_bcfz,
    _extract_gpif_from_bcfs,
    _find_xml_section,
    _gpif_track_tuning,
    _strip_ns,
    _xml_by_id,
    _xml_first,
    _xml_ids_from,
    _xml_kids,
    _xml_note_val,
    load_raw_score,
    open_gp_file,
)
from core.models import Note, Track  # noqa: E402
from core.synth_engine import note_to_midi  # noqa: E402

FIXTURES_DIR = os.path.join(os.path.dirname(__file__), "fixtures")

# Названия нот по классу высоты (для проверок «какая нота звучит»)
PC_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _fixture(ext: str):
    if not os.path.isdir(FIXTURES_DIR):
        return None
    for name in sorted(os.listdir(FIXTURES_DIR)):
        if name.lower().endswith(ext):
            return os.path.join(FIXTURES_DIR, name)
    return None


def _note_name_with_octave(midi: int) -> str:
    """MIDI → «C3», «D#4» (научная нотация: C3 = 48, C4 = 60)."""
    octave = (int(midi) // 12) - 1
    return f"{PC_NAMES[int(midi) % 12]}{octave}"


def _make_gpif_xml(tuning: str, notes, track_name: str = "Guitar") -> str:
    """Минимальный score.gpif: 1 трек, 1 такт 4/4, один бит со списком нот.

    notes — пары (GPIF String, Fret); GPIF String 0 = самая низкая струна.
    """
    note_props = []
    note_refs = []
    for i, (string_idx, fret) in enumerate(notes):
        note_props.append(
            f'<Note id="{i}"><Properties>'
            f'<Property name="String"><String>{string_idx}</String></Property>'
            f'<Property name="Fret"><Fret>{fret}</Fret></Property>'
            f"</Properties></Note>"
        )
        note_refs.append(f"<Note>{i}</Note>")
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<GPIF><Score><Title>String mapping test</Title></Score>"
        '<Tracks><Track id="0">'
        f"<Name>{track_name}</Name>"
        "<Properties>"
        f'<Property name="Tuning"><Pitches>{tuning}</Pitches></Property>'
        "</Properties></Track></Tracks>"
        "<MasterBars><MasterBar><Time>4/4</Time><Bars><Bar>0</Bar></Bars></MasterBar></MasterBars>"
        '<Bars><Bar id="0"><Voices><Voice>0</Voice></Voices></Bar></Bars>'
        '<Voices><Voice id="0"><Beats><Beat>0</Beat></Beats></Voice></Voices>'
        f'<Beats><Beat id="0"><Rhythm ref="0"/><Notes>{"".join(note_refs)}</Notes></Beat></Beats>'
        '<Rhythms><Rhythm id="0"><NoteValue>Whole</NoteValue></Rhythm></Rhythms>'
        f"<Notes>{''.join(note_props)}</Notes>"
        "</GPIF>"
    )


def _write_gp(tmpdir: str, xml: str, name: str = "synthetic.gp") -> str:
    path = os.path.join(tmpdir, name)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("VERSION", "7.0.0")
        zf.writestr("Content/score.gpif", xml)
    return path


def _song_notes(path: str):
    """(song, [(string, fret), ...]) по всем нотам первого трека."""
    song = open_gp_file(path, sample_rate=48000).get_song()
    notes = [
        (int(n.string), int(n.fret))
        for m in song.tracks[0].measures
        for b in m.beats
        for n in b.notes
    ]
    return song, notes


class GpifStringMappingTests(unittest.TestCase):
    """GPIF (.gp/.gpx): String 0 = низкая струна → внутренняя 1-базовая от верхней."""

    def test_cm_chord_maps_to_strings_5_4_3_2_frets_3_5_5_4(self):
        # В файле (GP7) Cm-баррэ: 5-я струна 3, 4-я 5, 3-я 5, 2-я 4.
        # GPIF нумерует струны снизу вверх: 5-я → 1, 4-я → 2, 3-я → 3, 2-я → 4.
        xml = _make_gpif_xml("40 45 50 55 59 64", [(1, 3), (2, 5), (3, 5), (4, 4)])
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, xml)
            song, notes = _song_notes(path)

        self.assertEqual(song.tracks[0].tuning, (64, 59, 55, 50, 45, 40))
        self.assertEqual(sorted(notes), [(2, 4), (3, 5), (4, 5), (5, 3)])

        track = song.tracks[0]
        track_notes = [n for m in track.measures for b in m.beats for n in b.notes]
        by_pos = {(int(n.string), int(n.fret)): note_to_midi(track, n) for n in track_notes}
        self.assertEqual(by_pos[(5, 3)], 48, "5-я струна, лад 3 = C3")
        self.assertEqual(by_pos[(4, 5)], 55, "4-я струна, лад 5 = G3")
        self.assertEqual(by_pos[(3, 5)], 60, "3-я струна, лад 5 = C4")
        self.assertEqual(by_pos[(2, 4)], 63, "2-я струна, лад 4 = D#4")
        self.assertEqual(
            sorted(_note_name_with_octave(v) for v in by_pos.values()),
            ["C3", "C4", "D#4", "G3"],
        )

    def test_lowest_gpif_string_is_string_6(self):
        xml = _make_gpif_xml("40 45 50 55 59 64", [(0, 0), (5, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, xml)
            song, notes = _song_notes(path)
        self.assertEqual(sorted(notes), [(1, 0), (6, 0)])
        track = song.tracks[0]
        note_low = [
            n for m in track.measures for b in m.beats for n in b.notes if int(n.string) == 6
        ][0]
        self.assertEqual(note_to_midi(track, note_low), 40, "6-я струна 0 = E2 (MIDI 40)")

    def test_four_string_bass_order(self):
        xml = _make_gpif_xml("28 33 38 43", [(0, 0), (3, 0)], track_name="Bass")
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, xml)
            song, notes = _song_notes(path)
        track = song.tracks[0]
        self.assertEqual(track.instrument_role, "bass")
        self.assertEqual(track.tuning, (43, 38, 33, 28))
        self.assertEqual(sorted(notes), [(1, 0), (4, 0)])
        by_pos = {
            (int(n.string), int(n.fret)): note_to_midi(track, n)
            for m in track.measures
            for b in m.beats
            for n in b.notes
        }
        self.assertEqual(by_pos[(4, 0)], 28, "4-я струна баса = E1")
        self.assertEqual(by_pos[(1, 0)], 43, "1-я струна баса = G2")

    def test_seven_string_guitar(self):
        xml = _make_gpif_xml("35 40 45 50 55 59 64", [(0, 0), (1, 0)])
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_gp(tmp, xml)
            song, notes = _song_notes(path)
        track = song.tracks[0]
        self.assertEqual(track.tuning, (64, 59, 55, 50, 45, 40, 35))
        self.assertEqual(sorted(notes), [(6, 0), (7, 0)])
        by_pos = {
            int(n.string): note_to_midi(track, n)
            for m in track.measures
            for b in m.beats
            for n in b.notes
        }
        self.assertEqual(by_pos[7], 35, "7-я струна = B1")

    def test_tuning_helper_reverses_pitches(self):
        tr_el = ET.fromstring(
            "<Track><Staves><Staff><Properties>"
            '<Property name="Tuning"><Pitches>40 45 50 55 59 64</Pitches></Property>'
            "</Properties></Staff></Staves></Track>"
        )
        self.assertEqual(_gpif_track_tuning(tr_el), STANDARD_TUNING)

    def test_tuning_helper_returns_empty_for_drums_or_missing(self):
        zeros = ET.fromstring(
            '<Track><Properties><Property name="Tuning">'
            "<Pitches>0 0 0 0 0 0</Pitches></Property></Properties></Track>"
        )
        no_tuning = ET.fromstring("<Track><Name>X</Name></Track>")
        self.assertEqual(_gpif_track_tuning(zeros), [])
        self.assertEqual(_gpif_track_tuning(no_tuning), [])
        self.assertEqual(_gpif_track_tuning(None), [])


def _fixture_named(part: str, ext: str):
    if not os.path.isdir(FIXTURES_DIR):
        return None
    for name in sorted(os.listdir(FIXTURES_DIR)):
        low = name.lower()
        if low.endswith(ext) and part in low:
            return os.path.join(FIXTURES_DIR, name)
    return None


def _gpif_root(path: str) -> ET.Element:
    """Достаёт XML score.gpif из .gp (ZIP), .gpx (BCFZ→BCFS) или .gpif."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("Content/score.gpif").decode("utf-8", "ignore")
    else:
        with open(path, "rb") as fh:
            data = fh.read()
        if data.startswith(b"BCFZ"):
            data = _decompress_bcfz(data)
        if data.startswith(b"BCFS"):
            data = _extract_gpif_from_bcfs(data)
        xml = data.decode("utf-8", "ignore")
    return ET.fromstring(_strip_ns(xml))


class GpifFixtureTests(unittest.TestCase):
    """Реальные .gp (GP7) и .gpx (GP6): струны и высоты совпадают с данными файла."""

    FIXTURES = (".gp", ".gpx")

    def _tracks(self, path):
        """[(RawTrack, [(внутренняя струна, лад, Midi из файла), ...]), ...]."""
        root = _gpif_root(path)
        bars = _xml_by_id(_find_xml_section(root, "Bars"), "Bar")
        voices = _xml_by_id(_find_xml_section(root, "Voices"), "Voice")
        beats = _xml_by_id(_find_xml_section(root, "Beats"), "Beat")
        notes = _xml_by_id(_find_xml_section(root, "Notes"), "Note")
        tracks_el = _xml_kids(_find_xml_section(root, "Tracks"), "Track")
        master_bars = _xml_kids(_find_xml_section(root, "MasterBars"), "MasterBar")
        raw = load_raw_score(path)

        out = []
        for t_idx, tr_el in enumerate(tracks_el):
            tuning = _gpif_track_tuning(tr_el) or list(STANDARD_TUNING)
            n_str = len(tuning)
            seq = []
            for mb in master_bars:
                bar_ids = _xml_ids_from(_xml_first(mb, "Bars"), "Bar")
                if t_idx >= len(bar_ids):
                    continue
                bar = bars.get(bar_ids[t_idx])
                if bar is None:
                    continue
                for vid in _xml_ids_from(_xml_first(bar, "Voices"), "Voice"):
                    voice = voices.get(vid)
                    if voice is None:
                        continue
                    for bid in _xml_ids_from(_xml_first(voice, "Beats"), "Beat"):
                        beat_el = beats.get(bid)
                        if beat_el is None:
                            continue
                        for nid in _xml_ids_from(_xml_first(beat_el, "Notes"), "Note"):
                            n_el = notes.get(nid)
                            if n_el is None:
                                continue
                            props = _xml_first(n_el, "Properties")
                            s_txt = _xml_note_val(n_el, props, "String")
                            f_txt = _xml_note_val(n_el, props, "Fret")
                            m_txt = _xml_note_val(n_el, props, "Midi")
                            if s_txt is None or f_txt is None:
                                continue
                            s_i = int(float(s_txt))
                            f_i = int(float(f_txt))
                            seq.append((n_str - s_i, f_i, int(float(m_txt)) if m_txt else None))
            out.append((raw.tracks[t_idx], seq))
        return out

    def test_fixture_strings_and_pitches_match_file(self):
        checked = 0
        for ext in self.FIXTURES:
            path = _fixture(ext)
            if not path:
                continue
            for raw_tr, seq in self._tracks(path):
                if raw_tr.instrument_role == "drums":
                    continue
                with self.subTest(file=os.path.basename(path), track=raw_tr.name):
                    app_pairs = [
                        (int(n.string), int(n.fret))
                        for m in raw_tr.measures_beats
                        for b in m
                        for n in b.notes
                    ]
                    self.assertEqual(app_pairs, [(s, f) for s, f, _m in seq])
                    tuning = list(raw_tr.tuning)
                    for st, fr, midi in seq:
                        if midi is not None:
                            self.assertEqual(tuning[st - 1] + fr, midi)
                    checked += 1
        if checked == 0:
            self.skipTest("нет GPIF-фикстур в tests/fixtures/")

    def test_ariya_gp_tunings(self):
        path = _fixture_named("ariya", ".gp")
        if not path:
            self.skipTest("нет фикстуры ariya .gp")
        song = open_gp_file(path, sample_rate=48000).get_song()
        by_role = [(t.instrument_role, t.tuning) for t in song.tracks]
        self.assertIn(("bass", (43, 38, 33, 28)), by_role)
        self.assertIn(("rhythm_guitar", (64, 59, 55, 50, 45, 40)), by_role)

    def test_battletoads_gpx_tunings(self):
        path = _fixture_named("battletoads", ".gpx")
        if not path:
            self.skipTest("нет фикстуры battletoads .gpx")
        song = open_gp_file(path, sample_rate=48000).get_song()
        by_role = [(t.instrument_role, t.tuning) for t in song.tracks]
        self.assertIn(("bass", (43, 38, 33, 26)), by_role)          # D-A-D-G (drop D бас)
        self.assertIn(("rhythm_guitar", (64, 59, 55, 50, 45, 38)), by_role)  # drop D гитара


class LegacyGp5MappingTests(unittest.TestCase):
    """Legacy .gp3/.gp4/.gp5/.gtp: PyGuitarPro уже даёт 1-базовую нумерацию от верхней
    струны и строй в порядке [1-я … N-я] — парсер обязан ничего не переставлять."""

    def test_gp5_standard_tuning_eaddgbe(self):
        path = _fixture(".gp5")
        if not path:
            self.skipTest("нет .gp5 фикстуры")
        raw = load_raw_score(path)
        self.assertEqual(list(raw.tracks[0].tuning), list(STANDARD_TUNING))
        self.assertEqual(list(STANDARD_TUNING), [64, 59, 55, 50, 45, 40])

    def test_gp5_notes_pass_through_without_renumbering(self):
        path = _fixture(".gp5")
        if not path:
            self.skipTest("нет .gp5 фикстуры")
        try:
            import guitarpro
        except Exception:
            self.skipTest("PyGuitarPro недоступен")
        raw = load_raw_score(path)
        gp_song = guitarpro.parse(path)
        checked = 0
        for t_idx, raw_tr in enumerate(raw.tracks):
            if raw_tr.instrument_role == "drums":
                continue
            gp_tr = gp_song.tracks[t_idx]
            gp_pairs = sorted(
                (int(n.string), int(n.value))
                for m in gp_tr.measures
                for v in m.voices
                for b in v.beats
                for n in b.notes
                if 0 <= int(n.value) <= 30
            )
            app_pairs = sorted(
                (int(n.string), int(n.fret))
                for m in raw_tr.measures_beats
                for b in m
                for n in b.notes
            )
            with self.subTest(track=raw_tr.name):
                self.assertEqual(app_pairs, gp_pairs)
            checked += 1
        if checked == 0:
            self.skipTest("в .gp5 фикстуре нет не-ударных треков")

    def test_legacy_bass_tuning_from_file(self):
        path = _fixture(".gp4") or _fixture(".gp3")
        if not path:
            self.skipTest("нет legacy фикстуры")
        raw = load_raw_score(path)
        bass = [t for t in raw.tracks if t.instrument_role == "bass"]
        if not bass:
            self.skipTest("в legacy фикстуре нет баса")
        self.assertEqual(len(bass[0].tuning), 4)
        self.assertEqual(list(bass[0].tuning), [43, 38, 33, 28], "бас E-A-D-G сверху вниз")


class TuningToMidiTests(unittest.TestCase):
    """note_to_midi: реальный строй трека важнее роли инструмента."""

    def _track(self, role: str, tuning=()) -> Track:
        return Track(
            index=0,
            name="T",
            instrument_role=role,
            program=25,
            channel_hint=0,
            tuning=tuple(tuning),
        )

    def test_cm_chord_standard_tuning(self):
        track = self._track("rhythm_guitar", (64, 59, 55, 50, 45, 40))
        got = {
            (st, fr): note_to_midi(track, Note(string=st, fret=fr, start_sample=0, duration_sample=1))
            for st, fr in ((5, 3), (4, 5), (3, 5), (2, 4))
        }
        self.assertEqual(got, {(5, 3): 48, (4, 5): 55, (3, 5): 60, (2, 4): 63})
        self.assertEqual(
            [_note_name_with_octave(v) for v in got.values()],
            ["C3", "G3", "C4", "D#4"],
        )

    def test_bass_six_string_tuning_from_file(self):
        # Строй из реального таба «Я объявляю свой дом»: C-G-D-A-E-B (сверху вниз)
        track = self._track("bass", (48, 43, 38, 33, 28, 23))
        self.assertEqual(note_to_midi(track, Note(string=4, fret=3, start_sample=0, duration_sample=1)), 36)
        self.assertEqual(note_to_midi(track, Note(string=2, fret=0, start_sample=0, duration_sample=1)), 43)
        self.assertEqual(note_to_midi(track, Note(string=1, fret=0, start_sample=0, duration_sample=1)), 48)

    def test_empty_tuning_falls_back_to_role_defaults(self):
        bass = self._track("bass", ())
        guitar = self._track("rhythm_guitar", ())
        self.assertEqual(note_to_midi(bass, Note(string=2, fret=0, start_sample=0, duration_sample=1)), 38)
        self.assertEqual(note_to_midi(guitar, Note(string=5, fret=3, start_sample=0, duration_sample=1)), 48)

    def test_drums_unchanged(self):
        drums = self._track("drums", ())
        self.assertEqual(note_to_midi(drums, Note(string=1, fret=36, start_sample=0, duration_sample=1)), 36)
        self.assertEqual(note_to_midi(drums, Note(string=1, fret=0, start_sample=0, duration_sample=1)), 36)


if __name__ == "__main__":
    unittest.main()
