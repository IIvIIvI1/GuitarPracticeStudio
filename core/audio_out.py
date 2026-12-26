from __future__ import annotations

import math
import time
import numpy as np
import sounddevice as sd
import threading


def resolve_output_device(device_name: str = "", hostapi: str = "Windows WASAPI") -> tuple[int, int]:
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()

    target_api_idx: int | None = None
    for idx, api in enumerate(hostapis):
        if hostapi and hostapi.lower() in api["name"].lower():
            target_api_idx = idx
            break

    if device_name:
        for idx, dev in enumerate(devices):
            if dev.get("max_output_channels", 0) >= 2 and device_name.lower() in dev["name"].lower():
                if target_api_idx is None or dev.get("hostapi") == target_api_idx:
                    return idx, int(dev.get("default_samplerate", 48000))

    if target_api_idx is not None:
        default_out = hostapis[target_api_idx].get("default_output_device", -1)
        if isinstance(default_out, int) and default_out >= 0:
            dev = devices[default_out]
            if dev.get("max_output_channels", 0) >= 2:
                return default_out, int(dev.get("default_samplerate", 48000))

    sys_default = sd.default.device[1] if isinstance(sd.default.device, (list, tuple)) else sd.default.device
    if isinstance(sys_default, int) and sys_default >= 0:
        dev = devices[sys_default]
        return sys_default, int(dev.get("default_samplerate", 48000))

    raise RuntimeError("Не найдено ни одного доступного стереоустройства вывода звука.")


