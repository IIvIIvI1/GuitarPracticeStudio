import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.perf_meter import PerfMeter


class PerfMeterTests(unittest.TestCase):
    def _read_lines(self, path):
        with open(path, "r", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh.read().splitlines() if line.strip()]

    def test_window_writes_schema_and_fps(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "perf_log.jsonl")
            pm = PerfMeter(path, window_sec=1.0)
            pm.begin(0.0)
            for i in range(1, 61):  # 60 тиков за 1.0 секунду
                pm.tick(i / 60.0, (0, 0.0, 0.0))
            recs = self._read_lines(path)
            self.assertEqual(len(recs), 1)
            rec = recs[0]
            self.assertEqual(rec["schema_version"], 1)
            self.assertEqual(rec["frames"], 60)
            self.assertAlmostEqual(rec["ui_fps"], 60.0, delta=0.5)
            self.assertEqual(rec["fb_paint_frames"], 0)

    def test_paint_stats_aggregated(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "perf_log.jsonl")
            pm = PerfMeter(path, window_sec=1.0)
            pm.begin(0.0)
            pm.tick(0.2, (2, 6.0, 4.5))
            pm.tick(0.4, (2, 4.0, 2.5))
            pm.tick(1.0, (0, 0.0, 0.0))
            rec = self._read_lines(path)[0]
            self.assertEqual(rec["fb_paint_frames"], 4)
            self.assertAlmostEqual(rec["fb_paint_avg_ms"], 2.5, places=3)
            self.assertAlmostEqual(rec["fb_paint_max_ms"], 4.5, places=3)

    def test_idle_closes_window_without_record(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "perf_log.jsonl")
            pm = PerfMeter(path, window_sec=1.0)
            pm.begin(0.0)
            pm.tick(0.5, (1, 1.0, 1.0))
            pm.idle()
            pm.tick(2.0, (1, 1.0, 1.0))  # окно закрыто → записи быть не должно
            self.assertFalse(os.path.exists(path))

    def test_rotation_keeps_last_lines(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "perf_log.jsonl")
            pm = PerfMeter(path, window_sec=1.0)
            pm.MAX_LOG_BYTES = 400
            pm.KEEP_LINES = 5
            with open(path, "w", encoding="utf-8") as fh:
                for i in range(50):
                    fh.write(json.dumps({"schema_version": 1, "n": i}) + "\n")
            pm._rotate_if_needed()
            recs = self._read_lines(path)
            self.assertEqual(len(recs), 5)
            self.assertEqual(recs[-1]["n"], 49)


if __name__ == "__main__":
    unittest.main()
