import time
import numpy as np
import soundfile as sf
from audiotsm import wsola
from audiotsm.io.array import ArrayReader, ArrayWriter


def estimate_freq(x: np.ndarray, sr: int) -> float:
    x = x - np.mean(x)
    zc = np.where(np.diff(np.signbit(x)))[0]
    if len(zc) < 2:
        return 0.0
    return (len(zc) - 1) / 2.0 / ((zc[-1] - zc[0]) / sr)


def main():
    sr = 48000
    duration = 2.0
    t = np.arange(int(sr * duration), dtype=np.float32) / sr
    freq = 440.0
    mono = (0.5 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
    audio = np.stack([mono, mono], axis=0)  # shape (2, N) — channels first для audiotsm

    speed = 0.5  # медленнее в 2 раза
    reader = ArrayReader(audio)
    writer = ArrayWriter(channels=2)
    tsm = wsola(channels=2, speed=speed)

    start = time.perf_counter()
    tsm.run(reader, writer)
    elapsed = time.perf_counter() - start

    out = writer.data  # shape (2, M)
    print("in shape:", audio.shape)
    print("out shape:", out.shape)
    print("elapsed sec:", round(elapsed, 3))

    f_in = estimate_freq(audio[0], sr)
    f_out = estimate_freq(out[0], sr)
    print(f"freq in: {f_in:.1f} Hz, freq out: {f_out:.1f} Hz")

    sf.write("test_wsola.wav", out.T, sr)
    print("saved test_wsola.wav")


if __name__ == "__main__":
    main()