class AudioOut:
    """Аудиовыход с по-дорожечным микшированием на лету (0 потоков при изменении громкости/Mute/Solo)."""

    def __init__(
        self,
        device_name: str,
        blocksize: int = 1024,
        hostapi: str = "Windows WASAPI",
    ) -> None:
        self.device_name = str(device_name)
        self.hostapi = str(hostapi)
        self.blocksize = max(512, int(blocksize))
        self._lock = threading.Lock()


        self.device_index, self.sample_rate = resolve_output_device(
            self.device_name, self.hostapi
        )

        self._preroll_buf: np.ndarray = np.zeros((0, 2), dtype=np.float32)
        self._track_bufs: list[np.ndarray] = []
        self._track_gains: list[float] = []
        self._metro_buf: np.ndarray = np.zeros((0, 2), dtype=np.float32)
        self.metro_gain: float = 0.70

        # C1: MP3-микшер и аффинный снимок позиции MP3. Владелец обоих — Transport,
        # AudioOut только читает (см. set_mp3_state / set_mp3_mixer).
        self._mp3_mixer = None
        self._mp3_state: tuple | None = None

        self._is_loop: bool = False
        self._preroll_each_loop: bool = False
        self._speed_factor: float = 1.0
        self._orig_start_sample: int = 0
        self._orig_span_samples: int = 1

        self.preroll_cursor: int = 0
        self.play_cursor: int = 0
        self.loops_completed: int = 0
        self.underrun_count: int = 0
        self.hw_latency_samples: int = 0

        self._anchor_perf: float = 0.0
        self._anchor_cursor: int = 0
        self._anchor_in_preroll: bool = False

        self._stream: sd.OutputStream | None = None
        self._is_running: bool = False
        self._lifecycle_lock = threading.RLock()

    @property
    def is_running(self) -> bool:
        return self._is_running

    def _stream_alive(self) -> bool:
        """True, если физический поток PortAudio ещё жив (даже если он пишет тишину)."""
        st = self._stream
        if st is None:
            return False
        try:
            return bool(st.active)
        except Exception:
            return True

    def set_track_gains(self, gains: list[float]) -> None:
        """Мгновенно обновляет громкости всех дорожек без пересборки буферов."""
        self._track_gains = [float(g) for g in gains]

    # --- C1: MP3 (владелец буфера и микшера — Transport) ---

    def set_mp3_mixer(self, mixer) -> None:
        """Подключает Mp3Mixer (один экземпляр на транспорт, громкости — его)."""
        self._mp3_mixer = mixer

    def set_mp3_state(self, state) -> None:
        """Атомарная публикация аффинного снимка MP3: (buffer, slope, intercept) | None.

        КОНТРАКТ (C1): снимок рассчитан на буфер MP3, УЖЕ выровненный по сетке
        табулатуры (в C2 это обеспечит core/mp3_resampler.py). Поэтому позиция
        MP3 в аудио-колбэке считается линейно:
            mp3_pos = intercept + orig_pos * slope
        SyncMap и любые тяжёлые вычисления в аудио-потоке НЕ выполняются.
        Присваивание одной ссылки атомарно; прежний буфер остаётся живым до
        конца текущего колбэка (нет data race при hot-swap).
        """
        self._mp3_state = state

    def get_prepared_geometry(self) -> tuple[int, int, bool]:
        """Геометрия подготовленного буфера: (orig_start, orig_span, is_loop)."""
        return int(self._orig_start_sample), int(self._orig_span_samples), bool(self._is_loop)

    def set_prepared_audio(
        self,
        preroll_buf: np.ndarray,
        track_bufs: list[np.ndarray],
        track_gains: list[float],
        is_loop: bool,
        orig_start_sample: int,
        orig_span_samples: int,
        speed_factor: float,
        target_orig_sample: int | None = None,
        metro_buf: np.ndarray | None = None,
        preroll_each_loop: bool = False,
    ) -> None:
        with self._lock:
            self._preroll_buf = preroll_buf
            self._track_bufs = track_bufs
            self._track_gains = [float(g) for g in track_gains]
            buf_len = track_bufs[0].shape[0] if track_bufs else 0
            self._metro_buf = metro_buf if (metro_buf is not None and metro_buf.shape[0] == buf_len) else np.zeros((0, 2), dtype=np.float32)

            self._is_loop = bool(is_loop)
            self._preroll_each_loop = bool(preroll_each_loop)
            self._orig_start_sample = int(orig_start_sample)
            self._orig_span_samples = max(1, int(orig_span_samples))
            self._speed_factor = float(speed_factor)

            if target_orig_sample is not None and buf_len > 0:
                rel_orig = max(0, min(self._orig_span_samples - 1, int(target_orig_sample) - self._orig_start_sample))
                pos_idx = int(round((rel_orig / float(self._orig_span_samples)) * buf_len))
                self.preroll_cursor = preroll_buf.shape[0]
                self.play_cursor = max(0, min(buf_len - 1, pos_idx))
                self._anchor_in_preroll = False
                self._anchor_cursor = self.play_cursor
                self._anchor_perf = time.perf_counter()
            else:
                self.preroll_cursor = 0
                self.play_cursor = 0
                self.loops_completed = 0
                self._anchor_in_preroll = preroll_buf.shape[0] > 0
                self._anchor_cursor = 0
                self._anchor_perf = time.perf_counter()

    def seek_in_buffer(self, orig_sample: int) -> None:
        with self._lock:
            buf_len = self._track_bufs[0].shape[0] if self._track_bufs else 0
            if buf_len <= 0:
                return
            rel_orig = max(0, min(self._orig_span_samples - 1, int(orig_sample) - self._orig_start_sample))
            target_idx = int(round((rel_orig / float(self._orig_span_samples)) * buf_len))
            self.preroll_cursor = self._preroll_buf.shape[0]
            self.play_cursor = max(0, min(buf_len - 1, target_idx))
            self._anchor_in_preroll = False
            self._anchor_cursor = self.play_cursor
            self._anchor_perf = time.perf_counter()

    def _mix_slice(self, dst: np.ndarray, s0: int, s1: int) -> None:
        dst.fill(0.0)
        gains = self._track_gains
        bufs = self._track_bufs
        active = 0
        for i in range(min(len(bufs), len(gains))):
            g = gains[i]
            if g > 1e-4:
                dst += bufs[i][s0:s1] * g
                active += 1
        if active > 1:
            dst *= (1.0 / np.sqrt(float(active)))
        if self._metro_buf.shape[0] > 0 and self.metro_gain > 1e-4:
            dst += self._metro_buf[s0:s1] * self.metro_gain
        # Мягкий лимитер: без резких срезов, хрип пропадает
        np.tanh(dst * 0.95, out=dst)
        dst *= 1.05
        
    def _audio_callback(self, outdata: np.ndarray, frames: int, time_info, status: sd.CallbackFlags) -> None:
        if status.output_underflow:
            self.underrun_count += 1

        # C1: локальные снимки MP3-состояния (атрибуты присваиваются атомарно;
        # прежний буфер живёт до конца колбэка — data race при hot-swap нет).
        mp3_mixer = self._mp3_mixer
        mp3_state = self._mp3_state

        # ИНВАРИАНТ: звук идёт ТОЛЬКО когда транспорт запущен (start() -> is_running=True).
        # Пока транспорт остановлен, живой поток обязан писать тишину, даже если seek
        # или пересборка буфера передвинули курсоры.
        if not self._is_running:
            outdata.fill(0.0)
            return

        if not self._lock.acquire(blocking=False):
            outdata.fill(0.0)
            return

        try:
            filled = 0
            pre = self._preroll_buf
            pre_len = pre.shape[0]
            buf_len = self._track_bufs[0].shape[0] if self._track_bufs else 0
            while filled < frames:
                # B5.4: preroll играет перед стартом, а при preroll_each_loop —
                # ещё и перед каждым новым кругом петли (без выделения памяти).
                if self.preroll_cursor < pre_len:
                    take = min(frames - filled, pre_len - self.preroll_cursor)
                    outdata[filled : filled + take] = pre[
                        self.preroll_cursor : self.preroll_cursor + take
                    ]
                    self.preroll_cursor += take
                    filled += take
                    self._anchor_in_preroll = True
                    self._anchor_cursor = self.preroll_cursor
                    self._anchor_perf = time.perf_counter()
                    continue

                if buf_len <= 0:
                    outdata[filled:].fill(0.0)
                    break

                rem = buf_len - self.play_cursor
                if rem <= 0:
                    if self._is_loop:
                        self.play_cursor = 0
                        self.loops_completed += 1
                        if self._preroll_each_loop and pre_len > 0:
                            self.preroll_cursor = 0
                            continue
                        rem = buf_len
                    else:
                        outdata[filled:].fill(0.0)
                        self._is_running = False
                        break

                take = min(frames - filled, rem)
                s0 = self.play_cursor
                s1 = s0 + take
                self._mix_slice(outdata[filled : filled + take], s0, s1)

                # C1: подмешиваем MP3 по аффинному снимку (3 арифметические операции
                # на блок, без аллокаций и без SyncMap). КОНТРАКТ: буфер MP3 уже
                # выровнен по сетке табулатуры (в C2 это обеспечит mp3_resampler.py).
                # Во время preroll (ветка выше) MP3 молчит — сюда не попадаем.
                if mp3_state is not None and mp3_mixer is not None:
                    mp3_buf, mp3_slope, mp3_intercept = mp3_state
                    orig_at = self._orig_start_sample + int(
                        (s0 * self._orig_span_samples) / float(buf_len)
                    )
                    mp3_pos = int(mp3_intercept + orig_at * mp3_slope)
                    if mp3_pos < 0:
                        # C3.4: отрицательный сдвиг MP3 — до начала буфера MP3 молчит;
                        # вычисляем, с какого кадра блока MP3 реально вступает
                        # (срез-вью без аллокаций, mp3_pos < 0 больше не «залипает» в 0).
                        step = float(mp3_slope) if mp3_slope else 0.0
                        skip = take if step <= 1e-9 else int(math.ceil(-mp3_pos / step))
                        if skip < 0:
                            skip = 0
                        if skip < take:
                            start_pos = int(mp3_pos + skip * step)
                            if start_pos < 0:
                                start_pos = 0
                            mp3_mixer.mix_into(
                                outdata[filled + skip : filled + take],
                                None,
                                -1,
                                mp3_buf,
                                start_pos,
                                False,
                            )
                    else:
                        mp3_mixer.mix_into(
                            outdata[filled : filled + take], None, -1, mp3_buf, mp3_pos, False
                        )

                self.play_cursor = s1
                filled += take
                if self.play_cursor >= buf_len and self._is_loop:
                    self.play_cursor = 0
                    self.loops_completed += 1
                    if self._preroll_each_loop and pre_len > 0:
                        self.preroll_cursor = 0

                self._anchor_in_preroll = False
                self._anchor_cursor = self.play_cursor
                self._anchor_perf = time.perf_counter()
        finally:
            self._lock.release()

    def get_smooth_playback_state(self) -> tuple[bool, int, int]:
        if not self._is_running:
            orig_pos = self._orig_start_sample + int(round(self.play_cursor * self._speed_factor))
            return False, orig_pos, self.loops_completed

        dt = max(0.0, time.perf_counter() - self._anchor_perf) if self._anchor_perf > 0 else 0.0
        extra = min(int(self.blocksize * 1.25), int(round(dt * self.sample_rate)))

        if self._anchor_in_preroll:
            pre_len = self._preroll_buf.shape[0]
            pos = max(0, min(pre_len, self._anchor_cursor + extra - self.hw_latency_samples))
            if pos < pre_len:
                return True, pos, self.loops_completed
            return False, self._orig_start_sample, self.loops_completed

        buf_len = max(1, self._track_bufs[0].shape[0] if self._track_bufs else 1)
        raw_cursor = max(0, self._anchor_cursor + extra - self.hw_latency_samples)
        scaled_pos = (raw_cursor % buf_len) if self._is_loop else min(buf_len, raw_cursor)
        orig_pos = self._orig_start_sample + int(round((scaled_pos / float(buf_len)) * self._orig_span_samples))
        return False, orig_pos, self.loops_completed

    def start(self) -> None:
        """Идемпотентный старт: в любой момент времени живёт ровно один OutputStream."""
        with self._lifecycle_lock:
            if self._stream_alive():
                # Поток уже создан (например, после естественного конца трека):
                # просто разрешаем звук - второй поток НЕ создаём.
                self._is_running = True
                return
            self._close_stream()
            self._stream = sd.OutputStream(
                device=self.device_index,
                samplerate=self.sample_rate,
                channels=2,
                dtype="float32",
                blocksize=self.blocksize,
                callback=self._audio_callback,
            )
            lat_sec = float(getattr(self._stream, "latency", 0.0) or 0.0)
            self.hw_latency_samples = max(0, int(round(lat_sec * self.sample_rate)))
            self._is_running = True
            try:
                self._stream.start()
            except Exception:
                self._close_stream()
                raise

    def stop(self) -> None:
        """Идемпотентная остановка: глушим звук и закрываем поток (можно звать всегда)."""
        with self._lifecycle_lock:
            with self._lock:
                self._is_running = False
            self._close_stream()

    def _close_stream(self) -> None:
        self._is_running = False
        st = self._stream
        self._stream = None
        if st is None:
            return
        try:
            st.stop()
        except Exception:
            pass
        try:
            st.close()
        except Exception:
            pass
