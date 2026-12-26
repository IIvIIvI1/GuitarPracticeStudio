"""Единые аудио-часы и раздельные offset'ы (контракт Этапа C0).

Модуль не зависит от Qt, sounddevice и numpy — только стандартная библиотека,
поэтому его безопасно импортировать из любого потока и из unit-тестов.

Три РАЗДЕЛЬНЫХ offset'а (инвариант Этапа C, смешивать запрещено):
  * sync_offset_ms  — только компенсация задержки аудио-видео (UI-курсор);
  * mp3_offset_ms   — только привязка внешнего MP3/WAV к началу табулатуры;
  * input_offset_ms — только компенсация задержки входа AudioIn (Этап E).

ЗНАК sync_offset_ms (важно для C1, НЕ инвертировать направление сдвига):
  Исторически в core/transport.py (свойство Transport.visual_sample_pos)
  курсор считается так:
      visual_sample = audible_sample - sync_offset_samples
  то есть ПОЛОЖИТЕЛЬНЫЙ sync_offset_ms = курсор ОТСТАЁТ (задерживается),
  ОТРИЦАТЕЛЬНЫЙ = курсор ОПЕРЕЖАЕТ звук. Это текущее поведение UI (B1-B5.5)
  и источник истины для направления сдвига.

  В ТЗ C0.3 формула записана как
      visual_sample = audible_sample + sync_offset_samples.
  При переходе Transport на OffsetConfig в C1 нужно выбрать ОДНО место
  и не смешивать: либо сохранить вычитание (visual = audible - offset), либо
  инвертировать знак при записи настройки в OffsetConfig. OffsetConfig ниже
  хранит значение «как в настройке пользователя» (арифметический знак, без
  инверсии), а направление применения задаёт вызывающий код.
"""

from __future__ import annotations

from dataclasses import dataclass

SYNC_OFFSET_MIN_MS = -300
SYNC_OFFSET_MAX_MS = 300
DEFAULT_SAMPLE_RATE = 48000


def _checked_sample_rate(sample_rate: int) -> int:
    sr = int(sample_rate)
    if sr <= 0:
        raise ValueError("sample_rate должен быть больше нуля")
    return sr


def ms_to_samples(ms: float, sample_rate: int = DEFAULT_SAMPLE_RATE) -> int:
    """Переводит миллисекунды в сэмплы (арифметический знак сохраняется)."""
    sr = _checked_sample_rate(sample_rate)
    return int(round(float(ms) * float(sr) / 1000.0))


def samples_to_ms(samples: int, sample_rate: int = DEFAULT_SAMPLE_RATE) -> float:
    """Переводит сэмплы в миллисекунды (обратная к ms_to_samples)."""
    sr = _checked_sample_rate(sample_rate)
    return float(samples) * 1000.0 / float(sr)


class OffsetConfig:
    """Три раздельных offset'а: sync (UI), mp3 (привязка файла), input (AudioIn).

    * sync_offset_ms ограничен диапазоном -300..+300 мс (clamp при любом присваивании);
    * mp3_offset_ms и input_offset_ms — без ограничений.
    Знак sync_offset_ms трактуется как в Transport.visual_sample_pos
    (положительный = визуальный курсор отстаёт), см. docstring модуля.
    """

    __slots__ = ("sync_offset_ms", "mp3_offset_ms", "input_offset_ms")

    def __init__(
        self,
        sync_offset_ms: int = 0,
        mp3_offset_ms: int = 0,
        input_offset_ms: int = 0,
    ) -> None:
        self.sync_offset_ms = sync_offset_ms
        self.mp3_offset_ms = mp3_offset_ms
        self.input_offset_ms = input_offset_ms

    def __setattr__(self, name: str, value) -> None:
        if name == "sync_offset_ms":
            try:
                ivalue = int(round(float(value)))
            except (TypeError, ValueError):
                ivalue = 0
            clamped = max(SYNC_OFFSET_MIN_MS, min(SYNC_OFFSET_MAX_MS, ivalue))
            object.__setattr__(self, name, clamped)
            return
        if name in ("mp3_offset_ms", "input_offset_ms"):
            try:
                ivalue = int(round(float(value)))
            except (TypeError, ValueError):
                ivalue = 0
            object.__setattr__(self, name, ivalue)
            return
        raise AttributeError(f"OffsetConfig не поддерживает поле {name!r}")

    def sync_offset_samples(self, sample_rate: int = DEFAULT_SAMPLE_RATE) -> int:
        return ms_to_samples(self.sync_offset_ms, sample_rate)

    def mp3_offset_samples(self, sample_rate: int = DEFAULT_SAMPLE_RATE) -> int:
        return ms_to_samples(self.mp3_offset_ms, sample_rate)

    def input_offset_samples(self, sample_rate: int = DEFAULT_SAMPLE_RATE) -> int:
        return ms_to_samples(self.input_offset_ms, sample_rate)

    def to_dict(self) -> dict:
        """Раздельное хранение в JSON: каждый offset — отдельный ключ."""
        return {
            "sync_offset_ms": int(self.sync_offset_ms),
            "mp3_offset_ms": int(self.mp3_offset_ms),
            "input_offset_ms": int(self.input_offset_ms),
        }

    @classmethod
    def from_dict(cls, data) -> "OffsetConfig":
        if not isinstance(data, dict):
            return cls()
        return cls(
            sync_offset_ms=data.get("sync_offset_ms", 0),
            mp3_offset_ms=data.get("mp3_offset_ms", 0),
            input_offset_ms=data.get("input_offset_ms", 0),
        )

    def copy(self) -> "OffsetConfig":
        return OffsetConfig(self.sync_offset_ms, self.mp3_offset_ms, self.input_offset_ms)

    def __eq__(self, other) -> bool:
        if not isinstance(other, OffsetConfig):
            return NotImplemented
        return (
            self.sync_offset_ms == other.sync_offset_ms
            and self.mp3_offset_ms == other.mp3_offset_ms
            and self.input_offset_ms == other.input_offset_ms
        )

    def __repr__(self) -> str:
        return (
            f"OffsetConfig(sync_offset_ms={self.sync_offset_ms}, "
            f"mp3_offset_ms={self.mp3_offset_ms}, "
            f"input_offset_ms={self.input_offset_ms})"
        )


@dataclass(frozen=True, slots=True)
class AudioClocks:
    """Единый неизменяемый снимок аудио-часов.

    Создаётся в Transport.get_clocks() (C1) на основе
    AudioOut.get_smooth_playback_state(); владелец — Transport.
    Поля:
      * audible_sample   — позиция реально звучащего аудио (сэмплы);
      * visual_sample    — позиция курсора в UI (audible +/- sync_offset);
      * mp3_sample       — позиция внутри MP3-буфера (SyncMap + mp3_offset);
      * in_preroll       — True, пока идёт отсчёт/разгон (звучит preroll);
      * completed_loops  — сколько кругов петли уже завершено;
      * mp3_available    — True, если MP3-буфер загружен и доступен.
    """

    audible_sample: int = 0
    visual_sample: int = 0
    mp3_sample: int = 0
    in_preroll: bool = False
    completed_loops: int = 0
    mp3_available: bool = False

    def audible_seconds(self, sample_rate: int = DEFAULT_SAMPLE_RATE) -> float:
        sr = _checked_sample_rate(sample_rate)
        return float(self.audible_sample) / float(sr)

    def visual_seconds(self, sample_rate: int = DEFAULT_SAMPLE_RATE) -> float:
        sr = _checked_sample_rate(sample_rate)
        return float(self.visual_sample) / float(sr)