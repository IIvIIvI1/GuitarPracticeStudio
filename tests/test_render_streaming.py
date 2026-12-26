import os
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Beat, Measure, Note, Song, Track
from core.synth_engine import SynthEngine


def _make_song(total=12000, roles=("guitar", "bass", "drums")):
    beat_len = total // 4
    tracks = []
    for i, role in enumerate(roles):
        beats = []
        for b in range(4):
            start = b * beat_len
            notes = [
                Note(
                    string=1,
                    fret=3 + b,
                    start_sample=start,
                    duration_sample=beat_len,
                    velocity=90,
                )
            ]
            beats.append(Beat(start_sample=start, duration_sample=beat_len, notes=notes))
        measure = Measure(
            index=0,
            time_sig=(4, 4),
            start_sample=0,
            duration_sample=total,
            tempo_bpm=120.0,
            beats=beats,
        )
        tracks.append(
            Track(
                index=i,
                name="Track %d" % i,
                instrument_role=role,
                program=25 + i,
                channel_hint=i,
                volume=1.0,
                measures=[measure],
            )
        )
    return Song(
        title="Streaming",
        artist="Test",
        sample_rate=48000,
        tracks=tracks,
        is_expanded=True,
    )


def _sum_mix(buffers):
    total = max((buf.shape[0] for buf in buffers.values()), default=0)
    mix = np.zeros((total, 2), dtype=np.float32)
    for key in sorted(buffers.keys()):
        buf = buffers[key]
        take = min(total, buf.shape[0])
        mix[:take] += buf[:take]
    return mix


class RenderStreamingTests(unittest.TestCase):
    def test_streaming_equals_1x_bitwise(self):
        song = _make_song()
        eng_1x = SynthEngine(user_bank_path=None)
        ref = eng_1x.render_all_tracks_1x(song, master_gain=0.85)
        collected = {}
        eng_stream = SynthEngine(user_bank_path=None)
        eng_stream.render_all_tracks_streaming(
            song, master_gain=0.85, on_track=lambda idx, buf: collected.__setitem__(idx, buf)
        )
        self.assertEqual(sorted(ref.keys()), sorted(collected.keys()))
        for key in sorted(ref.keys()):
            self.assertEqual(ref[key].shape, collected[key].shape)
            self.assertEqual(ref[key].dtype, collected[key].dtype)
            self.assertTrue(
                np.array_equal(ref[key], collected[key]),
                "трек %d: streaming и 1x должны совпадать бит-в-бит" % key,
            )
        sum_ref = _sum_mix(ref)
        sum_stream = _sum_mix(collected)
        self.assertTrue(
            np.array_equal(sum_ref, sum_stream),
            "сумма микса streaming и 1x должна совпадать бит-в-бит",
        )
        self.assertGreater(float(np.abs(sum_ref).max()), 0.0, "микс не должен быть тишиной")

    def test_streaming_callback_per_track_and_order(self):
        song = _make_song()
        eng = SynthEngine(user_bank_path=None)
        calls = []

        def _on_track(idx, buf):
            calls.append((idx, buf.shape[0], buf.dtype))

        eng.render_all_tracks_streaming(song, master_gain=0.85, on_track=_on_track)
        self.assertEqual([c[0] for c in calls], [0, 1, 2], "порядок треков — как в song.tracks")
        total = song.total_samples()
        for _idx, length, dtype in calls:
            self.assertEqual(length, total)
            self.assertEqual(dtype, np.float32)
        # on_track=None — допустимый вариант (просто рендер без сбора)
        eng.render_all_tracks_streaming(song, master_gain=0.85, on_track=None)

    def test_streaming_applies_master_gain(self):
        song = _make_song()
        eng = SynthEngine(user_bank_path=None)
        eng.auto_balance = False
        full = {}
        half = {}
        eng.render_all_tracks_streaming(
            song, master_gain=1.0, on_track=lambda i, b: full.__setitem__(i, b)
        )
        eng.render_all_tracks_streaming(
            song, master_gain=0.5, on_track=lambda i, b: half.__setitem__(i, b)
        )
        for key in sorted(full.keys()):
            self.assertTrue(
                np.allclose(half[key], full[key] * np.float32(0.5), atol=1e-6),
                "master_gain должен применяться к каждому треку",
            )

    def test_streaming_empty_song_no_callbacks(self):
        eng = SynthEngine(user_bank_path=None)
        calls = []
        empty = Song(is_expanded=True, tracks=[])
        eng.render_all_tracks_streaming(empty, on_track=lambda i, b: calls.append(i))
        self.assertEqual(calls, [])
        self.assertEqual(eng.render_all_tracks_1x(empty), {})
        no_measures = Song(
            is_expanded=True,
            tracks=[
                Track(
                    index=0,
                    name="Empty",
                    instrument_role="guitar",
                    program=25,
                    channel_hint=0,
                    measures=[],
                )
            ],
        )
        self.assertEqual(eng.render_all_tracks_1x(no_measures), {})

    def test_render_1x_returns_dict_compatible(self):
        song = _make_song()
        eng = SynthEngine(user_bank_path=None)
        result = eng.render_all_tracks_1x(song, master_gain=0.85)
        self.assertIsInstance(result, dict)
        self.assertEqual(sorted(result.keys()), [0, 1, 2])
        for buf in result.values():
            self.assertEqual(buf.dtype, np.float32)
            self.assertEqual(buf.shape, (song.total_samples(), 2))


if __name__ == "__main__":
    unittest.main()