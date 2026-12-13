from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timezone

from core.models import Exercise

GSP_SCHEMA_VERSION = 1

def compute_file_sha256(path: str) -> str:
    """Вычисляет SHA-256 отпечаток файла табулатуры для проверки целостности границ."""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return ""

def exercise_to_dict(ex: Exercise) -> dict:
    return {
        "schema_version": GSP_SCHEMA_VERSION,
        "id": ex.id,
        "title": ex.title,
        "source_path": ex.source_path,
        "source_sha256": ex.source_sha256,
        "track_index": int(ex.track_index),
        "pass_index": int(ex.pass_index),
        "loop_start_beat": float(ex.loop_start_beat),
        "loop_end_beat": float(ex.loop_end_beat),
        "local_bpm": int(ex.local_bpm),
        "song_bpm": int(ex.song_bpm),
        "lead_in_bars": int(ex.lead_in_bars),
        "part_mode": str(ex.part_mode),
        "note": str(ex.note),
        "updated_at": str(ex.updated_at),
    }

def exercise_from_dict(data: dict) -> Exercise:
    if int(data.get("schema_version", 1)) > GSP_SCHEMA_VERSION:
        raise ValueError("Файл .gsp создан в более новой версии программы.")
    return Exercise(
        id=str(data.get("id") or uuid.uuid4().hex[:12]),
        title=str(data.get("title") or "Упражнение"),
        source_path=str(data.get("source_path") or ""),
        source_sha256=str(data.get("source_sha256") or ""),
        track_index=int(data.get("track_index", 0)),
        pass_index=int(data.get("pass_index", 0)),
        loop_start_beat=float(data.get("loop_start_beat", 0.0)),
        loop_end_beat=float(data.get("loop_end_beat", 16.0)),
        local_bpm=int(data.get("local_bpm", 120)),
        song_bpm=int(data.get("song_bpm", 120)),
        lead_in_bars=int(data.get("lead_in_bars", 0)),
        part_mode=str(data.get("part_mode", "full")),
        note=str(data.get("note", "")),
        updated_at=str(data.get("updated_at", "")),
    )
class ExerciseStore:
    """Хранилище сущностей «Упражнение» (.gsp) с проверкой отпечатка источника."""

    def __init__(self, storage_dir: str) -> None:
        self.base_dir = os.path.join(storage_dir, "exercises")
        os.makedirs(self.base_dir, exist_ok=True)
        self.index_path = os.path.join(self.base_dir, "index.json")

    def _read_all(self) -> list[dict]:
        if not os.path.isfile(self.index_path):
            return []
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _write_all(self, items: list[dict]) -> None:
        with open(self.index_path, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)

    def save_exercise(self, ex: Exercise) -> Exercise:
        if not ex.id:
            ex.id = uuid.uuid4().hex[:12]
        ex.updated_at = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        items = [it for it in self._read_all() if it.get("id") != ex.id]
        items.insert(0, exercise_to_dict(ex))
        self._write_all(items[:50])
        return ex

    def get_latest_exercise(self) -> Exercise | None:
        items = self._read_all()
        if not items:
            return None
        try:
            return exercise_from_dict(items[0])
        except Exception:
            return None

    def list_exercises(self) -> list[Exercise]:
        result: list[Exercise] = []
        for it in self._read_all():
            try:
                result.append(exercise_from_dict(it))
            except Exception:
                continue
        return result

    def export_gsp(self, ex: Exercise, target_path: str) -> None:
        with open(target_path, "w", encoding="utf-8") as f:
            json.dump(exercise_to_dict(ex), f, ensure_ascii=False, indent=2)

    def import_gsp(self, gsp_path: str) -> Exercise:
        with open(gsp_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return exercise_from_dict(data)
    
    def delete_exercise(self, ex_id: str) -> None:
        items = [it for it in self._read_all() if it.get("id") != ex_id]
        self._write_all(items)

    @staticmethod
    def verify_source(ex: Exercise) -> tuple[bool, str]:
        """Проверяет наличие и неизменность исходного файла (не угадывает такты при замене)."""
        if not ex.source_path or not os.path.isfile(ex.source_path):
            return False, "Исходный файл табулатуры не найден по сохранённому пути."
        if ex.source_sha256:
            actual = compute_file_sha256(ex.source_path)
            if actual and actual != ex.source_sha256:
                return False, "Исходный файл был изменён с момента сохранения упражнения."
        return True, "OK"
