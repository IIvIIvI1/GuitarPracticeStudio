"""Фоновая загрузка MP3/WAV в память для микширования с синтезатором (C1).

Контракт:
  * результат всегда float32, stereo, 48000 Гц (TARGET_SAMPLE_RATE / TARGET_CHANNELS);
  * ресемплинг — ТОЛЬКО numpy (core/time_stretch.py: resample_to_rate),
    scipy и librosa запрещены (их нет в окружении);
  * лимиты: MAX_MEMORY_BYTES = 500 МБ (жёсткий) и MAX_DURATION_SECONDS = 900 с
    (мягкий — 15 минут, чтобы не съесть бюджет RAM);
  * отмена — по монотонному gen_id (Transport._mp3_gen): результат публикуется
    (on_ready / on_error / on_progress) только если gen_id всё ещё актуален;
  * чтение целиком (частичное чтение не поддерживается), размер контролируется
    до чтения (оценка по длительности) и после (data.nbytes);
  * C3.3: безопасная пиковая нормализация — тихие записи подтягиваются к
    TARGET_PEAK = 0.89 (-1 dBFS), но не громче чем на MAX_NORM_GAIN = 6.0
    (+15.5 дБ, чтобы не разгонять фоновый шум); громче TARGET_PEAK — ослабляются;
    тишина (peak <= PEAK_FLOOR) не трогается (деления на ноль нет).
"""

from __future__ import annotations

import gc
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import soundfile as sf

from core.time_stretch import resample_to_rate


class LoadState(Enum):
    IDLE = "idle"
    LOADING = "loading"
    READY = "ready"
    ERROR = "error"
    CANCELLED = "cancelled"


@dataclass
class Mp3LoadResult:
    """Результат загрузки внешнего аудиофайла (буфер всегда 48 кГц stereo float32)."""

    state: LoadState = LoadState.IDLE
    buffer: Optional[np.ndarray] = None
    duration_samples: int = 0
    duration_seconds: float = 0.0
    original_sample_rate: int = 0
    original_channels: int = 0
    error_message: str = ""
    memory_bytes: int = 0
    error_key: str = ""  # i18n-ключ для UI: mp3_err_* (см. ui/i18n.py)


