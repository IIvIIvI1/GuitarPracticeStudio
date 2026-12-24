import os
import sys
import tempfile
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.builtin_demos import create_builtin_demo_handle
from core.gp_importer import open_gp_file
from core.time_stretch import stretch_wsola
from storage.app_storage import AppStorage
from ui.song_adapter import track_to_view_segments


class SmokeTests(unittest.TestCase):
    def test_demo_chromatic_splits_into_notes(self):
        handle = create_builtin_demo_handle("chromatic_1234", sample_rate=48000)
        song = handle.get_song()
        self.assertTrue(song.tracks, "demo has no tracks")
        tr = song.tracks[0]
        segs, beats, samples = track_to_view_segments(song, tr)
        nonempty = [s for s in segs if s.get("pos")]
        self.assertGreaterEqual(len(nonempty), 4, "chromatic demo should have at least 4 note segments")

    def test_wsola_preserves_pitch_and_length(self):
        sr = 48000
        n = sr * 2
        t = np.arange(n, dtype=np.float32) / sr
        mono = (0.5 * np.sin(2.0 * np.pi * 440.0 * t)).astype(np.float32)
        stereo = np.stack([mono, mono], axis=1)

        out, eng, err = stretch_wsola(stereo, 0.5, sr)
        self.assertEqual(eng, "wsola", f"expected wsola, got {eng}, err={err}")
        self.assertEqual(err, "")
        self.assertEqual(out.shape[0], n * 2, "length must be exactly n / 0.5")

        x = out[:, 0] - out[:, 0].mean()
        zc = np.where(np.diff(np.signbit(x)))[0]
        self.assertGreater(len(zc), 10)
        freq = (len(zc) - 1) / 2.0 / ((zc[-1] - zc[0]) / sr)
        self.assertAlmostEqual(freq, 440.0, delta=15.0)

    def test_app_storage_tab_edits_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            st = AppStorage(td)
            edits = [{"track": 0, "measure": 1, "beat": 2, "note": 0, "string": 2, "fret": 3}]
            st.save_tab_edits("dummy.gp", edits)
            loaded = st.load_tab_edits("dummy.gp")
            self.assertEqual(loaded, edits)

    def test_drums_any_fixture_has_notes(self):
        """
        Требуем, чтобы хотя бы в одном файле фикстуры был drum-трек с нотами.
        Для файлов, где drums пуст, — печатаем предупреждение, но не падаем
        (такие файлы бывают: автор оставил пустой трек Drums).
        """
        fixtures_dir = os.path.join(ROOT, "tests", "fixtures")
        if not os.path.isdir(fixtures_dir):
            self.skipTest("нет папки tests/fixtures/")

        files = sorted(
            name for name in os.listdir(fixtures_dir)
            if name.lower().endswith((".gp3", ".gp4", ".gp5", ".gpx", ".gp", ".gtp"))
        )
        if not files:
            self.skipTest("в tests/fixtures/ нет табов")

        any_drum_notes = False
        empty_drum_files = []
        drum_files = []

        for name in files:
            path = os.path.join(fixtures_dir, name)
            handle = open_gp_file(path, sample_rate=48000)
            song = handle.get_song()
            drums = [tr for tr in song.tracks if tr.instrument_role == "drums"]
            if not drums:
                continue
            drum_files.append(name)
            notes = sum(
                len(b.notes)
                for tr in drums
                for m in tr.measures
                for b in m.beats
            )
            if notes > 0:
                any_drum_notes = True
            else:
                empty_drum_files.append(name)

        print(f"\n  Файлы с drum-треком: {drum_files}")
        if empty_drum_files:
            print(f"  Файлы, где drum-трек пуст (это нормально для некоторых фикстур): {empty_drum_files}")

        self.assertTrue(
            any_drum_notes,
            "ни в одном файле нет нот в drum-треке — проверьте парсер percussion или фикстуры",
        )

if __name__ == "__main__":
    unittest.main()