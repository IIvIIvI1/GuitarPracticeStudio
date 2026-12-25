from __future__ import annotations

import json
import os
import time
from datetime import datetime


class PerfMeter:
    """Лёгкий замер FPS/CPU (B5.2): окно 5 сек, запись в JSON Lines.

    Не зависит от Qt и от внешних библиотек (psutil не используется):
    - FPS считается по числу тиков мастер-тикера 60 Гц;
    - CPU процесса — через time.process_time() (все потоки, включая аудио);
    - время paintEvent виджета приходит готовой статистикой (n, сумма мс, максимум мс).
    """

    MAX_LOG_BYTES = 256 * 1024
    KEEP_LINES = 200
    SCHEMA_VERSION = 1

    def __init__(self, log_path: str, window_sec: float = 5.0) -> None:
        self.log_path = log_path
        self.window_sec = max(1.0, float(window_sec))
        self._open = False
        self._t0 = 0.0
        self._cpu0 = 0.0
        self._frames = 0
        self._pm_n = 0
        self._pm_sum = 0.0
        self._pm_max = 0.0

    def begin(self, now: float | None = None) -> None:
        """Открыть окно замера (старт воспроизведения)."""
        t = time.perf_counter() if now is None else float(now)
        self._open = True
        self._t0 = t
        self._cpu0 = time.process_time()
        self._frames = 0
        self._pm_n = 0
        self._pm_sum = 0.0
        self._pm_max = 0.0

    def tick(self, now: float | None = None, paint_stats=None) -> None:
        """Один тик 60 Гц. Если окно замера не открыто — ничего не делает."""
        if not self._open:
            return
        t = time.perf_counter() if now is None else float(now)
        self._frames += 1
        if paint_stats is not None:
            n, s, mx = paint_stats
            self._pm_n += int(n)
            self._pm_sum += float(s)
            if float(mx) > self._pm_max:
                self._pm_max = float(mx)
        elapsed = t - self._t0
        if elapsed < self.window_sec:
            return
        cpu = time.process_time() - self._cpu0
        self._write_record(elapsed, cpu)
        self.begin(t)

    def idle(self) -> None:
        """Закрыть окно без записи (пауза/стоп). Идемпотентно."""
        self._open = False
        self._frames = 0
        self._pm_n = 0
        self._pm_sum = 0.0
        self._pm_max = 0.0

    def flush(self) -> None:
        """Дописать незакрытое окно при выходе из приложения."""
        if not self._open:
            return
        elapsed = time.perf_counter() - self._t0
        if elapsed >= 1.0 and self._frames > 0:
            self._write_record(elapsed, time.process_time() - self._cpu0)
        self.idle()

    # --- внутреннее ---

    def _write_record(self, elapsed: float, cpu: float) -> None:
        elapsed = max(1e-6, float(elapsed))
        avg_ms = (self._pm_sum / self._pm_n) if self._pm_n else 0.0
        record = {
            "schema_version": self.SCHEMA_VERSION,
            "ts": datetime.now().isoformat(timespec="seconds"),
            "window_sec": round(elapsed, 3),
            "frames": int(self._frames),
            "ui_fps": round(self._frames / elapsed, 1),
            "fb_paint_frames": int(self._pm_n),
            "fb_paint_avg_ms": round(avg_ms, 3),
            "fb_paint_max_ms": round(self._pm_max, 3),
            "cpu_pct": round(max(0.0, cpu) / elapsed * 100.0, 1),
            "playing": True,
        }
        self._append(record)

    def _append(self, record: dict) -> None:
        try:
            folder = os.path.dirname(self.log_path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._rotate_if_needed()
        except OSError:
            pass

    def _rotate_if_needed(self) -> None:
        try:
            if os.path.getsize(self.log_path) <= self.MAX_LOG_BYTES:
                return
            with open(self.log_path, "r", encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            keep = lines[-self.KEEP_LINES:]
            with open(self.log_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(keep) + ("\n" if keep else ""))
        except OSError:
            pass