class Mp3Loader:
    """Асинхронный загрузчик MP3/WAV: один рабочий поток, отмена по gen_id."""

    TARGET_SAMPLE_RATE = 48000
    TARGET_CHANNELS = 2
    MAX_MEMORY_BYTES = 500 * 1024 * 1024
    MAX_DURATION_SECONDS = 900.0
    # C3.3: пиковая нормализация (см. docstring модуля)
    TARGET_PEAK = 0.89
    MAX_NORM_GAIN = 6.0
    PEAK_FLOOR = 1e-4
    NORM_CHUNK_FRAMES = 262144

    def __init__(
        self,
        on_ready: Optional[Callable[[Mp3LoadResult], None]] = None,
        on_error: Optional[Callable[[Mp3LoadResult], None]] = None,
        on_progress: Optional[Callable[[float], None]] = None,
    ) -> None:
        self._on_ready = on_ready
        self._on_error = on_error
        self._on_progress = on_progress
        self._lock = threading.Lock()
        self._state: LoadState = LoadState.IDLE
        self._result: Mp3LoadResult = Mp3LoadResult()
        self._active_gen: int = -1
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="Mp3Loader")

    # --- Состояние ---

    @property
    def state(self) -> LoadState:
        with self._lock:
            return self._state

    @property
    def result(self) -> Mp3LoadResult:
        with self._lock:
            return self._result

    @property
    def active_gen(self) -> int:
        with self._lock:
            return self._active_gen

    # --- Публичный API ---

    def load_async(self, path, gen_id: int) -> None:
        """Запускает фоновую загрузку. Запрос с устаревшим gen_id игнорируется."""
        p = Path(path)
        gen = int(gen_id)
        with self._lock:
            if gen < self._active_gen:
                return
            self._active_gen = gen
            self._state = LoadState.LOADING
            self._result = Mp3LoadResult(state=LoadState.LOADING)
        self._executor.submit(self._load_sync, p, gen)

    def cancel(self) -> None:
        """Отменяет текущую загрузку: результат больше не публикуется."""
        with self._lock:
            self._active_gen = -1
            if self._state is LoadState.LOADING:
                self._state = LoadState.CANCELLED
                self._result = Mp3LoadResult(state=LoadState.CANCELLED)

    def unload(self) -> None:
        """Сбрасывает буфер и просит сборщик мусора освободить память."""
        with self._lock:
            self._active_gen = -1
            self._state = LoadState.IDLE
            old = self._result
            self._result = Mp3LoadResult()
        buf = getattr(old, "buffer", None)
        del old
        if buf is not None:
            del buf
        gc.collect()

    def shutdown(self) -> None:
        """Полная остановка: отмена, освобождение буфера, закрытие потока."""
        self.cancel()
        self.unload()
        try:
            self._executor.shutdown(wait=False)
        except Exception:
            pass

    # --- Внутреннее ---

    def _is_active(self, gen: int) -> bool:
        with self._lock:
            return self._active_gen == gen

    def _publish_progress(self, gen: int, fraction: float) -> None:
        with self._lock:
            if self._active_gen != gen:
                return
            cb = self._on_progress
        if callable(cb):
            try:
                cb(max(0.0, min(1.0, float(fraction))))
            except Exception:
                pass

    def _publish_error(self, gen: int, message: str, key: str) -> None:
        with self._lock:
            if self._active_gen != gen:
                return
            result = Mp3LoadResult(
                state=LoadState.ERROR,
                error_message=str(message),
                error_key=str(key),
            )
            self._state = LoadState.ERROR
            self._result = result
            cb = self._on_error
        if callable(cb):
            try:
                cb(result)
            except Exception:
                pass

    def _publish_ready(self, gen: int, result: Mp3LoadResult) -> None:
        with self._lock:
            if self._active_gen != gen:
                return
            self._state = LoadState.READY
            self._result = result
            cb = self._on_ready
        if callable(cb):
            try:
                cb(result)
            except Exception:
                pass

    def _normalize_peak_inplace(self, buffer: np.ndarray) -> float:
        """C3.3: пиковая нормализация буфера на месте; возвращает применённый gain.

        peak = max|buffer| считается чанками (без временной копии всего буфера):
          * peak <= PEAK_FLOOR (тишина) — буфер не меняется;
          * PEAK_FLOOR < peak < TARGET_PEAK — gain = min(TARGET_PEAK / peak, MAX_NORM_GAIN);
          * peak > TARGET_PEAK (клиппинг) — ослабление до TARGET_PEAK.
        """
        try:
            frames = int(buffer.shape[0])
        except Exception:
            return 1.0
        if frames <= 0:
            return 1.0
        chunk = max(1, int(self.NORM_CHUNK_FRAMES))
        peak = 0.0
        for start in range(0, frames, chunk):
            part = buffer[start : start + chunk]
            if part.size:
                local = float(np.max(np.abs(part)))
                if local > peak:
                    peak = local
        if peak <= float(self.PEAK_FLOOR):
            return 1.0
        target = float(self.TARGET_PEAK)
        if peak < target:
            gain = min(target / peak, float(self.MAX_NORM_GAIN))
        else:
            gain = target / peak
        if abs(gain - 1.0) <= 1e-6:
            return 1.0
        gain32 = np.float32(gain)
        for start in range(0, frames, chunk):
            buffer[start : start + chunk] *= gain32
        return float(gain)

    def _load_sync(self, path: Path, gen: int) -> None:
        """Воркер: info -> лимиты -> чтение -> каналы -> ресемплинг -> публикация."""
        try:
            if not self._is_active(gen):
                return
            if not path.is_file():
                self._publish_error(gen, "Файл не найден: {0}".format(path), "mp3_err_not_found")
                return

            try:
                info = sf.info(str(path))
            except Exception as exc:
                self._publish_error(
                    gen, "Формат не поддерживается: {0!r}".format(exc), "mp3_err_format"
                )
                return

            sr = int(getattr(info, "samplerate", 0) or 0)
            channels = int(getattr(info, "channels", 0) or 0)
            frames = int(getattr(info, "frames", 0) or 0)
            if sr <= 0 or channels <= 0 or frames <= 0:
                self._publish_error(gen, "Файл не содержит аудио", "mp3_err_format")
                return

            duration_sec = frames / float(sr)
            if duration_sec > float(self.MAX_DURATION_SECONDS):
                self._publish_error(
                    gen,
                    "Файл длиннее {0:.0f} мин ({1:.1f} мин)".format(
                        self.MAX_DURATION_SECONDS / 60.0, duration_sec / 60.0
                    ),
                    "mp3_err_too_long",
                )
                return

            est_frames = int(round(duration_sec * float(self.TARGET_SAMPLE_RATE)))
            est_bytes = est_frames * self.TARGET_CHANNELS * 4
            if est_bytes >= int(self.MAX_MEMORY_BYTES):
                self._publish_error(
                    gen,
                    "Файл слишком большой для памяти (≈{0} МБ)".format(
                        est_bytes // (1024 * 1024)
                    ),
                    "mp3_err_too_big",
                )
                return

            self._publish_progress(gen, 0.1)
            if not self._is_active(gen):
                return

            try:
                data, _sr = sf.read(str(path), dtype="float32", always_2d=True)
            except Exception as exc:
                self._publish_error(
                    gen, "Не удалось прочитать файл: {0!r}".format(exc), "mp3_err_format"
                )
                return
            data = np.asarray(data, dtype=np.float32)
            if data.ndim != 2 or data.shape[0] <= 0 or data.shape[1] <= 0:
                self._publish_error(gen, "Файл не содержит аудио", "mp3_err_format")
                return
            if not self._is_active(gen):
                del data
                return
            self._publish_progress(gen, 0.3)

            # Каналы: mono -> stereo (дублируем), > 2 -> только L/R
            if data.shape[1] == 1:
                stereo = np.empty((data.shape[0], self.TARGET_CHANNELS), dtype=np.float32)
                stereo[:, 0] = data[:, 0]
                stereo[:, 1] = data[:, 0]
                del data
                data = stereo
            elif data.shape[1] > self.TARGET_CHANNELS:
                data = np.ascontiguousarray(data[:, : self.TARGET_CHANNELS])
            elif data.shape[1] < self.TARGET_CHANNELS:
                stereo = np.zeros((data.shape[0], self.TARGET_CHANNELS), dtype=np.float32)
                stereo[:, : data.shape[1]] = data
                del data
                data = stereo

            # Ресемплинг только numpy: 44.1 -> 48, 96 -> 48, 22.05 -> 48 кГц
            if sr != self.TARGET_SAMPLE_RATE:
                data = resample_to_rate(
                    data,
                    sr,
                    self.TARGET_SAMPLE_RATE,
                    is_cancelled=lambda: not self._is_active(gen),
                    on_progress=lambda f: self._publish_progress(gen, 0.3 + 0.6 * float(f)),
                )
                if data.size == 0:
                    return  # отменено во время ресемплинга
            if not self._is_active(gen):
                return

            data = np.ascontiguousarray(data, dtype=np.float32)
            if int(data.nbytes) >= int(self.MAX_MEMORY_BYTES):
                self._publish_error(gen, "Файл слишком большой для памяти", "mp3_err_too_big")
                return

            # C3.3: безопасная пиковая нормализация (float32 stereo 48 кГц, до публикации)
            self._normalize_peak_inplace(data)
            self._publish_progress(gen, 1.0)
            result = Mp3LoadResult(
                state=LoadState.READY,
                buffer=data,
                duration_samples=int(data.shape[0]),
                duration_seconds=float(data.shape[0]) / float(self.TARGET_SAMPLE_RATE),
                original_sample_rate=sr,
                original_channels=channels,
                error_message="",
                memory_bytes=int(data.nbytes),
            )
            self._publish_ready(gen, result)
        except Exception as exc:  # pragma: no cover - защита потока от падения
            self._publish_error(gen, "Ошибка загрузки: {0!r}".format(exc), "mp3_err_format")
