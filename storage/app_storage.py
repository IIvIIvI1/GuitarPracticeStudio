from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import asdict
from datetime import datetime, timezone

from core.models import PracticeSession


def _is_valid_sf2(path: str) -> bool:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < 50_000:
            return False
        with open(path, "rb") as f:
            head = f.read(12)
        return len(head) >= 12 and head[0:4] == b"RIFF" and head[8:12] == b"sfbk"
    except OSError:
        return False


class AppStorage:
    """Слой хранения (storage/): настройки аудио, слот user_bank.sf2 и лог сессий."""

    def __init__(self, storage_dir: str) -> None:
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            target = os.path.join(exe_dir, "storage")
            bundle = getattr(sys, "_MEIPASS", None)

            if bundle:
                bundle_storage = os.path.join(bundle, "storage")
                if os.path.isdir(bundle_storage) and not os.path.isdir(target):
                    try:
                        shutil.copytree(bundle_storage, target)
                    except (OSError, shutil.Error):
                        pass

            try:
                os.makedirs(target, exist_ok=True)
                probe = os.path.join(target, ".write_test")
                with open(probe, "w", encoding="utf-8") as f:
                    f.write("ok")
                os.remove(probe)
                storage_dir = target
            except OSError:
                appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
                storage_dir = os.path.join(appdata, "GuitarPracticeStudio", "storage")

        self.storage_dir = os.path.abspath(storage_dir)
        os.makedirs(self.storage_dir, exist_ok=True)
        self.settings_path = os.path.join(self.storage_dir, "settings.json")
        self.user_bank_path = os.path.join(self.storage_dir, "user_bank.sf2")
        self.sessions_dir = os.path.join(self.storage_dir, "sessions")
        os.makedirs(self.sessions_dir, exist_ok=True)

        self.user_bank_confirmed_in_session: bool = False

    def migrate_settings(self) -> tuple[bool, str]:
        """
        Миграция settings.json по правилам B5.0:
        Возвращает (ok, warn_key):
          ok=False, warn_key="warn.schema_newer"      - версия новее, файл не трогали
          ok=True,  warn_key="warn.sync_offset_reset" - offset сброшен в 0 (баннер)
          ok=True,  warn_key=""                       - тихая миграция / нечего делать
        """
        if not os.path.isfile(self.settings_path):
            return True, ""

        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            version = data.get("schema_version") or 0
            if version > 1:
                return False, "warn.schema_newer"

            changed = False
            warn_key = ""

            if "sync_offset_ms" in data:
                offset = data["sync_offset_ms"]
                if not isinstance(offset, (int, float)) or not (-300 <= offset <= 300):
                    data["sync_offset_ms"] = 0
                    changed = True
                    warn_key = "warn.sync_offset_reset"

            if version == 0:
                data["schema_version"] = 1
                changed = True

            if changed:
                with open(self.settings_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)

            return True, warn_key

        except Exception:
            return True, ""

    def load_audio_settings(self) -> dict:
        default_cfg = {
            "device_name": "",
            "hostapi": "Windows WASAPI",
            "sample_rate": 48000,
            "blocksize": 256,
        }
        if not os.path.isfile(self.settings_path):
            return default_cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            audio = data.get("audio", {})
            default_cfg.update(audio)
        except Exception:
            pass
        return default_cfg

    def save_audio_settings(self, device_name: str, hostapi: str, sample_rate: int, blocksize: int) -> None:
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["audio"] = {
            "device_name": str(device_name),
            "hostapi": str(hostapi),
            "sample_rate": int(sample_rate),
            "blocksize": int(blocksize),
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load_sync_offset_ms(self) -> int:
        if not os.path.isfile(self.settings_path):
            return 0
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return max(-300, min(300, int(data.get("sync_offset_ms", 0))))
        except Exception:
            return 0

    def save_sync_offset_ms(self, ms: int) -> None:
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["sync_offset_ms"] = max(-300, min(300, int(ms)))
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load_count_in_settings(self) -> dict:
        """B5.4: настройки отсчёта (Count-in). Отсутствующие ключи → дефолты (1 такт, клики, 1-й круг)."""
        cfg = {
            "count_in_bars": 1,
            "count_in_mode": "clicks",
            "count_in_loop_mode": "first",
        }
        if not os.path.isfile(self.settings_path):
            return cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return cfg

        bars = data.get("count_in_bars", cfg["count_in_bars"])
        if bars not in (0, 1, 2, 4):
            try:
                bars = min((0, 1, 2, 4), key=lambda c: abs(c - int(bars)))
            except (TypeError, ValueError):
                bars = cfg["count_in_bars"]
        mode = str(data.get("count_in_mode", cfg["count_in_mode"]) or "").strip().lower()
        loop_mode = str(
            data.get("count_in_loop_mode", cfg["count_in_loop_mode"]) or ""
        ).strip().lower()
        return {
            "count_in_bars": int(bars),
            "count_in_mode": mode if mode in ("clicks", "preroll") else "clicks",
            "count_in_loop_mode": loop_mode if loop_mode in ("first", "every", "off") else "first",
        }

    def save_count_in_settings(self, bars: int, mode: str, loop_mode: str) -> None:
        """B5.4: сохраняет только ключи отсчёта, не затирая остальные настройки и schema_version."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        try:
            bars_v = int(bars)
        except (TypeError, ValueError):
            bars_v = 1
        data["count_in_bars"] = min((0, 1, 2, 4), key=lambda c: abs(c - bars_v))
        data["count_in_mode"] = "preroll" if str(mode) == "preroll" else "clicks"
        data["count_in_loop_mode"] = (
            loop_mode if loop_mode in ("first", "every", "off") else "first"
        )
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def get_active_user_bank(self) -> str | None:
        if _is_valid_sf2(self.user_bank_path):
            return self.user_bank_path
        return None

    def install_user_bank(self, source_sf2_path: str) -> str:
        src = os.path.abspath(source_sf2_path)
        dst = os.path.abspath(self.user_bank_path)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Файл SoundFont не найден: {source_sf2_path}")
        if not _is_valid_sf2(src):
            raise ValueError(
                "Выбранный файл не похож на корректный SoundFont (.sf2). "
                "Проверьте, что скачана полная банка (обычно 10–200 МБ), а не заглушка."
            )
        os.makedirs(self.storage_dir, exist_ok=True)
        if src.lower() != dst.lower():
            shutil.copyfile(src, dst)
        return self.user_bank_path

    def get_default_tabs_dir(self) -> str:
        cfg_file = os.path.join(self.storage_dir, "tabs_dir.json")
        if os.path.isfile(cfg_file):
            try:
                with open(cfg_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                saved = os.path.normpath(str(data.get("tabs_dir", "")).strip())
                if saved and os.path.isdir(saved):
                    return saved
            except (OSError, ValueError):
                pass
        default_dir = os.path.join(os.path.dirname(self.storage_dir), "tabs")
        os.makedirs(default_dir, exist_ok=True)
        return default_dir

    def set_default_tabs_dir(self, folder_path: str) -> None:
        if not folder_path:
            return
        norm = os.path.normpath(os.path.abspath(folder_path))
        if not os.path.isdir(norm):
            return
        os.makedirs(self.storage_dir, exist_ok=True)
        cfg_file = os.path.join(self.storage_dir, "tabs_dir.json")
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump({"tabs_dir": norm}, f, ensure_ascii=False, indent=2)

    def save_practice_session(self, session: PracticeSession) -> str | None:
        if session.loops_run == 0 and not session.stumble_marks:
            return None
        # Микросекунды в имени файла: два сохранения в одну секунду не перезатрут друг друга
        stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S_%f")
        os.makedirs(self.sessions_dir, exist_ok=True)
        out_path = os.path.join(self.sessions_dir, f"session_{stamp}.json")
        suffix = 1
        while os.path.exists(out_path):
            out_path = os.path.join(self.sessions_dir, f"session_{stamp}_{suffix}.json")
            suffix += 1
        payload = {
            "started_at": session.started_at.isoformat(),
            "saved_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "song_ref": session.song_ref,
            "loops_run": session.loops_run,
            "stumble_marks": [asdict(m) for m in session.stumble_marks],
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return out_path

    def _tab_edits_path(self) -> str:
        return os.path.join(self.storage_dir, "tab_edits.json")

    def load_tab_edits(self, tab_path: str) -> list[dict]:
        if not tab_path:
            return []
        p = self._tab_edits_path()
        if not os.path.isfile(p):
            return []
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            key = os.path.abspath(tab_path)
            edits = data.get(key, [])
            return edits if isinstance(edits, list) else []
        except Exception:
            return []

    def save_tab_edits(self, tab_path: str, edits: list[dict]) -> None:
        if not tab_path:
            return
        p = self._tab_edits_path()
        data = {}
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        key = os.path.abspath(tab_path)
        data[key] = edits
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass