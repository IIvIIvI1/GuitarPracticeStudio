from __future__ import annotations

from typing import Callable, Optional

import numpy as np

MAX_STRETCH_SECONDS = 30.0
MIN_SAMPLES_FOR_WSOLA = 4096
# Размер чанка при линейном ресемплинге: ограничивает временные массивы
# (262144 сэмпла ≈ 1 МБ на канал), чтобы пик памяти был ≈ src + out.
RESAMPLE_CHUNK = 1 << 18


def resample_fast(buf: np.ndarray, speed: float) -> np.ndarray:
    """Быстрый fallback: меняет скорость, но меняет и тон."""
    if buf.size == 0:
        return buf.astype(np.float32, copy=False)
    n = buf.shape[0]
    if abs(speed - 1.0) < 1e-3 or n == 0:
        return buf.astype(np.float32, copy=False)
    target_len = max(1, int(round(n / max(0.10, float(speed)))))
    idx = np.minimum(n - 1, (np.arange(target_len, dtype=np.int64) * n) // target_len)
    return buf[idx].astype(np.float32, copy=False)


def stretch_wsola(
    buf: np.ndarray,
    speed: float,
    sample_rate: int,
    max_seconds: Optional[float] = None,
    min_samples: int = MIN_SAMPLES_FOR_WSOLA,
) -> tuple[np.ndarray, str, str]:
    """
    Pitch-preserving time-stretch через audiotsm WSOLA.
    Возвращает (буфер, движок, ошибка).
    движок = 'wsola' | 'resample' | 'none'.
    Выход: точно (round(N / speed), channels) float32.

    C3: max_seconds / min_samples — необязательные границы (по умолчанию
    MAX_STRETCH_SECONDS и MIN_SAMPLES_FOR_WSOLA) для вызова из core/pitch_shift.py,
    где после ресемпла вход может быть длиннее 30 секунд. Старые вызовы
    stretch_wsola(buf, speed, sr) работают как раньше.
    """
    if buf.shape[0] == 0 or abs(speed - 1.0) < 1e-3:
        return buf.astype(np.float32, copy=False), "none", ""

    n = buf.shape[0]
    target_len = max(1, int(round(n / max(0.10, float(speed)))))
    limit_sec = MAX_STRETCH_SECONDS if max_seconds is None else float(max_seconds)
    min_len = max(0, int(min_samples))
    if n < min_len or n > int(limit_sec * float(sample_rate)):
        return resample_fast(buf, speed), "resample", "len_out_of_range"

    try:
        from audiotsm import wsola
        from audiotsm.io.array import ArrayReader, ArrayWriter

        audio_cn = np.ascontiguousarray(buf.T, dtype=np.float32)
        channels = audio_cn.shape[0]

        reader = ArrayReader(audio_cn)
        writer = ArrayWriter(channels=channels)
        tsm = wsola(channels=channels, speed=float(speed))
        tsm.run(reader, writer)

        out_cn = np.asarray(writer.data, dtype=np.float32)
        out = out_cn.T

        if out.shape[0] > target_len:
            out = out[:target_len]
        elif out.shape[0] < target_len:
            pad = np.zeros((target_len - out.shape[0], out.shape[1]), dtype=np.float32)
            out = np.vstack([out, pad])

        return out.astype(np.float32, copy=False), "wsola", ""
    except Exception as exc:
        return resample_fast(buf, speed), "resample", repr(exc)


def resample_linear(
    buf: np.ndarray,
    target_len: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> np.ndarray:
    """Линейный ресемплинг (phase accumulator) — только numpy, float32, чанками.

    Меняет длину буфера, сохраняя число каналов и тон. Шаг фазы
    (n - 1) / (target_len - 1) исключает дрейф длины на дробных
    коэффициентах (44.1 -> 48 кГц, 22.05 -> 48 кГц и т.п.).
    Временные массивы ограничены одним чанком (RESAMPLE_CHUNK сэмплов),
    поэтому пик памяти ≈ src + out (без float64-копий всего буфера).

    При отмене (is_cancelled() -> True) возвращает пустой массив (0, channels).
    """
    if buf is None:
        return np.zeros((0, 0), dtype=np.float32)
    data = np.asarray(buf, dtype=np.float32)
    if data.size == 0:
        return data
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    n = int(data.shape[0])
    channels = int(data.shape[1])
    target = int(target_len)
    if n <= 0 or channels <= 0 or target <= 0:
        return np.zeros((0, max(0, channels)), dtype=np.float32)
    if target == n:
        return data.astype(np.float32, copy=False)
    if target == 1:
        return np.ascontiguousarray(data[:1], dtype=np.float32)

    out = np.empty((target, channels), dtype=np.float32)
    inc = (n - 1) / float(target - 1)
    last = n - 1
    pos = 0.0
    o0 = 0
    while o0 < target:
        if callable(is_cancelled) and is_cancelled():
            return np.zeros((0, channels), dtype=np.float32)
        o1 = min(target, o0 + RESAMPLE_CHUNK)
        count = o1 - o0
        positions = pos + inc * np.arange(count, dtype=np.float64)
        idx = positions.astype(np.int64)
        np.clip(idx, 0, last, out=idx)
        frac = (positions - idx).astype(np.float32)
        idx_next = np.minimum(idx + 1, last)
        one_minus = 1.0 - frac
        for c in range(channels):
            out[o0:o1, c] = data[idx, c] * one_minus + data[idx_next, c] * frac
        pos += inc * count
        o0 = o1
        if callable(on_progress):
            on_progress(o0 / float(target))
    return out


def resample_to_rate(
    buf: np.ndarray,
    orig_sr: int,
    target_sr: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> np.ndarray:
    """Приводит буфер к целевой частоте дискретизации (линейный ресемплинг numpy).

    При совпадении частот возвращает исходный массив без копирования.
    """
    sr_in = int(orig_sr)
    sr_out = int(target_sr)
    if sr_in <= 0 or sr_out <= 0:
        raise ValueError("sample rate должен быть больше нуля")
    data = np.asarray(buf, dtype=np.float32)
    if data.size == 0 or sr_in == sr_out:
        return data
    n = int(data.shape[0])
    target = max(1, int(round(n * float(sr_out) / float(sr_in))))
    return resample_linear(data, target, is_cancelled=is_cancelled, on_progress=on_progress)