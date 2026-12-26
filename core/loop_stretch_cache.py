"""C3: LRU-кэш растянутых и транспонированных петель.

Ключ кэша (LoopKey) полностью описывает результат: границы петли в исходных
сэмплах, скорость, полутона и источник (трек синтезатора или MP3). Повторная
пересборка петли с теми же параметрами не запускает WSOLA заново.

Ограничения: MAX_MEMORY_BYTES = 200 МБ, MAX_ENTRIES = 10, MAX_LOOP_SECONDS = 30 с
(петли длиннее 30 секунд не кэшируются и не обрабатываются — возвращается None).
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from core.pitch_shift import (
    STATUS_CANCELLED,
    clamp_semitones,
    pitch_shift_and_stretch,
)

MAX_MEMORY_BYTES = 200 * 1024 * 1024
MAX_ENTRIES = 10
MAX_LOOP_SECONDS = 30.0
MIN_SPEED = 0.10
MAX_SPEED = 2.5


@dataclass(frozen=True)
class LoopKey:
    """Ключ кэша петли: границы + скорость + полутона + источник."""

    start_sample: int
    end_sample: int
    speed: float
    pitch_semitones: int
    source_tag: str = "synth"

    def _cmp(self) -> tuple:
        return (
            int(self.start_sample),
            int(self.end_sample),
            round(float(self.speed), 3),
            int(self.pitch_semitones),
            str(self.source_tag),
        )

    def __hash__(self) -> int:
        return hash(self._cmp())

    def __eq__(self, other) -> bool:
        if not isinstance(other, LoopKey):
            return NotImplemented
        return self._cmp() == other._cmp()


@dataclass
class CachedLoop:
    """Запись кэша: готовый буфер петли и его размер в байтах."""

    key: LoopKey
    buffer: np.ndarray
    memory_bytes: int
    created_at: float


class LoopStretchCache:
    """LRU-кэш петель с ограничением по памяти и количеству записей."""

    MAX_MEMORY_BYTES = MAX_MEMORY_BYTES
    MAX_ENTRIES = MAX_ENTRIES
    MAX_LOOP_SECONDS = MAX_LOOP_SECONDS

    def __init__(
        self,
        max_memory_bytes: Optional[int] = None,
        max_entries: Optional[int] = None,
        max_loop_seconds: Optional[float] = None,
    ) -> None:
        self.max_memory_bytes = int(
            self.MAX_MEMORY_BYTES if max_memory_bytes is None else max_memory_bytes
        )
        self.max_entries = int(self.MAX_ENTRIES if max_entries is None else max_entries)
        self.max_loop_seconds = float(
            self.MAX_LOOP_SECONDS if max_loop_seconds is None else max_loop_seconds
        )
        self._cache: "OrderedDict[LoopKey, CachedLoop]" = OrderedDict()
        self._lock = threading.Lock()
        self._total_memory: int = 0
        self.hits: int = 0
        self.misses: int = 0

    # --- Свойства / статистика ---

    @property
    def total_memory_bytes(self) -> int:
        with self._lock:
            return int(self._total_memory)

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)

    def keys(self) -> list:
        with self._lock:
            return list(self._cache.keys())

    # --- Основной вход ---

    def get_or_compute(
        self,
        source_buf: np.ndarray,
        start_sample: int,
        end_sample: int,
        speed: float,
        pitch_semitones: int,
        sample_rate: int = 48000,
        gen_id: int = 0,
        is_cancelled: Optional[Callable[[], bool]] = None,
        source_tag: str = "synth",
        allow_compute: bool = True,
    ) -> Optional[np.ndarray]:
        """Возвращает буфер петли (копия) или None.

        None — если петля длиннее MAX_LOOP_SECONDS, отменена, пустая либо
        (при allow_compute=False) отсутствует в кэше.
        """
        if source_buf is None:
            return None
        data = np.asarray(source_buf)
        if data.ndim == 1:
            data = data.reshape(-1, 1)
        n = int(data.shape[0])
        if n <= 0 or int(data.shape[1]) <= 0:
            return None

        s0 = max(0, min(int(start_sample), n - 1))
        s1 = max(s0 + 1, min(int(end_sample), n))
        if s1 <= s0:
            return None

        sr = int(sample_rate) if int(sample_rate) > 0 else 48000
        if (s1 - s0) / float(sr) > self.max_loop_seconds + 1e-9:
            return None

        try:
            spd = float(speed)
        except (TypeError, ValueError):
            spd = 1.0
        spd = max(MIN_SPEED, min(MAX_SPEED, spd))
        pitch = clamp_semitones(pitch_semitones)
        key = LoopKey(s0, s1, spd, pitch, str(source_tag or "synth"))

        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                self.hits += 1
                return cached.buffer.copy()
            self.misses += 1

        if not allow_compute:
            return None
        if callable(is_cancelled) and is_cancelled():
            return None

        segment = np.array(data[s0:s1], dtype=np.float32, copy=True)
        try:
            out, status = pitch_shift_and_stretch(
                segment, pitch, spd, sr, is_cancelled=is_cancelled
            )
        finally:
            del segment

        if callable(is_cancelled) and is_cancelled():
            return None
        if out is None or status == STATUS_CANCELLED:
            return None
        if int(getattr(out, "shape", (0,))[0]) <= 0:
            return None

        out = np.ascontiguousarray(out, dtype=np.float32)
        memory = int(out.nbytes)
        if memory > self.max_memory_bytes:
            # Один буфер больше лимита кэша — отдаём результат без кэширования.
            return out.copy()

        with self._lock:
            existing = self._cache.get(key)
            if existing is not None:
                self._cache.move_to_end(key)
                return existing.buffer.copy()
            self._evict_if_needed_locked(memory)
            self._cache[key] = CachedLoop(
                key=key,
                buffer=out,
                memory_bytes=memory,
                created_at=time.time(),
            )
            self._total_memory += memory
        return out.copy()

    # --- Инвалидация / очистка ---

    def invalidate(
        self,
        start_sample: Optional[int] = None,
        end_sample: Optional[int] = None,
    ) -> int:
        """Удаляет записи кэша.

        Без границ — полная очистка. С границами — только петли, пересекающие
        диапазон [start_sample, end_sample). Возвращает число удалённых записей.
        """
        with self._lock:
            if start_sample is None or end_sample is None:
                removed = len(self._cache)
                self._cache.clear()
                self._total_memory = 0
                return removed
            a = int(start_sample)
            b = int(end_sample)
            if b <= a:
                return 0
            doomed = [
                k for k in self._cache if not (k.end_sample <= a or k.start_sample >= b)
            ]
            for k in doomed:
                old = self._cache.pop(k, None)
                if old is not None:
                    self._total_memory -= int(old.memory_bytes)
            if self._total_memory < 0:
                self._total_memory = 0
            return len(doomed)

    def clear(self) -> None:
        self.invalidate()

    # --- Внутреннее ---

    def _evict_if_needed_locked(self, incoming_bytes: int) -> None:
        """Вытесняет самые старые записи (вызывается под self._lock)."""
        while self._cache and (
            self._total_memory + int(incoming_bytes) > self.max_memory_bytes
            or len(self._cache) >= self.max_entries
        ):
            _key, old = self._cache.popitem(last=False)
            self._total_memory -= int(old.memory_bytes)
            if self._total_memory < 0:
                self._total_memory = 0
