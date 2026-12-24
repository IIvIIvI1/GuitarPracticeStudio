from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass


@dataclass
class TabEdit:
    """Правка одной ноты в табулатуре, привязанная к версии файла."""
    source_sha256: str
    track: int
    measure: int
    beat: int
    note: int
    orig_string: int
    orig_fret: int
    new_string: int
    new_fret: int
    start_sample: int = 0


def compute_file_sha256(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TabEditStore:
    """Хранилище правок нот с привязкой к SHA-256 исходного файла."""

    def __init__(self, storage_dir: str) -> None:
        self.storage_dir = os.path.abspath(storage_dir)
        self.path = os.path.join(self.storage_dir, "tab_edits_v2.json")

    def _load_all(self) -> dict:
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return json.load(f) or {}
        except Exception:
            return {}

    def _save_all(self, data: dict) -> None:
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _key(self, tab_path: str) -> str:
        return os.path.abspath(tab_path)

    def load(self, tab_path: str) -> list[TabEdit]:
        if not tab_path:
            return []
        data = self._load_all()
        raw = data.get(self._key(tab_path), [])
        result: list[TabEdit] = []
        for item in raw:
            try:
                result.append(TabEdit(
                    source_sha256=str(item.get("source_sha256", "")),
                    track=int(item.get("track", 0)),
                    measure=int(item.get("measure", 0)),
                    beat=int(item.get("beat", 0)),
                    note=int(item.get("note", 0)),
                    orig_string=int(item.get("orig_string", 0)),
                    orig_fret=int(item.get("orig_fret", 0)),
                    new_string=int(item.get("new_string", 0)),
                    new_fret=int(item.get("new_fret", 0)),
                    start_sample=int(item.get("start_sample", 0)),
                ))
            except Exception:
                continue
        return result

    def save(self, tab_path: str, edits: list[TabEdit]) -> None:
        if not tab_path:
            return
        data = self._load_all()
        data[self._key(tab_path)] = [asdict(e) for e in edits]
        self._save_all(data)

    def add(self, tab_path: str, edit: TabEdit) -> None:
        edits = self.load(tab_path)
        edits.append(edit)
        self.save(tab_path, edits)

    def clear(self, tab_path: str) -> None:
        data = self._load_all()
        data.pop(self._key(tab_path), None)
        self._save_all(data)