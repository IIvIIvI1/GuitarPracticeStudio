import os
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import time_stretch
from core.models import Song
from core.transport import BuildState, Transport


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    def __init__(self):
        self.calls = []

    def set_prepared_audio(self, **kwargs):
        self.calls.append(kwargs)


class C0PrerequisiteTests(unittest.TestCase):
    def test_max_stretch_seconds_is_30(self):
        self.assertEqual(time_stretch.MAX_STRETCH_SECONDS, 30.0)

    def test_build_gen_proxies_to_synth_gen(self):
        tr = Transport(_FakeHandle(Song(is_expanded=True)), None, None)
        self.assertEqual(tr._synth_gen, 0)
        tr._build_gen += 1
        self.assertEqual(tr._synth_gen, 1)
        tr._synth_gen = 5
        self.assertEqual(tr._build_gen, 5)
        tr._build_gen = 7
        self.assertEqual(tr._synth_gen, 7)

    def test_mp3_gen_is_independent(self):
        tr = Transport(_FakeHandle(Song(is_expanded=True)), None, None)
        tr._build_gen += 1
        self.assertEqual(tr._mp3_gen, 0, "генерация synth не должна трогать mp3")
        tr._mp3_gen += 1
        self.assertEqual(tr._synth_gen, 1, "генерация mp3 не должна трогать synth")
        self.assertIsNone(tr._mp3_buf)

    def test_build_state_enum_values(self):
        self.assertEqual(
            [state.name for state in BuildState],
            ["IDLE", "BUILDING", "READY", "CANCELLED"],
        )
        tr = Transport(_FakeHandle(Song(is_expanded=True)), None, None)
        self.assertIs(tr.build_state, BuildState.IDLE)

    def test_release_buffers_frees_track_buffers(self):
        tr = Transport(_FakeHandle(Song(is_expanded=True)), None, None)
        tr._track_buffers_1x = [np.full((100, 2), 0.1, dtype=np.float32)]
        tr._stretch_cache[(0, 0, 100, 1.0)] = np.zeros((100, 2), dtype=np.float32)
        tr._tracks_ready = True
        tr._mp3_buf = np.zeros((10, 2), dtype=np.float32)
        tr._is_rebuilding_buffer = True
        tr._rebuild_pending = True
        gen_before = tr._build_gen
        mp3_before = tr._mp3_gen
        tr.release_buffers()
        self.assertEqual(tr._track_buffers_1x, [])
        self.assertEqual(tr._stretch_cache, {})
        self.assertFalse(tr._tracks_ready)
        self.assertIsNone(tr._mp3_buf)
        self.assertFalse(tr._is_rebuilding_buffer)
        self.assertFalse(tr._rebuild_pending)
        self.assertEqual(tr._build_gen, gen_before + 1)
        self.assertEqual(tr._mp3_gen, mp3_before + 1)
        self.assertIs(tr.build_state, BuildState.CANCELLED)

    def test_release_buffers_without_audio_does_not_raise(self):
        tr = Transport(_FakeHandle(Song(is_expanded=True)), None, None)
        tr.release_buffers()
        self.assertEqual(tr._track_buffers_1x, [])
        self.assertEqual(tr._synth_gen, 1)
        self.assertEqual(tr._mp3_gen, 1)

    def test_release_buffers_resets_audio_out(self):
        audio = _FakeAudio()
        tr = Transport(_FakeHandle(Song(is_expanded=True)), audio, None)
        tr._track_buffers_1x = [np.full((50, 2), 0.2, dtype=np.float32)]
        tr.release_buffers()
        self.assertEqual(len(audio.calls), 1)
        call = audio.calls[0]
        self.assertEqual(call["track_bufs"], [])
        self.assertEqual(call["track_gains"], [])
        self.assertEqual(call["preroll_buf"].shape, (0, 2))
        self.assertIsNone(call["metro_buf"])
        self.assertFalse(call["is_loop"])


if __name__ == "__main__":
    unittest.main()