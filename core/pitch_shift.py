"""C3: транспонирование (pitch-shift) над аудио-буферами.

ПРАВИЛА (C3):
• Работаем ТОЛЬКО с аудио-буферами (синтезатор и MP3). Объект Song и табы
  не изменяются: здесь нет ни импорта core.models, ни правки MIDI-номеров нот.
• Порядок операций симметричный и строгий: СНАЧАЛА ресемплинг в сторону
  изменения высоты тона (phase accumulator из core/time_stretch.py), ЗАТЕМ
  WSOLA обратно к исходной длительности (один проход, combined_speed = speed / ratio).
• Только numpy + audiotsm (через core/time_stretch.stretch_wsola);
  scipy и librosa запрещены.
• Петли длиннее MAX_STRETCH_SECONDS (30 с) транспонируются только ресемплом
  (WSOLA на длинных буферах слишком медленный) — статус "resample_only".
"""

from __future__ import annotations

from typing import Callable, Optional

import numpy as np

from core.time_stretch import (
    MAX_STRETCH_SECONDS,
    resample_linear,
    stretch_wsola,
)

MAX_PITCH_SEMITONES = 6
MIN_PITCH_SEMITONES = -6

STATUS_NONE = "none"
STATUS_RESAMPLE_WSOLA = "resample+wsola"
STATUS_RESAMPLE_ONLY = "resample_only"
STATUS_CANCELLED = "cancelled"


def clamp_semitones(semitones) -> int:
    """Ограничивает транспонирование диапазоном -6..+6 полутонов."""
    try:
        val = int(round(float(semitones)))
    except (TypeError, ValueError):
        val = 0
    return max(MIN_PITCH_SEMITONES, min(MAX_PITCH_SEMITONES, val))


def _as_float32(audio: np.ndarray) -> np.ndarray:
    data = np.asarray(audio, dtype=np.float32)
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    return data


def _resample_with_phase_accumulator(
    audio: np.ndarray,
    target_len: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> np.ndarray:
    """Ресемплинг с phase accumulator (обёртка над core/time_stretch.resample_linear).

    Шаг фазы (n - 1) / (target_len - 1) исключает дрейф длины на дробных
    коэффициентах; временные массивы ограничены одним чанком RESAMPLE_CHUNK.
    """
    return resample_linear(audio, int(target_len), is_cancelled=is_cancelled)


def _adjust_length(audio: np.ndarray, target_len: int) -> np.ndarray:
    """Обрезка или дополнение нулями до target_len (float32)."""
    data = _as_float32(audio)
    target = max(0, int(target_len))
    n = int(data.shape[0])
    channels = int(data.shape[1]) if data.ndim == 2 else 1
    if n == target:
        return data
    if n > target:
        return np.ascontiguousarray(data[:target], dtype=np.float32)
    pad = np.zeros((target - n, channels), dtype=np.float32)
    return np.vstack([data, pad]).astype(np.float32, copy=False)


def _cancelled(is_cancelled: Optional[Callable[[], bool]]) -> bool:
    return bool(callable(is_cancelled) and is_cancelled())


def effective_pitch_for_role(instrument_role: str, semitones: int) -> int:
    """C3: политика транспонирования по роли трека.

    Ударные (instrument_role == "drums") НЕ транспонируются (у них нет высоты
    тона), но замедляются/ускоряются вместе с петлёй через параметр speed.
    """
    if str(instrument_role or "").strip().lower() == "drums":
        return 0
    return clamp_semitones(semitones)


def pitch_shift_and_stretch(
    audio: np.ndarray,
    semitones: int,
    speed: float = 1.0,
    sample_rate: int = 48000,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> tuple[np.ndarray, str]:
    """Транспонирование + замедление/ускорение за один проход WSOLA.

    Шаг 1 — ресемплинг: длина N -> N / pitch_ratio (тон меняется на semitones).
    Шаг 2 — WSOLA с combined_speed = speed / pitch_ratio: возвращает длину
    N / speed (для pitch_shift speed = 1.0 -> ровно исходная длина N).

    Возвращает (буфер float32, статус): "none" | "resample+wsola" |
    "resample_only" | "cancelled".
    """
    data = _as_float32(audio)
    n = int(data.shape[0])
    channels = int(data.shape[1])
    if n <= 0:
        return data.copy(), STATUS_NONE

    s = clamp_semitones(semitones)
    try:
        spd = float(speed)
    except (TypeError, ValueError):
        spd = 1.0
    spd = max(0.10, min(2.5, spd))

    if s == 0 and abs(spd - 1.0) < 1e-3:
        return data.copy(), STATUS_NONE

    sr = int(sample_rate) if int(sample_rate) > 0 else 48000
    pitch_ratio = 2.0 ** (s / 12.0)
    duration_sec = n / float(sr)

    # Длинный буфер (полная композиция): только ресемпл, без WSOLA.
    if duration_sec > MAX_STRETCH_SECONDS:
        target = max(1, int(round(n / (pitch_ratio * spd))))
        out = _resample_with_phase_accumulator(data, target, is_cancelled=is_cancelled)
        if out.size == 0 or int(out.shape[0]) <= 0:
            return np.zeros((0, channels), dtype=np.float32), STATUS_CANCELLED
        return np.ascontiguousarray(out, dtype=np.float32), STATUS_RESAMPLE_ONLY

    # Шаг 1: ресемплинг в сторону изменения высоты тона.
    resampled_len = max(1, int(round(n / pitch_ratio)))
    resampled = _resample_with_phase_accumulator(data, resampled_len, is_cancelled=is_cancelled)
    if resampled.size == 0 or int(resampled.shape[0]) <= 0:
        return np.zeros((0, channels), dtype=np.float32), STATUS_CANCELLED
    if _cancelled(is_cancelled):
        return np.zeros((0, channels), dtype=np.float32), STATUS_CANCELLED

    # Шаг 2: один проход WSOLA обратно к целевой длительности.
    combined_speed = spd / pitch_ratio
    wsola_max_seconds = max(
        MAX_STRETCH_SECONDS,
        float(resampled.shape[0]) / float(sr) + 1.0,
    )
    stretched, engine, _err = stretch_wsola(
        resampled,
        combined_speed,
        sr,
        max_seconds=wsola_max_seconds,
        min_samples=1,
    )
    del resampled
    if _cancelled(is_cancelled):
        return np.zeros((0, channels), dtype=np.float32), STATUS_CANCELLED

    if engine != "wsola":
        # WSOLA недоступен: resample_fast вернул бы исходный тон — не используем.
        # Возвращаем ресемплированный буфер (тон верный, длительность изменилась).
        if engine == "none":
            return _adjust_length(stretched, max(1, int(round(n / spd)))), STATUS_RESAMPLE_ONLY
        return np.zeros((0, channels), dtype=np.float32), STATUS_CANCELLED

    target_len = max(1, int(round(n / spd)))
    out = _adjust_length(stretched, target_len)
    return out, STATUS_RESAMPLE_WSOLA


def pitch_shift(
    audio: np.ndarray,
    semitones: int,
    sample_rate: int = 48000,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> tuple[np.ndarray, str]:
    """Транспонирование аудио-буфера на semitones полутонов (-6..+6).

    Длина буфера сохраняется (для петель <= 30 с): сначала ресемплинг меняет
    высоту тона, затем WSOLA возвращает исходную длительность.
    semitones == 0 -> (копия буфера, "none").
    """
    return pitch_shift_and_stretch(
        audio,
        semitones,
        speed=1.0,
        sample_rate=sample_rate,
        is_cancelled=is_cancelled,
    )
