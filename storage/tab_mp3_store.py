"""Хранилище привязок MP3/WAV к табулатуре (Этап C0).

Файл storage/tab_mp3.json (schema_version = 1):
{
  "schema_version": 1,
  "bindings": {
    "<source_sha256>": {
      "<timeline_sha256>": {
        "mp3_path": "/abs/path/song.mp3",
        "mp3_offset_ms": -150,
        "sync_map": {"points": [{"tab": 0, "mp3": 0}]},
        "created_at": "2025-01-15T14:30:00Z",
        "mp3_sha256": "abc123..."
      }
    }
  }
}

Правила миграции:
  * schema_version отсутствует -> считаем v0 и мигрируем структуру к v1;
  * schema_version < 1 -> применяем миграции последовательно;
  * schema_version > 1 -> читаем только известные поля, файл НЕ перезаписываем
    (read_only = True + warning для баннера UI);
  * повреждённый JSON -> копия tab_mp3.json.bak и старт с пустого хранилища.

Запись атомарная: tab_mp3.json.tmp -> os.replace() (старый файл не портится при
прерывании). Всё пишется в UTF-8 (кириллица в путях сохраняется как есть).
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

CURRENT_SCHEMA_VERSION = 1
STORE_FILENAME = "tab_mp3.json"


@dataclass
class Mp3Binding:
    """Привязка одного внешнего аудиофайла к конкретной версии сетки песни."""

    mp3_path: str
    mp3_offset_ms: int = 0
    sync_map: dict = field(default_factory=dict)
    created_at: str = ""
    mp3_sha256: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "mp3_path": str(self.mp3_path),
            "mp3_offset_ms": int(self.mp3_offset_ms),
            "sync_map": self.sync_map if isinstance(self.sync_map, dict) else {},
            "created_at": str(self.created_at),
            "mp3_sha256": self.mp3_sha256,
        }

    @classmethod
    def from_dict(cls, data) -> "Optional[Mp3Binding]":
        if not isinstance(data, dict):
            return None
        mp3_path = data.get("mp3_path")
        if not isinstance(mp3_path, str) or not mp3_path.strip():
            return None
        try:
            offset = int(data.get("mp3_offset_ms", 0) or 0)
        except (TypeError, ValueError):
            offset = 0
        sync_map = data.get("sync_map")
        if not isinstance(sync_map, dict):
            sync_map = {"points": []}
        sha = data.get("mp3_sha256")
        return cls(
            mp3_path=mp3_path,
            mp3_offset_ms=offset,
            sync_map=sync_map,
            created_at=str(data.get("created_at", "") or ""),
            mp3_sha256=str(sha) if sha else None,
        )


class TabMp3Store:
    """Двухключевое хранилище: (source_sha256, timeline_sha256) -> Mp3Binding."""

    def __init__(self, storage_dir) -> None:
        self._dir = Path(storage_dir)
        self._path = self._dir / STORE_FILENAME
        self._tmp_path = self._dir / (STORE_FILENAME + ".tmp")
        self._bak_path = self._dir / (STORE_FILENAME + ".bak")
        self._lock = threading.Lock()
        self._data: dict = {}
        self.read_only: bool = False
        self.warning: str = ""
        self.last_error: str = ""
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    # --- Загрузка и миграции ---

    def _load(self) -> None:
        self._data = {}
        self.read_only = False
        self.warning = ""
        self.last_error = ""
        if not self._path.is_file():
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:
            self._backup_corrupted()
            self.last_error = "tab_mp3.json повреждён: {0!r}".format(exc)
            self.warning = "tab_mp3.json повреждён — создана копия .bak, хранилище пустое"
            return
        if not isinstance(raw, dict):
            self._backup_corrupted()
            self.last_error = "tab_mp3.json: корневой элемент не словарь"
            self.warning = "tab_mp3.json повреждён — создана копия .bak, хранилище пустое"
            return

        version_raw = raw.get("schema_version")
        version = 0 if version_raw is None else version_raw
        try:
            version = int(version)
        except (TypeError, ValueError):
            version = 0
        if version > CURRENT_SCHEMA_VERSION:
            self.read_only = True
            self.warning = (
                "tab_mp3.json: schema_version {0} новее поддерживаемой {1} — "
                "файл не будет перезаписан".format(version, CURRENT_SCHEMA_VERSION)
            )
        self._data = self._parse_bindings(self._migrate(raw, version))

    def _backup_corrupted(self) -> None:
        try:
            shutil.copyfile(str(self._path), str(self._bak_path))
        except OSError:
            pass

    @staticmethod
    def _migrate(raw: dict, version: int) -> dict:
        """Приводит данные к структуре v1 {src: {tl: {...}}} (без записи на диск)."""
        if version >= 1:
            bindings = raw.get("bindings")
            return bindings if isinstance(bindings, dict) else {}
        # v0: уже похоже на v1 — не хватало только schema_version
        if isinstance(raw.get("bindings"), dict):
            return raw["bindings"]
        # v0: {src: {tl: {...}}}
        nested = bool(raw)
        for value in raw.values():
            if not isinstance(value, dict):
                nested = False
                break
            for inner in value.values():
                if not isinstance(inner, dict):
                    nested = False
                    break
            if not nested:
                break
        if nested:
            return raw
        # v0 плоский: {src: {"mp3_path": ...}} -> кладём под пустым timeline-ключом
        flat: dict = {}
        for src, value in raw.items():
            if isinstance(value, dict):
                if isinstance(value.get("mp3_path"), str):
                    flat[str(src)] = {"": value}
                else:
                    flat[str(src)] = value
        return flat

    @staticmethod
    def _parse_bindings(data: dict) -> dict:
        result: dict = {}
        for src, per_tl in data.items():
            if not isinstance(per_tl, dict):
                continue
            bucket: dict = {}
            for tl, raw_binding in per_tl.items():
                binding = Mp3Binding.from_dict(raw_binding)
                if binding is not None:
                    bucket[str(tl)] = binding
            if bucket:
                result[str(src)] = bucket
        return result

    # --- Сохранение ---

    def _save(self) -> bool:
        if self.read_only:
            return False
        payload = {
            "schema_version": CURRENT_SCHEMA_VERSION,
            "bindings": {
                src: {tl: b.to_dict() for tl, b in per_tl.items()}
                for src, per_tl in self._data.items()
            },
        }
        try:
            os.makedirs(str(self._dir), exist_ok=True)
            with open(self._tmp_path, "w", encoding="utf-8", newline="\n") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(str(self._tmp_path), str(self._path))
            self.last_error = ""
            return True
        except Exception as exc:
            self.last_error = "не удалось сохранить tab_mp3.json: {0!r}".format(exc)
            try:
                if self._tmp_path.exists():
                    self._tmp_path.unlink()
            except OSError:
                pass
            return False

    # --- Публичный API ---

    def get_binding(self, source_sha256: str, timeline_sha256: str) -> Optional[Mp3Binding]:
        with self._lock:
            per_tl = self._data.get(str(source_sha256))
            if not per_tl:
                return None
            return per_tl.get(str(timeline_sha256))

    def set_binding(self, source_sha256: str, timeline_sha256: str, binding: Mp3Binding) -> None:
        """Сохраняет привязку. При read_only (версия файла новее) ничего не пишет."""
        if not isinstance(binding, Mp3Binding):
            return
        with self._lock:
            if self.read_only:
                return
            src = str(source_sha256)
            tl = str(timeline_sha256)
            self._data.setdefault(src, {})[tl] = binding
            self._save()

    def remove_binding(self, source_sha256: str, timeline_sha256: str) -> bool:
        with self._lock:
            if self.read_only:
                return False
            src = str(source_sha256)
            tl = str(timeline_sha256)
            per_tl = self._data.get(src)
            if not per_tl or tl not in per_tl:
                return False
            del per_tl[tl]
            if not per_tl:
                del self._data[src]
            self._save()
            return True

    def list_bindings(self, source_sha256: str) -> dict:
        with self._lock:
            return dict(self._data.get(str(source_sha256), {}))