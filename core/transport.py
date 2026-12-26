from __future__ import annotations

import threading
from datetime import datetime, timezone
import numpy as np

from core.audio_out import AudioOut
from core.gp_importer import LazySongHandle
from core.models import LoopRegion, PracticeSession, Song
from core.synth_engine import SynthEngine, render_metronome_click, render_stick_click
from core.time_stretch import (
    MAX_STRETCH_SECONDS,
    MIN_SAMPLES_FOR_WSOLA,
    resample_fast,
    stretch_wsola,
)


class Transport:
    """Транспорт: мгновенные изменения громкостей + точный отсчёт под метр + WSOLA + синхронизация курсора."""

    def __init__(
        self,
        song_handle: LazySongHandle,
        audio_out: AudioOut,
        synth: SynthEngine,
        song_ref: str = "unknown",
    ) -> None:
        self.song_handle = song_handle
        self.audio = audio_out
        self.synth = synth

        self.loop: LoopRegion | None = None
        self.target_track_idx: int = 0
        self.target_gain: float = 1.0

        # Ручной сдвиг визуального курсора относительно звука (в миллисекундах).
        # Положительный сдвиг = курсор отстаёт (задерживается). Отрицательный = опережает.
        self.sync_offset_ms: int = 0

        self.metro_mode: str = "all"
        self.metro_volume: float = 0.70

        self._track_buffers_1x: list[np.ndarray] = []
        self._track_volumes: list[float] = []
        self._track_muted: list[bool] = []
        self._solo_idx: int | None = None
        self._tracks_ready: bool = False
        self._build_gen: int = 0

        self._is_playing: bool = False
        self._play_start_sample: int = 0
        self._preroll_total_samples: int = 0
        self._preroll_clicks: int = 0
        self.current_speed_factor: float = 1.0
        self.clean_passes_streak: int = 0
        self.restarts_count: int = 0

        self._stretch_cache: dict[tuple[int, int, int, float], np.ndarray] = {}
        self._stretch_cache_limit = 24
        self._is_rebuilding_buffer: bool = False
        self._rebuild_pending: bool = False
        self._pending_rebuild_args: tuple | None = None
        self._last_stretch_engine: str = "none"
        self._last_stretch_error: str = ""

        self.session = PracticeSession(
            started_at=datetime.now(timezone.utc).astimezone(),
            song_ref=song_ref,
        )

    # --- Свойства ---

    @property
    def is_playing(self) -> bool:
        if self._is_playing and not self.audio.is_running:
            self._is_playing = False
        return self._is_playing

    @property
    def is_ready(self) -> bool:
        return self._tracks_ready

    @property
    def is_rebuilding_buffer(self) -> bool:
        return self._is_rebuilding_buffer

    @property
    def metronome_enabled(self) -> bool:
        return self.metro_mode != "off"

    @metronome_enabled.setter
    def metronome_enabled(self, val: bool) -> None:
        self.set_metro_settings("all" if val else "off", self.metro_volume)

    # --- Синхронизация курсора ---

    def set_sync_offset_ms(self, ms: int) -> None:
        self.sync_offset_ms = max(-300, min(300, int(ms)))

    # --- Микшер ---

    def _compute_effective_gains(self) -> list[float]:
        gains: list[float] = []
        for i in range(len(self._track_volumes)):
            if self._solo_idx is not None and i != self._solo_idx:
                g = 0.0
            elif i < len(self._track_muted) and self._track_muted[i]:
                g = 0.0
            else:
                g = self._track_volumes[i]
            if i == self.target_track_idx:
                g *= self.target_gain
            gains.append(g)
        return gains

    def set_metro_settings(self, mode: str, volume: float) -> None:
        new_mode = mode if mode in ("all", "bar1", "off") else "all"
        new_vol = max(0.0, min(1.5, float(volume)))
        mode_changed = new_mode != self.metro_mode
        self.metro_mode = new_mode
        self.metro_volume = new_vol
        self.audio.metro_gain = 0.0 if new_mode == "off" else new_vol
        if mode_changed:
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def set_target_gain(self, gain: float) -> None:
        new_g = max(0.0, min(1.5, float(gain)))
        if abs(new_g - self.target_gain) > 1e-4:
            self.target_gain = new_g
            self.audio.set_track_gains(self._compute_effective_gains())

    def set_realtime_speed(self, speed: float) -> None:
        new_s = max(0.10, min(2.5, float(speed)))
        if abs(new_s - self.current_speed_factor) > 1e-4:
            self.current_speed_factor = new_s
            if self.loop is not None:
                self.loop.speed_factor = new_s
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def update_mixer_channel(self, track_idx: int, volume: float, muted: bool, solo: bool) -> None:
        if not (0 <= track_idx < len(self._track_volumes)):
            return
        self._track_volumes[track_idx] = max(0.0, min(1.5, float(volume)))
        self._track_muted[track_idx] = bool(muted)
        if solo:
            self._solo_idx = track_idx
        elif self._solo_idx == track_idx:
            self._solo_idx = None
        self.audio.set_track_gains(self._compute_effective_gains())

    # --- Подготовка дорожек ---

    def prepare_tracks_async(self, on_ready=None) -> None:
        self._build_gen += 1
        gen = self._build_gen
        self._tracks_ready = False

        def _worker():
            try:
                song = self.song_handle.get_song()
                buffers = self.synth.render_all_tracks_1x(song, master_gain=0.85)
                if self._build_gen != gen:
                    return
                self._track_buffers_1x = [buffers[i] for i in sorted(buffers.keys())]
                self._track_volumes = [float(tr.volume) for tr in song.tracks]
                self._track_muted = [bool(tr.is_muted) for tr in song.tracks]
                self._solo_idx = None
                self._tracks_ready = True
                self._stretch_cache.clear()
                self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=True)
                if callable(on_ready):
                    on_ready(None)
            except Exception as exc:
                self._tracks_ready = False
                if callable(on_ready):
                    on_ready(str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def clear_cache(self) -> None:
        self._stretch_cache.clear()
        self.prepare_tracks_async()

    # --- Пре-ролл ---

    @property
    def is_in_preroll(self) -> bool:
        if not self._is_playing:
            return False
        in_pre, _pos, _loops = self.audio.get_smooth_playback_state()
        return in_pre

    @property
    def preroll_beat_offset(self) -> float:
        if not self._is_playing or self._preroll_total_samples <= 0:
            return 0.0
        in_pre, pos, _loops = self.audio.get_smooth_playback_state()
        if not in_pre:
            return 0.0
        frac = pos / float(self._preroll_total_samples)
        return -float(self._preroll_clicks) * (1.0 - frac)

    @property
    def audible_sample_pos(self) -> int:
        if not self._is_playing:
            return self._play_start_sample
        in_pre, pos, loops = self.audio.get_smooth_playback_state()
        self.session.loops_run = loops
        return self._play_start_sample if in_pre else int(pos)

    @property
    def visual_sample_pos(self) -> int:
        base = self.audible_sample_pos
        try:
            sr = float(self.audio.sample_rate)
        except Exception:
            sr = 48000.0
        off = int(round(self.sync_offset_ms * sr / 1000.0))
        val = max(0, base - off)
        try:
            total = self.song_handle.get_song().total_samples() if self.song_handle is not None else 0
            if total > 0:
                val = min(val, total - 1)
        except Exception:
            pass
        return val

    # --- Метроном ---

    def _find_measure_index(self, song: Song, sample_pos: int) -> int:
        if not song.tracks:
            return 0
        for m in song.tracks[0].measures:
            if m.start_sample <= sample_pos < (m.start_sample + m.duration_sample):
                return m.index
        return max(0, len(song.tracks[0].measures) - 1)

    def _get_bar_pulse_count(self, num: int, den: int) -> int:
        num = max(1, int(num))
        den = max(1, int(den))
        if den == 8 and num in (6, 9, 12):
            return num // 3
        return num

    def _build_metro_1x_range(self, song: Song, start_s: int, end_s: int) -> np.ndarray:
        span = max(1, end_s - start_s)
        overlay = np.zeros((span, 2), dtype=np.float32)
        if not song.tracks or self.metro_mode == "off":
            return overlay

        sr = song.sample_rate
        click_acc = render_metronome_click(sr, is_accent=True)
        click_reg = render_metronome_click(sr, is_accent=False)

        for m in song.tracks[0].measures:
            m_end = m.start_sample + m.duration_sample
            if m.start_sample >= end_s or m_end <= start_s:
                continue
            num, den = m.time_sig
            pulses = self._get_bar_pulse_count(num, den)
            pulse_len = m.duration_sample / float(pulses)

            for p_i in range(pulses):
                if self.metro_mode == "bar1" and p_i > 0:
                    break
                abs_pos = int(round(m.start_sample + p_i * pulse_len))
                if start_s <= abs_pos < end_s:
                    rel_pos = abs_pos - start_s
                    clk = click_acc if p_i == 0 else click_reg
                    take = min(clk.shape[0], span - rel_pos)
                    overlay[rel_pos : rel_pos + take] += clk[:take]
        return overlay

    def _build_preroll_buffer(self, song: Song, start_s: int, use_preroll: bool, speed: float) -> tuple[np.ndarray, int]:
        if not use_preroll or not song.tracks:
            return np.zeros((0, 2), dtype=np.float32), 0
        sr = song.sample_rate
        m_idx = self._find_measure_index(song, start_s)
        measure = song.tracks[0].measures[m_idx]
        num, den = measure.time_sig
        pulses = self._get_bar_pulse_count(num, den)

        orig_pulse_samples = measure.duration_sample / float(pulses)
        scaled_step = max(1, int(round(orig_pulse_samples / max(0.10, speed))))

        offset_in_bar = max(0, start_s - measure.start_sample)
        pulses_passed = int(round(offset_in_bar / max(1.0, orig_pulse_samples)))
        clicks = pulses if pulses_passed == 0 else max(1, pulses - pulses_passed)

        total_scaled = scaled_step * clicks
        buf = np.zeros((total_scaled, 2), dtype=np.float32)
        vol = max(0.35, self.metro_volume)
        stick_first = render_stick_click(sr, is_first=True) * vol
        stick_reg = render_stick_click(sr, is_first=False) * vol

        for c in range(clicks):
            pos = c * scaled_step
            clk = stick_first if c == 0 else stick_reg
            take = min(clk.shape[0], total_scaled - pos)
            buf[pos : pos + take] += clk[:take]
        return buf, clicks

    # --- Слайсинг с WSOLA ---

    def _slice_tracks_and_metro(
        self,
        song: Song,
        start_s: int,
        end_s: int,
        speed: float,
        allow_wsola_compute: bool = True,
    ) -> tuple[list[np.ndarray], np.ndarray]:
        if not self._track_buffers_1x:
            return [], np.zeros((0, 2), dtype=np.float32)

        sr = song.sample_rate
        max_len = self._track_buffers_1x[0].shape[0]
        s0 = max(0, min(start_s, max_len - 1))
        s1 = max(s0 + 1, min(end_s, max_len))
        orig_span = s1 - s0

        metro_1x = self._build_metro_1x_range(song, s0, s1)

        if abs(speed - 1.0) < 1e-3:
            return [b[s0:s1] for b in self._track_buffers_1x], metro_1x

        target_len = max(1, int(round(orig_span / max(0.10, float(speed)))))
        use_wsola = (orig_span >= MIN_SAMPLES_FOR_WSOLA) and (
            orig_span <= int(MAX_STRETCH_SECONDS * sr)
        )

        track_bufs: list[np.ndarray] = []
        for i, b in enumerate(self._track_buffers_1x):
            sliced = b[s0:s1]
            if use_wsola:
                key = (i, s0, s1, round(float(speed), 4))
                cached = self._stretch_cache.get(key)
                if cached is not None:
                    self._last_stretch_engine = "wsola"
                    track_bufs.append(cached)
                    continue
                if allow_wsola_compute:
                    stretched, eng, err = stretch_wsola(sliced, speed, sr)
                    self._last_stretch_engine = eng
                    self._last_stretch_error = err
                    if len(self._stretch_cache) >= self._stretch_cache_limit:
                        try:
                            del self._stretch_cache[next(iter(self._stretch_cache))]
                        except Exception:
                            pass
                    self._stretch_cache[key] = stretched
                    track_bufs.append(stretched)
                    continue
            if self._last_stretch_engine != "wsola":
                self._last_stretch_engine = "resample"
            track_bufs.append(resample_fast(sliced, speed))

        if metro_1x.shape[0] == 0:
            metro_stretched = np.zeros((target_len, 2), dtype=np.float32)
        else:
            metro_stretched = resample_fast(metro_1x, speed)
            if metro_stretched.shape[0] > target_len:
                metro_stretched = metro_stretched[:target_len]
            elif metro_stretched.shape[0] < target_len:
                pad = np.zeros((target_len - metro_stretched.shape[0], 2), dtype=np.float32)
                metro_stretched = np.vstack([metro_stretched, pad])

        return track_bufs, metro_stretched

    # --- Пересборка буфера с защитой от повторного входа ---

    def _rebuild_playback_buffer_async(self, keep_pos: bool, with_preroll: bool, on_done=None) -> None:
        if not self._tracks_ready or self.song_handle is None:
            return

        if self._is_rebuilding_buffer:
            self._rebuild_pending = True
            self._pending_rebuild_args = (keep_pos, with_preroll, on_done)
            return

        self._build_gen += 1
        gen = self._build_gen
        self._is_rebuilding_buffer = True
        self._last_stretch_engine = "none"
        self._last_stretch_error = ""
        saved_sample = self.audible_sample_pos if keep_pos else None

        def _worker():
            try:
                song = self.song_handle.get_song()
                total = song.total_samples()
                if total <= 0 or self._build_gen != gen:
                    return
                if self.loop is None:
                    self.loop = LoopRegion(0, total, self.current_speed_factor, 0.05, 0)

                start_s = max(0, min(self.loop.start_sample, total - 1))
                end_s = max(start_s + 1, min(self.loop.end_sample, total))
                is_loop = (end_s - start_s) < total
                spd = self.current_speed_factor

                preroll_buf, clicks = self._build_preroll_buffer(
                    song, start_s, with_preroll and (self.loop.pre_roll_clicks > 0), spd
                )
                track_bufs, metro_buf = self._slice_tracks_and_metro(
                    song, start_s, end_s, spd, allow_wsola_compute=True
                )
                if self._build_gen != gen:
                    return

                self._preroll_total_samples = int(preroll_buf.shape[0])
                self._preroll_clicks = clicks
                self._play_start_sample = start_s
                self.audio.metro_gain = 0.0 if self.metro_mode == "off" else self.metro_volume
                self.audio.set_prepared_audio(
                    preroll_buf=preroll_buf,
                    track_bufs=track_bufs,
                    track_gains=self._compute_effective_gains(),
                    is_loop=is_loop,
                    orig_start_sample=start_s,
                    orig_span_samples=(end_s - start_s),
                    speed_factor=spd,
                    target_orig_sample=saved_sample,
                    metro_buf=metro_buf,
                )
                if callable(on_done):
                    on_done()
            finally:
                # Флаг пересборки снимаем ВСЕГДА: stop()/новая песня/play() увеличивают
                # _build_gen, иначе транспорт навсегда залипнет в «подготовке звука».
                self._is_rebuilding_buffer = False
                if self._rebuild_pending:
                    self._rebuild_pending = False
                    args = self._pending_rebuild_args
                    self._pending_rebuild_args = None
                    if args:
                        self._rebuild_playback_buffer_async(args[0], args[1], args[2])
                    else:
                        self._rebuild_playback_buffer_async(True, False)

        threading.Thread(target=_worker, daemon=True).start()

    # --- Установка петли ---

    def set_loop_measures(self, start_measure: int, end_measure: int, speed_factor: float = 1.0) -> LoopRegion:
        song = self.song_handle.get_song()
        measures = song.tracks[0].measures
        m0 = max(0, min(start_measure, len(measures) - 1))
        m1 = max(m0, min(end_measure, len(measures) - 1))
        s0 = measures[m0].start_sample
        s1 = measures[m1].start_sample + measures[m1].duration_sample
        spd = max(0.10, min(2.5, float(speed_factor)))

        if (
            self.loop is not None
            and self.loop.start_sample == s0
            and self.loop.end_sample == s1
            and abs(self.loop.speed_factor - spd) < 1e-4
            and abs(self.current_speed_factor - spd) < 1e-4
        ):
            return self.loop

        self.current_speed_factor = spd
        self.loop = LoopRegion(start_sample=s0, end_sample=s1, speed_factor=spd)
        cur = self.audible_sample_pos
        inside = self._is_playing and (s0 <= cur < s1)
        self._rebuild_playback_buffer_async(keep_pos=inside, with_preroll=False)
        return self.loop

    # --- Управление воспроизведением ---

    def seek_to_sample(self, target_sample: int) -> None:
        song = self.song_handle.get_song()
        total = song.total_samples()
        if total <= 0:
            return
        clamped = max(0, min(int(target_sample), total - 1))
        self._play_start_sample = clamped
        if self.loop is not None and (clamped < self.loop.start_sample or clamped >= self.loop.end_sample):
            self.loop = LoopRegion(0, total, self.current_speed_factor, 0.05, 0)
            self._play_start_sample = clamped
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        else:
            self.audio.seek_in_buffer(clamped)

    def preview_segment_notes(self, sample_start: int, duration_samples: int) -> None:
        """Только переносит позицию. Звук НЕ запускает: единственный вход в звук - play()."""
        if not self._is_playing and not self.audio.is_running and self._tracks_ready:
            self.seek_to_sample(sample_start)

    def play(self) -> None:
        if self._is_playing or self.audio.is_running or not self._tracks_ready:
            return
        # Отменяем любую незавершённую фоновую пересборку буфера: play() собирает
        # буфер синхронно сам, и старый воркер не должен публиковать позицию во время игры.
        self._build_gen += 1
        song = self.song_handle.get_song()
        total = song.total_samples()
        if total <= 0:
            return
        if self.loop is None:
            self.loop = LoopRegion(0, total, self.current_speed_factor, 0.05, 0)

        start_s = max(0, min(self.loop.start_sample, total - 1))
        end_s = max(start_s + 1, min(self.loop.end_sample, total))
        is_loop = (end_s - start_s) < total
        spd = self.current_speed_factor

        actual_start = self._play_start_sample if (not is_loop and start_s <= self._play_start_sample < end_s) else start_s

        preroll_buf, clicks = self._build_preroll_buffer(
            song, actual_start, self.loop.pre_roll_clicks > 0, spd
        )
        track_bufs, metro_buf = self._slice_tracks_and_metro(
            song, actual_start, end_s, spd, allow_wsola_compute=False
        )

        self._preroll_total_samples = int(preroll_buf.shape[0])
        self._preroll_clicks = clicks
        self._play_start_sample = actual_start
        self.audio.metro_gain = 0.0 if self.metro_mode == "off" else self.metro_volume
        self.audio.set_prepared_audio(
            preroll_buf=preroll_buf,
            track_bufs=track_bufs,
            track_gains=self._compute_effective_gains(),
            is_loop=is_loop,
            orig_start_sample=actual_start,
            orig_span_samples=(end_s - actual_start),
            speed_factor=spd,
            target_orig_sample=None,
            metro_buf=metro_buf,
        )
        self.audio.start()
        self._is_playing = True

    def stop(self) -> None:
        self._build_gen += 1
        if self._is_playing:
            self._play_start_sample = self.audible_sample_pos
        self._is_playing = False
        self.audio.stop()