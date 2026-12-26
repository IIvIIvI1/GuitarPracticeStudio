"""C3: ПОПРАВКА 2 — транспонирование только над аудио-буферами.

Проверяется: объект Song (ноты, такты, секции, темпы) после pitch_shift не
меняется; в core/pitch_shift.py нет API, меняющего Song; ударные треки
(drums) не транспонируются.
"""

import copy
import os
import re
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Beat, Measure, Note, SectionMark, Song, Track
from core.pitch_shift import effective_pitch_for_role, pitch_shift

SR = 48000


def _sine(seconds=0.5, freq=440.0, sr=SR):
    t = np.arange(int(sr * seconds), dtype=np.float64) / float(sr)
    mono = (0.4 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    return np.column_stack([mono, mono])


def _song():
    beat = Beat(
        start_sample=0,
        duration_sample=SR // 2,
        notes=[Note(string=0, fret=5, start_sample=0, duration_sample=SR // 2)],
    )
    measure = Measure(
        index=0,
        time_sig=(4, 4),
        start_sample=0,
        duration_sample=SR * 2,
        tempo_bpm=120.0,
        beats=[beat],
    )
    guitar = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures=[measure],
    )
    drums = Track(
        index=1,
        name="Drums",
        instrument_role="drums",
        program=0,
        channel_hint=9,
        measures=[copy.deepcopy(measure)],
    )
    song = Song(
        title="Test",
        artist="GPS",
        sample_rate=SR,
        tracks=[guitar, drums],
        is_expanded=True,
        sections=[SectionMark(measure_index=0, title="Intro", start_sample=0)],
    )
    return song


def _snapshot(song: Song) -> dict:
    return {
        "title": song.title,
        "tracks": [
            (
                tr.index,
                tr.name,
                tr.instrument_role,
                tr.program,
                tr.volume,
                tr.is_muted,
                [
                    (
                        m.index,
                        tuple(m.time_sig),
                        m.start_sample,
                        m.duration_sample,
                        m.tempo_bpm,
                        [
                            (
                                b.start_sample,
                                b.duration_sample,
                                [(n.string, n.fret, n.start_sample, n.duration_sample, n.velocity) for n in b.notes],
                            )
                            for b in m.beats
                        ],
                    )
                    for m in tr.measures
                ],
            )
            for tr in song.tracks
        ],
        "sections": [(s.measure_index, s.title, s.letter, s.start_sample) for s in song.sections],
    }


class PitchAudioOnlyTests(unittest.TestCase):
    def test_song_not_mutated(self):
        song = _song()
        before = _snapshot(song)
        buffer = _sine(0.5)
        for semitones in (-6, -2, 0, 2, 6):
            out, _status = pitch_shift(buffer, semitones, SR)
            self.assertGreater(out.shape[0], 0)
        self.assertEqual(before, _snapshot(song), "Song не должен меняться")
        self.assertEqual(song.tracks[0].measures[0].beats[0].notes[0].fret, 5)

    def test_no_song_mutating_api(self):
        with open(os.path.join(ROOT, "core", "pitch_shift.py"), "r", encoding="utf-8") as f:
            source = f.read()
        self.assertIsNone(re.search(r"^\s*(import|from)\s+core\.models", source, re.MULTILINE))
        self.assertNotIn("midi_number", source)
        self.assertNotIn("def pitch_shift_synth_notes", source)
        # ни одна функция модуля не принимает Song/notes в качестве аргумента
        self.assertIsNone(re.search(r"def\s+\w+\s*\([^)]*\bsong\b", source, re.S))
        self.assertIsNone(re.search(r"def\s+\w+\s*\([^)]*\bnotes?\b", source, re.S))

    def test_percussion_track_not_transposed(self):
        self.assertEqual(effective_pitch_for_role("drums", 4), 0)
        self.assertEqual(effective_pitch_for_role("Drums", -6), 0)
        self.assertEqual(effective_pitch_for_role("guitar", 4), 4)
        self.assertEqual(effective_pitch_for_role("guitar", 12), 6)
        self.assertEqual(effective_pitch_for_role("bass", -12), -6)

    def test_pitch_applied_to_audio_buffers_only(self):
        song = _song()
        before = _snapshot(song)
        track = song.tracks[0]
        roles = [tr.instrument_role for tr in song.tracks]
        pitches = [effective_pitch_for_role(r, 3) for r in roles]
        self.assertEqual(pitches, [3, 0])
        buffer = _sine(0.5)
        out, status = pitch_shift(buffer, pitches[0], SR)
        self.assertTrue(status.startswith("resample"))
        self.assertEqual(out.shape[0], buffer.shape[0])
        self.assertEqual(before, _snapshot(song))
        self.assertEqual(track.measures[0].beats[0].notes[0].string, 0)


if __name__ == "__main__":
    unittest.main()
