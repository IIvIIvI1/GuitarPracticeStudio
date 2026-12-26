import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.gp_importer import PPQ, RawBeat, RawMeasureHeader, RawNote, RawScore, RawTrack, build_song
from core.models import Note, Song, Technique
from core.sync_map import compute_timeline_sha256


def _beats(num, den):
    measure_ticks = int(round(PPQ * 4.0 * (float(num) / float(max(1, den)))))
    beat_ticks = max(1, measure_ticks // max(1, num))
    return [
        RawBeat(
            offset_ticks=i * beat_ticks,
            duration_ticks=beat_ticks,
            notes=[RawNote(string=1, fret=3), RawNote(string=2, fret=2)],
        )
        for i in range(num)
    ]


def _make_song(timeline, sample_rate=48000):
    headers = [
        RawMeasureHeader(index=i, time_sig=(num, den), tempo_bpm=bpm)
        for i, (num, den, bpm) in enumerate(timeline)
    ]
    measures_beats = [_beats(num, den) for (num, den, _bpm) in timeline]
    track = RawTrack(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures_beats=measures_beats,
    )
    raw = RawScore(title="Timeline", artist="Test", initial_tempo=timeline[0][2], headers=headers, tracks=[track])
    return build_song(raw, sample_rate)


class TimelineSha256Tests(unittest.TestCase):
    def test_same_timeline_same_hash(self):
        a = _make_song([(4, 4, 120.0), (4, 4, 120.0), (3, 4, 90.0)])
        b = _make_song([(4, 4, 120.0), (4, 4, 120.0), (3, 4, 90.0)])
        self.assertEqual(compute_timeline_sha256(a), compute_timeline_sha256(b))

    def test_different_tempo_different_hash(self):
        a = _make_song([(4, 4, 120.0), (4, 4, 120.0)])
        b = _make_song([(4, 4, 100.0), (4, 4, 120.0)])
        self.assertNotEqual(compute_timeline_sha256(a), compute_timeline_sha256(b))

    def test_note_edit_same_hash(self):
        a = _make_song([(4, 4, 120.0), (4, 4, 120.0)])
        b = _make_song([(4, 4, 120.0), (4, 4, 120.0)])
        self.assertEqual(compute_timeline_sha256(a), compute_timeline_sha256(b))
        for tr in b.tracks:
            for m in tr.measures:
                for beat in m.beats:
                    for note in beat.notes:
                        note.fret = (int(note.fret) + 5) % 12
                        note.string = 3
                        note.technique = Technique.HAMMER_ON
        b.tracks[0].measures[0].beats[0].notes.append(
            Note(string=1, fret=0, start_sample=0, duration_sample=100)
        )
        self.assertEqual(
            compute_timeline_sha256(a),
            compute_timeline_sha256(b),
            "правки нот/ладов/техник не должны менять timeline_sha256",
        )

    def test_time_signature_change_different_hash(self):
        a = _make_song([(4, 4, 120.0)])
        b = _make_song([(3, 4, 120.0)])
        self.assertNotEqual(compute_timeline_sha256(a), compute_timeline_sha256(b))

    def test_duration_change_different_hash(self):
        a = _make_song([(4, 4, 120.0)])
        b = _make_song([(4, 4, 120.0)])
        b.tracks[0].measures[0].duration_sample += 1
        self.assertNotEqual(compute_timeline_sha256(a), compute_timeline_sha256(b))

    def test_hash_is_sha256_hex(self):
        h = compute_timeline_sha256(_make_song([(4, 4, 120.0), (6, 8, 140.0)]))
        self.assertEqual(len(h), 64)
        self.assertTrue(all(ch in "0123456789abcdef" for ch in h))

    def test_empty_song_stable(self):
        h1 = compute_timeline_sha256(Song())
        h2 = compute_timeline_sha256(Song())
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 64)
        self.assertNotEqual(h1, compute_timeline_sha256(_make_song([(4, 4, 120.0)])))


if __name__ == "__main__":
    unittest.main()