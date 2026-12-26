from __future__ import annotations

import numpy as np

MAX_STRETCH_SECONDS = 30.0
MIN_SAMPLES_FOR_WSOLA = 4096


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


def stretch_wsola(buf: np.ndarray, speed: float, sample_rate: int) -> tuple[np.ndarray, str, str]:
    """
    Pitch-preserving time-stretch через audiotsm WSOLA.
    Возвращает (буфер, движок, ошибка).
    движок = 'wsola' | 'resample' | 'none'.
    Выход: точно (round(N / speed), channels) float32.
    """
    if buf.shape[0] == 0 or abs(speed - 1.0) < 1e-3:
        return buf.astype(np.float32, copy=False), "none", ""

    n = buf.shape[0]
    target_len = max(1, int(round(n / max(0.10, float(speed)))))
    if n < MIN_SAMPLES_FOR_WSOLA or n > int(MAX_STRETCH_SECONDS * float(sample_rate)):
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