"""C2: выравнивание MP3-буфера по карте синхронизации (только numpy).

resample_mp3_by_sync_map(mp3_buf, sync_map, target_len, ...) строит буфер,
который уже выровнен по сетке табулатуры:

    aligned[t] = mp3_buf[sync_map.tab_to_mp3(t + tab_offset)]

Поэтому после выравнивания карта синхронизации становится identity, а
аффинный снимок (buf, slope, intercept) в AudioOut остаётся ТОЧНЫМ:
    mp3_pos = intercept + orig_at * slope   (slope = 1.0, intercept = 0)

Правила:
  * 0 или 1 опорная точка -> простой линейный ресемпл всей длины
    (resample_linear из core/time_stretch.py, phase accumulator, чанками);
  * >= 2 точек -> кусочно-линейно: между соседними точками сегмент MP3
    растягивается/сжимается до длины сегмента табулатуры;
  * до первой точки и после последней — линейная экстраполяция тем же
    наклоном, что использует SyncMap.tab_to_mp3 (наклон последнего отрезка);
    там, где отображение выходит за границы MP3, пишется тишина;
  * выход — ровно target_len сэмплов, float32, число каналов как у входа;
  * отмена (is_cancelled() -> True) -> пустой массив (0, channels).

scipy/librosa НЕ используются (их нет в окружении) — только numpy и
resample_linear из core/time_stretch.py.

Сложность: O(N) по длине буфера, O(M) по количеству точек.
Пик памяти: выходной буфер + один сегментный временный буфер.
"""

from __future__ import annotations

from typing import Callable, Optional

import numpy as np

from core.sync_map import SyncMap
from core.time_stretch import resample_linear

__all__ = ["resample_mp3_by_sync_map"]


def _linear_resample(
    data: np.ndarray,
    target_len: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> np.ndarray:
    """Линейный ресемплинг сегмента (делегирует в core/time_stretch.resample_linear)."""
    return resample_linear(data, target_len, is_cancelled=is_cancelled)


def _write_segment(
    out: np.ndarray,
    src: np.ndarray,
    t0: int,
    t1: int,
    m0: int,
    m1: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> bool:
    """Пишет out[t0:t1] = ресемпл src[m0:m1]. False — операция отменена."""
    if t1 <= t0:
        return True
    src_len = int(src.shape[0])
    a = max(0, min(int(m0), src_len))
    b = max(0, min(int(m1), src_len))
    if b <= a:
        out[t0:t1] = 0.0
        return True
    if callable(is_cancelled) and is_cancelled():
        return False
    seg = _linear_resample(src[a:b], t1 - t0, is_cancelled=is_cancelled)
    if int(seg.shape[0]) != (t1 - t0):
        return False  # отмена внутри resample_linear
    out[t0:t1] = seg
    return True


def resample_mp3_by_sync_map(
    mp3_buf: np.ndarray,
    sync_map: SyncMap,
    target_len: int,
    sample_rate: int = 48000,
    is_cancelled: Optional[Callable[[], bool]] = None,
    tab_offset: int = 0,
) -> np.ndarray:
    """Выравнивает MP3-буфер по карте синхронизации к длине target_len.

    sample_rate оставлен в сигнатуре для совместимости контракта (линейный
    ресемплинг от частоты не зависит — буфер уже приведён к 48 кГц в Mp3Loader).
    tab_offset сдвигает систему координат карты: точка (tab, mp3) трактуется
    как (tab - tab_offset, mp3); отрицательные значения отбрасываются. Через
    tab_offset = mp3_offset_samples в выровненный буфер «запекается» сдвиг
    привязки MP3, поэтому аффинный снимок остаётся (slope = 1.0, intercept = 0).
    """
    del sample_rate  # контрактный параметр, в вычислениях не участвует
    if mp3_buf is None:
        return np.zeros((0, 0), dtype=np.float32)

    data = np.asarray(mp3_buf, dtype=np.float32)
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    if data.ndim != 2:
        return np.zeros((0, 0), dtype=np.float32)

    src_len = int(data.shape[0])
    channels = int(data.shape[1])
    target = int(target_len)
    if src_len <= 0 or channels <= 0 or target <= 0:
        return np.zeros((0, channels), dtype=np.float32)

    # 1) Точки в системе координат выровненного буфера: t = tab - tab_offset.
    offset = int(tab_offset)
    raw_points: list[tuple[int, int]] = []
    if sync_map is not None:
        for p in getattr(sync_map, "points", ()) or ():
            t = int(p.tab_sample) - offset
            m = int(p.mp3_sample)
            if t < 0 or m < 0:
                continue
            if t > target:
                break
            raw_points.append((t, m))
    raw_points.sort(key=lambda pair: pair[0])

    points: list[tuple[int, int]] = []
    for t, m in raw_points:
        if points:
            pt, pm = points[-1]
            if t <= pt:
                continue  # дубликат координаты табулатуры — оставляем первую
            if m <= pm:
                m = pm + 1  # страховка монотонности
        points.append((t, m))

    # 2) Меньше двух точек — карта вырождена, просто подгоняем длину.
    if len(points) < 2:
        if callable(is_cancelled) and is_cancelled():
            return np.zeros((0, channels), dtype=np.float32)
        return _linear_resample(data, target, is_cancelled=is_cancelled)

    out = np.empty((target, channels), dtype=np.float32)

    # Наклон экстраполяции — как в SyncMap.tab_to_mp3 (по последнему отрезку).
    t_prev, m_prev = points[-2]
    t_last_all, m_last_all = points[-1]
    span_t = float(t_last_all - t_prev)
    slope = (m_last_all - m_prev) / span_t if span_t > 0.0 else 1.0
    if slope <= 0.0:
        slope = 1.0

    # 3) Участок до первой точки: линейная экстраполяция назад.
    t0, m0 = points[0]
    if t0 > 0:
        if m0 <= 0:
            out[0:t0] = 0.0  # до начала MP3 — тишина
        else:
            back = int(round(m0 / slope))
            t_start = max(0, t0 - back)
            src_start = int(round(m0 - (t0 - t_start) * slope))
            src_start = max(0, min(src_start, m0))
            if t_start > 0:
                out[0:t_start] = 0.0
            if not _write_segment(out, data, t_start, t0, src_start, m0, is_cancelled):
                return np.zeros((0, channels), dtype=np.float32)

    # 4) Участки между опорными точками.
    for i in range(len(points) - 1):
        ta, ma = points[i]
        tb, mb = points[i + 1]
        if ta >= target:
            break
        tb_c = min(tb, target)
        if not _write_segment(out, data, ta, tb_c, ma, mb, is_cancelled):
            return np.zeros((0, channels), dtype=np.float32)

    # 5) Участок после последней точки: линейная экстраполяция вперёд до
    #    конца MP3, дальше — тишина.
    t_last, m_last = points[-1]
    if t_last < target:
        if m_last >= src_len:
            out[t_last:target] = 0.0
        else:
            forward = int(round((src_len - m_last) / slope))
            t_end = min(target, t_last + max(0, forward))
            src_end = int(round(m_last + (t_end - t_last) * slope))
            src_end = max(m_last, min(src_end, src_len))
            if not _write_segment(out, data, t_last, t_end, m_last, src_end, is_cancelled):
                return np.zeros((0, channels), dtype=np.float32)
            if t_end < target:
                out[t_end:target] = 0.0

    return out
