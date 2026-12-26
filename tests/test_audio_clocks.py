import os
import sys
import unittest
from dataclasses import FrozenInstanceError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.audio_clocks import (
    AudioClocks,
    OffsetConfig,
    SYNC_OFFSET_MAX_MS,
    SYNC_OFFSET_MIN_MS,
    ms_to_samples,
    samples_to_ms,
)


class OffsetConfigTests(unittest.TestCase):
    def test_offset_config_clamps_sync_offset(self):
        self.assertEqual(OffsetConfig(sync_offset_ms=-300).sync_offset_ms, SYNC_OFFSET_MIN_MS)
        self.assertEqual(OffsetConfig(sync_offset_ms=300).sync_offset_ms, SYNC_OFFSET_MAX_MS)
        self.assertEqual(OffsetConfig(sync_offset_ms=-999).sync_offset_ms, SYNC_OFFSET_MIN_MS)
        self.assertEqual(OffsetConfig(sync_offset_ms=999).sync_offset_ms, SYNC_OFFSET_MAX_MS)
        cfg = OffsetConfig()
        cfg.sync_offset_ms = 5000
        self.assertEqual(cfg.sync_offset_ms, SYNC_OFFSET_MAX_MS)
        cfg.sync_offset_ms = -5000
        self.assertEqual(cfg.sync_offset_ms, SYNC_OFFSET_MIN_MS)
        with self.assertRaises(AttributeError):
            cfg.unknown_field = 1

    def test_offset_config_allows_any_mp3_offset(self):
        for value in (-123456, -150, 0, 4321, 987654):
            self.assertEqual(OffsetConfig(mp3_offset_ms=value).mp3_offset_ms, value)
        cfg = OffsetConfig()
        cfg.mp3_offset_ms = -987654
        self.assertEqual(cfg.mp3_offset_ms, -987654)

    def test_offsets_are_independent(self):
        cfg = OffsetConfig(sync_offset_ms=100, mp3_offset_ms=-150, input_offset_ms=35)
        self.assertEqual(cfg.sync_offset_samples(48000), 4800)
        self.assertEqual(cfg.mp3_offset_samples(48000), -7200)
        self.assertEqual(cfg.input_offset_samples(48000), 1680)
        cfg.mp3_offset_ms = 9000
        cfg.input_offset_ms = -40
        self.assertEqual(cfg.sync_offset_ms, 100)
        self.assertEqual(cfg.sync_offset_samples(48000), 4800)
        self.assertEqual(cfg.mp3_offset_samples(48000), 9000 * 48)

    def test_input_offset_samples(self):
        cfg = OffsetConfig(input_offset_ms=25)
        self.assertEqual(cfg.input_offset_samples(44100), int(round(25 * 44100 / 1000.0)))
        self.assertEqual(cfg.sync_offset_samples(44100), 0)
        self.assertEqual(cfg.mp3_offset_samples(44100), 0)

    def test_ms_samples_conversion(self):
        self.assertEqual(ms_to_samples(1000, 48000), 48000)
        self.assertEqual(ms_to_samples(-150, 48000), -7200)
        self.assertEqual(ms_to_samples(0, 48000), 0)
        self.assertAlmostEqual(samples_to_ms(48000, 48000), 1000.0, places=6)
        self.assertLess(abs(samples_to_ms(ms_to_samples(37, 44100), 44100) - 37.0), 0.02)
        with self.assertRaises(ValueError):
            ms_to_samples(10, 0)
        with self.assertRaises(ValueError):
            samples_to_ms(10, -1)

    def test_offset_config_dict_roundtrip(self):
        cfg = OffsetConfig(sync_offset_ms=-120, mp3_offset_ms=250, input_offset_ms=-33)
        data = cfg.to_dict()
        self.assertEqual(set(data.keys()), {"sync_offset_ms", "mp3_offset_ms", "input_offset_ms"})
        self.assertEqual(OffsetConfig.from_dict(data), cfg)
        self.assertEqual(OffsetConfig.from_dict(None), OffsetConfig())
        self.assertEqual(OffsetConfig.from_dict({"sync_offset_ms": 9999}).sync_offset_ms, SYNC_OFFSET_MAX_MS)


class AudioClocksTests(unittest.TestCase):
    def test_audio_clocks_immutable(self):
        clocks = AudioClocks(
            audible_sample=48000,
            visual_sample=48000,
            mp3_sample=0,
            in_preroll=False,
            completed_loops=2,
            mp3_available=True,
        )
        with self.assertRaises(FrozenInstanceError):
            clocks.audible_sample = 0
        self.assertEqual(clocks.completed_loops, 2)
        self.assertTrue(clocks.mp3_available)
        self.assertFalse(clocks.in_preroll)
        self.assertEqual(AudioClocks(), AudioClocks(0, 0, 0, False, 0, False))

    def test_audible_and_visual_seconds(self):
        clocks = AudioClocks(
            audible_sample=96000,
            visual_sample=48000,
            mp3_sample=24000,
            in_preroll=False,
            completed_loops=0,
            mp3_available=True,
        )
        self.assertAlmostEqual(clocks.audible_seconds(), 2.0, places=6)
        self.assertAlmostEqual(clocks.visual_seconds(), 1.0, places=6)
        self.assertAlmostEqual(clocks.audible_seconds(44100), 96000 / 44100.0, places=6)
        self.assertAlmostEqual(clocks.visual_seconds(24000), 2.0, places=6)
        with self.assertRaises(ValueError):
            clocks.audible_seconds(0)
        with self.assertRaises(ValueError):
            clocks.visual_seconds(-48000)


if __name__ == "__main__":
    unittest.main()