import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from storage.app_storage import AppStorage


class SettingsMigrationTests(unittest.TestCase):
    """B5.0: 4 кейса миграции storage/settings.json (schema_version = 1)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gps_settings_")
        self.storage = AppStorage(self.temp_dir)
        self.settings_path = os.path.join(self.temp_dir, "settings.json")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_empty_file(self):
        """Файла settings.json нет — миграция не требуется, предупреждений нет."""
        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")
        self.assertFalse(os.path.isfile(self.settings_path))

    def test_legacy_valid(self):
        """Старый валидный файл без schema_version: тихая миграция, offset сохранён."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"sync_offset_ms": 45, "audio": {"blocksize": 1024}}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["sync_offset_ms"], 45)
        self.assertEqual(data["audio"]["blocksize"], 1024)

    def test_out_of_range(self):
        """sync_offset_ms = 999 вне -300..+300: сброс в 0 и предупреждение."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"sync_offset_ms": 999}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "warn.sync_offset_reset")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sync_offset_ms"], 0)
        self.assertEqual(data["schema_version"], 1)

    def test_newer_version(self):
        """schema_version = 99 новее целевой: файл не перезаписывается, warn.schema_newer."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 99, "sync_offset_ms": 999}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertFalse(ok)
        self.assertEqual(warn_key, "warn.schema_newer")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["schema_version"], 99)
        self.assertEqual(data["sync_offset_ms"], 999)

    def test_count_in_defaults_when_keys_missing(self):
        """B5.4: старый settings.json без ключей отсчёта → дефолты 1 такт / клики / 1-й круг."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "sync_offset_ms": 12}, f)

        cfg = self.storage.load_count_in_settings()

        self.assertEqual(
            cfg,
            {"count_in_bars": 1, "count_in_mode": "clicks", "count_in_loop_mode": "first"},
        )

    def test_count_in_save_roundtrip_keeps_other_keys(self):
        """B5.4: сохранение отсчёта не затирает sync_offset_ms/schema_version и нормализует мусор."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "sync_offset_ms": 33, "tabs_dir": ""}, f)

        self.storage.save_count_in_settings(4, "preroll", "every")
        self.assertEqual(
            self.storage.load_count_in_settings(),
            {"count_in_bars": 4, "count_in_mode": "preroll", "count_in_loop_mode": "every"},
        )
        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sync_offset_ms"], 33)
        self.assertEqual(data["schema_version"], 1)

        self.storage.save_count_in_settings(3, "xxx", "yyy")
        cfg = self.storage.load_count_in_settings()
        self.assertEqual(cfg["count_in_bars"], 2)
        self.assertEqual(cfg["count_in_mode"], "clicks")
        self.assertEqual(cfg["count_in_loop_mode"], "first")


if __name__ == "__main__":
    unittest.main()
