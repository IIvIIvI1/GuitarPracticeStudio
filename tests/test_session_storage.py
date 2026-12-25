import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import PracticeSession, StumbleMark
from storage.app_storage import AppStorage


class SessionStorageTests(unittest.TestCase):
    """save_practice_session реально пишет JSON в storage/sessions и возвращает путь."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gps_sessions_")
        self.storage = AppStorage(self.temp_dir)

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_save_practice_session_writes_json(self):
        session = PracticeSession(
            started_at=datetime(2026, 12, 25, 21, 0, 0),
            song_ref="demo.gp5",
            loops_run=3,
            stumble_marks=[StumbleMark(sample_pos=48000, measure_index=2, reason="early_stop")],
        )

        out_path = self.storage.save_practice_session(session)

        self.assertIsNotNone(out_path, "сохранённая сессия должна вернуть путь к файлу")
        self.assertTrue(os.path.isfile(out_path), "файл сессии должен существовать на диске")
        self.assertRegex(
            os.path.basename(out_path),
            r"^session_\d{8}_\d{6}_\d{6}\.json$",
            "имя файла должно содержать микросекунды (защита от перезаписи в одну секунду)",
        )
        self.assertEqual(
            os.path.dirname(os.path.abspath(out_path)),
            os.path.abspath(self.storage.sessions_dir),
            "файл сессии должен лежать в storage/sessions/",
        )

        with open(out_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.assertEqual(data["song_ref"], "demo.gp5")
        self.assertEqual(data["loops_run"], 3)
        self.assertEqual(data["started_at"], session.started_at.isoformat())
        self.assertEqual(len(data["stumble_marks"]), 1)
        self.assertEqual(data["stumble_marks"][0]["reason"], "early_stop")
        self.assertEqual(data["stumble_marks"][0]["measure_index"], 2)
        self.assertEqual(data["stumble_marks"][0]["sample_pos"], 48000)
        self.assertIn("saved_at", data)

        # Пустая сессия (нет кругов и нет срывов) не создаёт файл
        empty = PracticeSession(started_at=datetime(2026, 12, 25, 21, 0, 0), song_ref="demo.gp5")
        self.assertIsNone(self.storage.save_practice_session(empty))

    def test_two_saves_in_a_row_write_two_files(self):
        """Два сохранения подряд (в пределах одной секунды) создают два разных файла."""
        session = PracticeSession(
            started_at=datetime(2026, 12, 25, 21, 0, 0),
            song_ref="demo.gp5",
            loops_run=2,
        )
        first = self.storage.save_practice_session(session)
        second = self.storage.save_practice_session(session)

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertNotEqual(
            os.path.abspath(first),
            os.path.abspath(second),
            "второе сохранение не должно перезатирать первое (нужны микросекунды в имени)",
        )
        self.assertTrue(os.path.isfile(first) and os.path.isfile(second))


if __name__ == "__main__":
    unittest.main()
