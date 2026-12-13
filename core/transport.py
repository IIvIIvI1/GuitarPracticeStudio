from __future__ import annotations

import threading
from datetime import datetime, timezone
import numpy as np

from core.audio_out import AudioOut
from core.gp_importer import LazySongHandle
from core.models import LoopRegion, PracticeSession, Song
from core.synth_engine import SynthEngine, render_metronome_click, render_stick_click


class Transport:
    """Транспорт: мгновенные изменения громкостей/Mute/Solo без фоновых потоков + точный отсчёт под метр."""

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

        self.metro_mode: str = "all"  # "all" | "bar1" | "off"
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

        self.session = PracticeSession(
            started_at=datetime.now(timezone.utc).astimezone(),
            song_ref=song_ref,
        )

    @property
    def is_playing(self) -> bool:
        if self._is_playing and not self.audio.is_running:
            self._is_playing = False
        return self._is_playing

    @property
    def is_ready(self) -> bool:
        return self._tracks_ready

    @property
    def metronome_enabled(self) -> bool:
        return self.metro_mode != "off"

    @metronome_enabled.setter
    def metronome_enabled(self, val: bool) -> None:
        self.set_metro_settings("all" if val else "off", self.metro_volume)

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
        # Мгновенное обновление весов в AudioOut без запуска потоков и без фризов
        self.audio.set_track_gains(self._compute_effective_gains())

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
                if callable(on_ready):
                    on_ready(None)
            except Exception as exc:
                self._tracks_ready = False
                if callable(on_ready):
                    on_ready(str(exc))

        threading.Thread(target=_worker, daemon=True).start()

    def clear_cache(self) -> None:
        self.prepare_tracks_async()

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

    def _slice_tracks_and_metro(self, song: Song, start_s: int, end_s: int, speed: float) -> tuple[list[np.ndarray], np.ndarray]:
        if not self._track_buffers_1x:
            return [], np.zeros((0, 2), dtype=np.float32)

        max_len = self._track_buffers_1x[0].shape[0]
        s0 = max(0, min(start_s, max_len - 1))
        s1 = max(s0 + 1, min(end_s, max_len))
        orig_span = s1 - s0

        metro_1x = self._build_metro_1x_range(song, s0, s1)
        if abs(speed - 1.0) < 1e-3:
            return [b[s0:s1] for b in self._track_buffers_1x], metro_1x

        target_len = max(1, int(round(orig_span / max(0.10, speed))))
        idx = np.minimum(orig_span - 1, (np.arange(target_len, dtype=np.int64) * orig_span) // target_len)
        return [b[s0:s1][idx] for b in self._track_buffers_1x], metro_1x[idx]

    def _rebuild_playback_buffer_async(self, keep_pos: bool, with_preroll: bool, on_done=None) -> None:
        if not self._tracks_ready or self.song_handle is None:
            return
        self._build_gen += 1
        gen = self._build_gen
        saved_sample = self.audible_sample_pos if keep_pos else None

        def _worker():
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
            track_bufs, metro_buf = self._slice_tracks_and_metro(song, start_s, end_s, spd)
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

        threading.Thread(target=_worker, daemon=True).start()

    def set_loop_measures(self, start_measure: int, end_measure: int, speed_factor: float = 1.0) -> LoopRegion:
        song = self.song_handle.get_song()
        measures = song.tracks[0].measures
        m0 = max(0, min(start_measure, len(measures) - 1))
        m1 = max(m0, min(end_measure, len(measures) - 1))
        s0 = measures[m0].start_sample
        s1 = measures[m1].start_sample + measures[m1].duration_sample
        self.current_speed_factor = max(0.10, min(2.5, float(speed_factor)))
        self.loop = LoopRegion(start_sample=s0, end_sample=s1, speed_factor=self.current_speed_factor)
        cur = self.audible_sample_pos
        inside = self._is_playing and (s0 <= cur < s1)
        self._rebuild_playback_buffer_async(keep_pos=inside, with_preroll=False)
        return self.loop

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
        if not self._is_playing and self._tracks_ready:
            self.seek_to_sample(sample_start)

    def play(self) -> None:
        if self._is_playing or not self._tracks_ready:
            return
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
        track_bufs, metro_buf = self._slice_tracks_and_metro(song, actual_start, end_s, spd)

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
        self._is_playing = True
        self.audio.start()

    def stop(self) -> None:
        self._build_gen += 1
        if self._is_playing:
            self._play_start_sample = self.audible_sample_pos
        self._is_playing = False
        self.audio.stop()
