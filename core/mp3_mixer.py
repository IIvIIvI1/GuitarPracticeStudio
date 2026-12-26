"""Микшер «синтезатор + MP3» для аудио-колбэка (C1).

Контракт (нарушать нельзя):
  * mix_into() вызывается из AudioOut._audio_callback: БЕЗ аллокаций в
    установившемся режиме (все временные массивы — предвыделенные scratch),
    без блокировок и без исключений;
  * MP3 молчит при in_preroll=True (Count-in / музыкальный разгон);
  * смена громкости — плавный anti-click ramp (RAMP_SAMPLES = 480 ≈ 10 мс);
  * в конце всегда np.clip(output, -1.0, 1.0, out=output).

Громкости-цели (MixerState) пишет GUI-поток (set_*), «звучащие» громкости
(_cur_*) меняет только аудио-поток — поэтому блокировки не нужны.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import numpy as np


@dataclass
class MixerState:
    """Публичные параметры баланса (цели, которые выставляет GUI)."""

    synth_gain: float = 0.85
    mp3_gain: float = 0.85
    mp3_muted: bool = False
    synth_muted: bool = False


class Mp3Mixer:
    """Смешивает готовый synth-буфер и MP3-буфер с плавным ramp и защитой от клиппинга."""

    RAMP_SAMPLES = 480
    MAX_GAIN = 1.5

    def __init__(self, state: Optional[MixerState] = None, max_block: int = 4096) -> None:
        self.state: MixerState = state if isinstance(state, MixerState) else MixerState()
        self._max_block = max(64, int(max_block))
        self._scratch_audio = np.zeros((self._max_block, 2), dtype=np.float32)
        self._scratch_gain = np.zeros((self._max_block,), dtype=np.float32)
        self._ramp = np.linspace(0.0, 1.0, self.RAMP_SAMPLES, dtype=np.float32)
        # «Звучащие» громкости — трогает только аудио-поток.
        self._cur_synth_gain = float(self.state.synth_gain)
        self._cur_mp3_gain = float(self.state.mp3_gain)

    # --- Настройки (GUI-поток) ---

    def set_synth_gain(self, gain: float) -> None:
        self.state.synth_gain = self._clamp_gain(gain)

    def set_mp3_gain(self, gain: float) -> None:
        self.state.mp3_gain = self._clamp_gain(gain)

    def set_mp3_muted(self, muted: bool) -> None:
        self.state.mp3_muted = bool(muted)

    def set_synth_muted(self, muted: bool) -> None:
        self.state.synth_muted = bool(muted)

    def set_balance(self, t: float) -> None:
        """Баланс 0..1: 0 — громче синтезатор, 1 — громче оригинал MP3.

        Формула ТЗ C1: synth_gain = 0.85 * (1 − t * 0.5),
                        mp3_gain   = 0.85 * (0.5 + t * 0.5).
        """
        try:
            tv = max(0.0, min(1.0, float(t)))
        except (TypeError, ValueError):
            tv = 0.5
        self.state.synth_gain = 0.85 * (1.0 - tv * 0.5)
        self.state.mp3_gain = 0.85 * (0.5 + tv * 0.5)

    @classmethod
    def _clamp_gain(cls, gain) -> float:
        try:
            g = float(gain)
        except (TypeError, ValueError):
            return 0.85
        return max(0.0, min(cls.MAX_GAIN, g))

    # --- Аудио-поток ---

    def mix_into(
        self,
        output: np.ndarray,
        synth_buf: Optional[np.ndarray],
        synth_pos: int,
        mp3_buf: Optional[np.ndarray],
        mp3_pos: int,
        in_preroll: bool = False,
    ) -> None:
        """Подмешивает MP3 (и, если передан, synth_buf) в output без аллокаций.

        AudioOut передаёт synth_buf=None: дорожки синтезатора уже сведены в output.
        Исключений не бросает: пустые/None-буферы — no-op.
        """
        if output is None:
            return
        try:
            n = int(output.shape[0])
            channels = int(output.shape[1])
        except Exception:
            return
        if n <= 0 or channels < 2:
            return
        self._ensure_scratch(n)

        # --- Синтезатор (готовый буфер, если передан) ---
        if synth_buf is not None and not self.state.synth_muted:
            synth_target = float(self.state.synth_gain)
            start = int(synth_pos) if synth_pos is not None else -1
            if 0 <= start < int(synth_buf.shape[0]):
                take = min(n, int(synth_buf.shape[0]) - start)
                if take > 0:
                    self._cur_synth_gain = self._add_with_ramp(
                        output[:take],
                        synth_buf[start : start + take],
                        self._cur_synth_gain,
                        synth_target,
                    )

        # --- MP3: молчит в preroll и при mute ---
        if not in_preroll and mp3_buf is not None and not self.state.mp3_muted:
            mp3_target = float(self.state.mp3_gain)
            start = int(mp3_pos) if mp3_pos is not None else -1
            if 0 <= start < int(mp3_buf.shape[0]):
                take = min(n, int(mp3_buf.shape[0]) - start)
                if take > 0:
                    self._cur_mp3_gain = self._add_with_ramp(
                        output[:take],
                        mp3_buf[start : start + take],
                        self._cur_mp3_gain,
                        mp3_target,
                    )

        # --- Защита от клиппинга ---
        # Эквивалент np.clip(output, -1.0, 1.0, out=output), но метод-форма
        # не создаёт Python-обёртку ndarray на каждый вызов (ноль аллокаций).
        output.clip(-1.0, 1.0, out=output)

    # --- Внутреннее (аудио-поток, без аллокаций) ---

    def _ensure_scratch(self, n: int) -> None:
        if n <= self._max_block:
            return
        # Редкий путь: драйвер отдал блок больше предвыделенного.
        self._max_block = int(n)
        self._scratch_audio = np.zeros((self._max_block, 2), dtype=np.float32)
        self._scratch_gain = np.zeros((self._max_block,), dtype=np.float32)

    def _add_with_ramp(self, dst: np.ndarray, src: np.ndarray, cur: float, target: float) -> float:
        """dst += src * gain с линейным ramp cur -> target за RAMP_SAMPLES сэмплов."""
        n = int(dst.shape[0])
        diff = target - cur
        if abs(diff) <= 1e-6:
            np.multiply(src, target, out=self._scratch_audio[:n])
            np.add(dst, self._scratch_audio[:n], out=dst)
            return target

        k = min(n, self.RAMP_SAMPLES)
        gains = self._scratch_gain[:k]
        np.multiply(self._ramp[:k], diff, out=gains)
        np.add(gains, cur, out=gains)
        np.multiply(src[:k], gains.reshape(k, 1), out=self._scratch_audio[:k])
        np.add(dst[:k], self._scratch_audio[:k], out=dst[:k])
        if n > k:
            rest = n - k
            np.multiply(src[k:], target, out=self._scratch_audio[:rest])
            np.add(dst[k:], self._scratch_audio[:rest], out=dst[k:])
        if n >= self.RAMP_SAMPLES:
            return target
        return cur + diff * (float(n) / float(self.RAMP_SAMPLES))
