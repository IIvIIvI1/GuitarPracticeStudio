import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from storage.tab_mp3_store import CURRENT_SCHEMA_VERSION, Mp3Binding, TabMp3Store


def _binding(path="C:/music/song.mp3", offset=0, created="2025-01-15T14:30:00Z", sha=None):
    return Mp3Binding(
        mp3_path=path,
        mp3_offset_ms=offset,
        sync_map={"points": [{"tab": 0, "mp3": 0}]},
        created_at=created,
        mp3_sha256=sha,
    )


class TabMp3StoreTests(unittest.TestCase):
    def test_set_get_binding(self):
        with tempfile.TemporaryDirectory() as td:
            st = TabMp3Store(Path(td))
            self.assertIsNone(st.get_binding("src1", "tl1"))
            st.set_binding("src1", "tl1", _binding(offset=-150, sha="abc123"))
            got = st.get_binding("src1", "tl1")
            self.assertIsNotNone(got)
            self.assertEqual(got.mp3_path, "C:/music/song.mp3")
            self.assertEqual(got.mp3_offset_ms, -150)
            self.assertEqual(got.sync_map, {"points": [{"tab": 0, "mp3": 0}]})
            self.assertEqual(got.created_at, "2025-01-15T14:30:00Z")
            self.assertEqual(got.mp3_sha256, "abc123")
            self.assertIsNone(st.get_binding("src1", "other_tl"))
            self.assertIsNone(st.get_binding("other_src", "tl1"))

    def test_persists_across_instances(self):
        with tempfile.TemporaryDirectory() as td:
            st = TabMp3Store(Path(td))
            st.set_binding("src", "tl", _binding(offset=25))
            self.assertTrue(st.path.is_file())
            raw = json.loads(st.path.read_text(encoding="utf-8"))
            self.assertEqual(raw["schema_version"], CURRENT_SCHEMA_VERSION)
            self.assertEqual(raw["bindings"]["src"]["tl"]["mp3_offset_ms"], 25)
            again = TabMp3Store(Path(td))
            self.assertEqual(again.get_binding("src", "tl").mp3_offset_ms, 25)

    def test_atomic_save(self):
        with tempfile.TemporaryDirectory() as td:
            st = TabMp3Store(Path(td))
            st.set_binding("src", "tl", _binding(path="C:/first.mp3"))
            self.assertTrue(os.path.isfile(str(st.path)))
            with mock.patch("storage.tab_mp3_store.os.replace", side_effect=OSError("disk full")):
                st.set_binding("src", "tl", _binding(path="C:/second.mp3"))
            self.assertIn("не удалось сохранить", st.last_error)
            with open(str(st.path), "r", encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["bindings"]["src"]["tl"]["mp3_path"], "C:/first.mp3")
            self.assertFalse(os.path.exists(str(st.path) + ".tmp"), ".tmp должен быть убран")
            fresh = TabMp3Store(Path(td))
            self.assertEqual(fresh.get_binding("src", "tl").mp3_path, "C:/first.mp3")

    def test_migration_from_v0(self):
        v0_nested = {
            "src1": {
                "tl1": {
                    "mp3_path": "C:/song.mp3",
                    "mp3_offset_ms": -100,
                    "sync_map": {"points": []},
                    "created_at": "2025-01-01T00:00:00Z",
                }
            }
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tab_mp3.json"
            p.write_text(json.dumps(v0_nested, ensure_ascii=False), encoding="utf-8")
            st = TabMp3Store(Path(td))
            b = st.get_binding("src1", "tl1")
            self.assertIsNotNone(b)
            self.assertEqual(b.mp3_path, "C:/song.mp3")
            self.assertEqual(b.mp3_offset_ms, -100)
            self.assertFalse(st.read_only)
            st.set_binding("src1", "tl2", _binding(path="C:/other.mp3"))
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 1)
            self.assertIn("bindings", data)
            self.assertEqual(len(data["bindings"]["src1"]), 2)
        # v0 плоский: {src: {"mp3_path": ...}} -> под пустым timeline-ключом
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tab_mp3.json"
            flat = {"src2": {"mp3_path": "C:/flat.mp3", "mp3_offset_ms": 7}}
            p.write_text(json.dumps(flat, ensure_ascii=False), encoding="utf-8")
            st = TabMp3Store(Path(td))
            b = st.get_binding("src2", "")
            self.assertIsNotNone(b)
            self.assertEqual(b.mp3_path, "C:/flat.mp3")
            self.assertEqual(b.mp3_offset_ms, 7)
        # v0 с bindings, но без schema_version
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tab_mp3.json"
            body = {"bindings": {"src3": {"tl3": {"mp3_path": "C:/b.mp3"}}}}
            p.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
            st = TabMp3Store(Path(td))
            self.assertEqual(st.get_binding("src3", "tl3").mp3_path, "C:/b.mp3")

    def test_future_version_graceful(self):
        future = {
            "schema_version": 99,
            "bindings": {
                "src": {
                    "tl": {
                        "mp3_path": "C:/future.mp3",
                        "mp3_offset_ms": 5,
                        "sync_map": {"points": []},
                        "created_at": "2026-01-01T00:00:00Z",
                        "new_field": {"x": 1},
                    }
                }
            },
            "unknown_top": [1, 2, 3],
        }
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tab_mp3.json"
            before = json.dumps(future, ensure_ascii=False, indent=2)
            p.write_text(before, encoding="utf-8")
            st = TabMp3Store(Path(td))
            self.assertTrue(st.read_only)
            self.assertTrue(st.warning)
            b = st.get_binding("src", "tl")
            self.assertIsNotNone(b, "известные поля читаются")
            self.assertEqual(b.mp3_path, "C:/future.mp3")
            self.assertEqual(b.mp3_offset_ms, 5)
            st.set_binding("src", "tl2", _binding(path="C:/new.mp3"))
            self.assertEqual(p.read_text(encoding="utf-8"), before, "файл новее не перезаписывается")
            self.assertIsNone(st.get_binding("src", "tl2"))
            self.assertFalse(st.remove_binding("src", "tl"))

    def test_corrupted_json_backup(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "tab_mp3.json"
            broken = "{ это не json"
            p.write_text(broken, encoding="utf-8")
            st = TabMp3Store(Path(td))
            self.assertEqual(st.list_bindings("src"), {})
            self.assertTrue(st.warning)
            bak = Path(td) / "tab_mp3.json.bak"
            self.assertTrue(bak.is_file())
            self.assertEqual(bak.read_text(encoding="utf-8"), broken)
            st.set_binding("src", "tl", _binding(path="C:/ok.mp3"))
            again = TabMp3Store(Path(td))
            self.assertEqual(again.get_binding("src", "tl").mp3_path, "C:/ok.mp3")

    def test_cyrillic_paths_roundtrip(self):
        path = "D:\\Музыка\\Кино — Группа крови (минус).mp3"
        with tempfile.TemporaryDirectory() as td:
            st = TabMp3Store(Path(td))
            st.set_binding("src", "tl", _binding(path=path, offset=-200, sha="deadbeef"))
            raw_text = st.path.read_text(encoding="utf-8")
            self.assertIn("Кино — Группа крови", raw_text)
            self.assertNotIn("\\u", raw_text, "кириллица пишется как есть (ensure_ascii=False)")
            b = TabMp3Store(Path(td)).get_binding("src", "tl")
            self.assertEqual(b.mp3_path, path)
            self.assertEqual(b.sync_map, {"points": [{"tab": 0, "mp3": 0}]})
            self.assertEqual(b.mp3_sha256, "deadbeef")

    def test_remove_binding_and_schema_version(self):
        with tempfile.TemporaryDirectory() as td:
            st = TabMp3Store(Path(td))
            self.assertFalse(st.remove_binding("src", "tl"))
            st.set_binding("src", "tl", _binding())
            self.assertTrue(st.remove_binding("src", "tl"))
            self.assertIsNone(st.get_binding("src", "tl"))
            data = json.loads(st.path.read_text(encoding="utf-8"))
            self.assertEqual(data["schema_version"], 1)
            self.assertEqual(data["bindings"], {})


if __name__ == "__main__":
    unittest.main()