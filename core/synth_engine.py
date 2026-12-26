from __future__ import annotations

import os
import numpy as np

from core.models import Note, Song, Technique, Track

GUITAR_OPEN_MIDI = (64, 59, 55, 50, 45, 40, 35)
BASS_OPEN_MIDI = (43, 38, 33, 28, 23, 18)
DRUM_STRING_MAP = {1: 36, 2: 38, 3: 42, 4: 46, 5: 50, 6: 43}

def note_to_midi(track: Track, note: Note) -> int:
    if track.instrument_role == "drums":
        fr = int(note.fret)
        if 27 <= fr <= 87:
            return fr
        return DRUM_STRING_MAP.get(int(note.string), 36)
    s_idx = max(0, int(note.string) - 1)
    tuning = tuple(getattr(track, "tuning", ()) or ())
    if tuning and 0 <= s_idx < len(tuning) and int(tuning[s_idx]) > 0:
        # Реальный строй трека из файла (дроп-D, бас C-G-D-A-E-B, 7-струнка …)
        base = int(tuning[s_idx])
    elif track.instrument_role == "bass":
        base = BASS_OPEN_MIDI[min(s_idx, len(BASS_OPEN_MIDI) - 1)]
    else:
        base = GUITAR_OPEN_MIDI[min(s_idx, len(GUITAR_OPEN_MIDI) - 1)]
    # C3.2: каподастр поднимает строй на capo полутонов (лады считаются от каподастра)
    capo = int(getattr(track, "capo", 0) or 0)
    return max(24, min(108, base + capo + int(note.fret)))

def apply_loop_crossfade(stereo_buf: np.ndarray, sample_rate: int) -> np.ndarray:
    """Equal-power кроссфейд (10 мс) без провала громкости на стыке петли."""
    total = stereo_buf.shape[0]
    xfade = 480 if sample_rate == 48000 else max(1, int(round(sample_rate * 0.01)))
    if total < xfade * 3:
        return stereo_buf
    ramp = np.linspace(0.0, 1.0, xfade, dtype=np.float32)[:, None]
    fade_in = np.sqrt(ramp)
    fade_out = np.sqrt(1.0 - ramp)
    head = stereo_buf[:xfade].copy()
    tail = stereo_buf[-xfade:].copy()
    stereo_buf[:xfade] = head * fade_in + tail * fade_out
    stereo_buf[-xfade:] = tail * fade_out + head * fade_in
    return stereo_buf

def render_stick_click(sample_rate: int, is_first: bool = False) -> np.ndarray:
    """Сухой деревянный удар барабанных палочек для вступительного отсчёта."""
    dur_samples = max(1, int(round(sample_rate * 0.022)))
    t = np.arange(dur_samples, dtype=np.float32) / float(sample_rate)
    body = 0.65 * np.sin(2.0 * np.pi * 1850.0 * t) + 0.35 * np.sin(2.0 * np.pi * 3120.0 * t)
    env = np.minimum(1.0, t / 0.0008) * np.exp(-t * 185.0)
    amp = 0.54 if is_first else 0.44
    mono = (body * env * amp).astype(np.float32)
    return np.column_stack((mono, mono))

def render_metronome_click(sample_rate: int, is_accent: bool = False) -> np.ndarray:
    """Метроном с читаемой первой долей такта."""
    dur_samples = max(1, int(round(sample_rate * 0.026)))
    t = np.arange(dur_samples, dtype=np.float32) / float(sample_rate)
    if is_accent:
        wave = 0.72 * np.sin(2.0 * np.pi * 1320.0 * t) + 0.28 * np.sin(2.0 * np.pi * 2640.0 * t)
        amp, decay = 0.42, 115.0
    else:
        wave = np.sin(2.0 * np.pi * 880.0 * t)
        amp, decay = 0.24, 145.0
    env = np.minimum(1.0, t / 0.0015) * np.exp(-t * decay)
    mono = (wave * env * amp).astype(np.float32)
    return np.column_stack((mono, mono))
def _karplus_strong_pluck(
    midi_note: int,
    dur_samples: int,
    sample_rate: int,
    velocity: int = 95,
    technique: Technique = Technique.NONE,
    bend_semitones: float = 0.0,
    is_bass: bool = False,
) -> np.ndarray:
    n_samples = max(64, int(dur_samples))
    freq = 440.0 * (2.0 ** ((midi_note - 69) / 12.0))
    if bend_semitones > 0.0:
        freq *= 2.0 ** (min(4.0, bend_semitones) / 12.0)

    period = max(2, int(round(sample_rate / max(27.5, freq))))
    rng = np.random.default_rng(seed=(midi_note * 131 + period))
    exc = rng.uniform(-1.0, 1.0, size=period).astype(np.float32)
    for _ in range(3 if is_bass else 1):
        exc = 0.5 * (exc + np.roll(exc, 1))

    if technique == Technique.DEAD_NOTE:
        decay = 0.90
        n_samples = min(n_samples, int(sample_rate * 0.12))
    elif technique == Technique.PALM_MUTE:
        decay = 0.965
    else:
        decay = 0.9965 if is_bass else 0.9945

    out = np.zeros(n_samples, dtype=np.float32)
    ring = exc.copy()
    idx = 0
    for i in range(n_samples):
        nxt = (idx + 1) % period
        val = decay * 0.5 * (ring[idx] + ring[nxt])
        out[i] = ring[idx]
        ring[idx] = val
        idx = nxt

    tail_len = min(n_samples, max(1, int(sample_rate * 0.015)))
    out[-tail_len:] *= np.linspace(1.0, 0.0, tail_len, dtype=np.float32)
    gain = (max(1, min(127, velocity)) / 127.0) * (0.42 if is_bass else 0.32)
    return out * gain

def _render_karplus_region(
    song: Song,
    start_sample: int,
    end_sample: int,
    speed_factor: float,
    solo_track_idx: int | None = None,
    include_tracks: set[int] | None = None,
    ignore_track_gain: bool = False,
) -> np.ndarray:
    sr = song.sample_rate
    orig_len = max(1, end_sample - start_sample)
    target_len = max(1, int(round(orig_len / max(0.10, speed_factor))))
    mix = np.zeros((target_len, 2), dtype=np.float32)

    for track in song.tracks:
        if include_tracks is not None and track.index not in include_tracks:
            continue
        if not ignore_track_gain:
            if track.is_muted or (solo_track_idx is not None and track.index != solo_track_idx):
                continue
        if track.instrument_role == "drums":
            continue

        is_bass = track.instrument_role == "bass"
        tr_vol = 1.0 if ignore_track_gain else float(track.volume)
        pan = 0.0 if is_bass else (-0.22 if track.index % 2 == 0 else 0.22)
        gain_l, gain_r = tr_vol * (1.0 - max(0.0, pan)), tr_vol * (1.0 + min(0.0, pan))

        for m in track.measures:
            if m.start_sample >= end_sample or (m.start_sample + m.duration_sample) <= start_sample:
                continue
            for beat in m.beats:
                if beat.is_rest or not beat.notes:
                    continue
                for note in beat.notes:
                    n_end = note.start_sample + note.duration_sample
                    if note.start_sample >= end_sample or n_end <= start_sample:
                        continue
                    rel_start = max(0, note.start_sample - start_sample)
                    scaled_start = int(round(rel_start / speed_factor))
                    scaled_dur = max(64, int(round(note.duration_sample / speed_factor)))
                    if scaled_start >= target_len:
                        continue
                    wave = _karplus_strong_pluck(
                        note_to_midi(track, note), scaled_dur, sr, note.velocity, note.technique, note.bend_semitones, is_bass
                    )
                    take = min(len(wave), target_len - scaled_start)
                    mix[scaled_start : scaled_start + take, 0] += wave[:take] * gain_l
                    mix[scaled_start : scaled_start + take, 1] += wave[:take] * gain_r
    return mix
def _render_tsf_region(
    song: Song,
    sf2_path: str,
    start_sample: int,
    end_sample: int,
    speed_factor: float,
    solo_track_idx: int | None = None,
    include_tracks: set[int] | None = None,
    ignore_track_gain: bool = False,
) -> np.ndarray:
    """Оффлайн-рендер указанного набора дорожек через TinySoundFont."""
    import tinysoundfont

    sr = song.sample_rate
    orig_len = max(1, end_sample - start_sample)
    target_len = max(1, int(round(orig_len / max(0.10, speed_factor))))

    synth = tinysoundfont.Synth(samplerate=sr)
    sfid = synth.sfload(sf2_path)
    synth.gain = 0.72

    events: list[tuple[int, int, str, int, int, int]] = []
    for track in song.tracks:
        if include_tracks is not None and track.index not in include_tracks:
            continue
        if not ignore_track_gain:
            if track.is_muted or (solo_track_idx is not None and track.index != solo_track_idx):
                continue

        is_drum = track.instrument_role == "drums"
        ch = 9 if is_drum else (track.index if track.index < 9 else min(15, track.index + 1))
        bank = 128 if is_drum else 0
        prog = 0 if is_drum else max(0, min(127, int(track.program)))

        # Если парсер не заполнил program (0 = рояль), подставляем по роли/имени трека
        if not is_drum and prog == 0:
            role = (getattr(track, "instrument_role", "") or "").lower()
            name = (getattr(track, "name", "") or "").lower()
            if role == "bass" or "bass" in name or "бас" in name:
                prog = 33   # Electric Bass (finger)
            elif "guitar" in name or "гитар" in name or role in ("guitar", "lead", "rhythm"):
                prog = 25   # Acoustic Guitar (steel); при желании 27/29
            is_drum = track.instrument_role == "drums"
            ch = 9 if is_drum else (track.index if track.index < 9 else min(15, track.index + 1))
            bank = 128 if is_drum else 0
            prog = 0 if is_drum else max(0, min(127, int(track.program)))
        try:
            synth.program_select(ch, sfid, bank, prog)
        except Exception:
            pass


        tr_vol = 1.0 if ignore_track_gain else float(track.volume)
        synth.control_change(ch, 7, max(0, min(127, int(tr_vol * 115))))
        if not is_drum:
            synth.pitchbend_range(ch, 2.0)
            synth.pitchbend(ch, 8192)

        for m in track.measures:
            if m.start_sample >= end_sample or (m.start_sample + m.duration_sample) <= start_sample:
                continue
            for beat in m.beats:
                if beat.is_rest or not beat.notes:
                    continue
                for note in beat.notes:
                    n_end = note.start_sample + note.duration_sample
                    if note.start_sample >= end_sample or n_end <= start_sample:
                        continue
                    rel_start = max(0, note.start_sample - start_sample)
                    on_pos = int(round(rel_start / speed_factor))
                    off_pos = min(target_len - 1, on_pos + max(32, int(round(note.duration_sample / speed_factor))))
                    if on_pos >= target_len:
                        continue
                    midi = note_to_midi(track, note)
                    vel = 48 if note.technique == Technique.DEAD_NOTE else max(1, min(127, note.velocity))
                    bend_val = 8192
                    if note.technique == Technique.BEND and note.bend_semitones > 0:
                        bend_val = min(16383, int(8192 + (min(2.0, note.bend_semitones) / 2.0) * 8191))
                    if not is_drum:
                        events.append((on_pos, 1, "bend", ch, bend_val, 0))
                    events.append((on_pos, 2, "on", ch, midi, vel))
                    events.append((off_pos, 0, "off", ch, midi, 0))

    events.sort(key=lambda e: (e[0], e[1]))
    mix = np.zeros((target_len, 2), dtype=np.float32)
    cursor, ev_idx, total_ev = 0, 0, len(events)

    while cursor < target_len:
        next_pos = max(cursor, min(target_len, events[ev_idx][0] if ev_idx < total_ev else target_len))
        if next_pos > cursor:
            raw = synth.generate(next_pos - cursor)
            mix[cursor:next_pos] = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)
            cursor = next_pos
        while ev_idx < total_ev and events[ev_idx][0] <= cursor:
            _pos, _prio, act, ch, a1, a2 = events[ev_idx]
            if act == "on":
                synth.noteon(ch, a1, a2)
            elif act == "off":
                synth.noteoff(ch, a1)
            elif act == "bend":
                synth.pitchbend(ch, a1)
            ev_idx += 1

    return mix
class SynthEngine:
    """Оффлайн-синтезатор с раздельным рендером target/backing слоёв."""

    def __init__(self, user_bank_path: str | None = None) -> None:
        self.user_bank_path = user_bank_path
        self.auto_balance: bool = True   # авто-выравнивание громкости треков

    def set_user_bank(self, path: str | None) -> None:
        self.user_bank_path = path

    def _has_valid_sf2(self) -> bool:
        p = self.user_bank_path
        if not p or not os.path.isfile(p) or os.path.getsize(p) < 50_000:
            return False
        try:
            with open(p, "rb") as f:
                head = f.read(12)
            return len(head) >= 12 and head[0:4] == b"RIFF" and head[8:12] == b"sfbk"
        except OSError:
            return False

    def _auto_balance_track(self, tr, buf: np.ndarray) -> None:
        """Выравнивает RMS одного мелодического трека (поэлементный расчёт, C0)."""
        target_rms = 0.09
        peak_limit = 0.90
        if buf is None or buf.size == 0:
            return
        if tr.instrument_role == "drums":
            return
        mono = buf.mean(axis=1) if buf.ndim == 2 else buf
        active = np.abs(mono) > 1e-4
        if int(active.sum()) < 100:
            return
        rms = float(np.sqrt((mono[active] ** 2).mean()))
        if rms < 1e-5:
            return
        gain = target_rms / rms
        peak = float(np.abs(buf).max())
        if peak > 1e-5:
            # не даём пику уйти выше peak_limit
            gain = min(gain, peak_limit / peak)
        gain = max(0.25, min(6.0, gain))
        np.multiply(buf, float(gain), out=buf)

    def _auto_balance(self, buffers: dict[int, np.ndarray], song: Song) -> None:
        """Выравнивает RMS мелодических треков к общему уровню с учётом пиков."""
        for tr in song.tracks:
            buf = buffers.get(tr.index)
            if buf is None or buf.size == 0:
                continue
            self._auto_balance_track(tr, buf)
            
    def render_split_layers(
        self,
        song: Song,
        start_sample: int,
        end_sample: int,
        target_track_idx: int,
        speed_factor: float = 1.0,
        master_gain: float = 0.85,
        crossfade_loop: bool = True,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Возвращает синхронные PCM-слои (target_buf, backing_buf) строго длины L = B - A без сдвига атаки."""
        all_indices = {t.index for t in song.tracks}
        target_set = {target_track_idx} if target_track_idx in all_indices else set()
        backing_set = all_indices - target_set

        if self._has_valid_sf2():
            t_buf = _render_tsf_region(
                song, self.user_bank_path, start_sample, end_sample, speed_factor,  # type: ignore[arg-type]
                include_tracks=target_set, ignore_track_gain=True,
            )
            b_buf = _render_tsf_region(
                song, self.user_bank_path, start_sample, end_sample, speed_factor,  # type: ignore[arg-type]
                include_tracks=backing_set, ignore_track_gain=False,
            )
        else:
            t_buf = _render_karplus_region(
                song, start_sample, end_sample, speed_factor,
                include_tracks=target_set, ignore_track_gain=True,
            )
            b_buf = _render_karplus_region(
                song, start_sample, end_sample, speed_factor,
                include_tracks=backing_set, ignore_track_gain=False,
            )

        t_buf *= float(master_gain)
        b_buf *= float(master_gain)
        return t_buf, b_buf

    def render_loop_region(
        self,
        song: Song,
        start_sample: int,
        end_sample: int,
        speed_factor: float = 1.0,
        solo_track_idx: int | None = None,
        master_gain: float = 0.85,
        crossfade_loop: bool = True,
    ) -> np.ndarray:
        """Совместимый метод единого рендера (для предпрослушивания и тестов)."""
        if self._has_valid_sf2():
            buf = _render_tsf_region(song, self.user_bank_path, start_sample, end_sample, speed_factor, solo_track_idx)  # type: ignore[arg-type]
        else:
            buf = _render_karplus_region(song, start_sample, end_sample, speed_factor, solo_track_idx)
        buf *= float(master_gain)
        np.tanh(buf, out=buf)
        if crossfade_loop:
            apply_loop_crossfade(buf, song.sample_rate)
        return buf
    
    def render_all_tracks_streaming(
        self,
        song: Song,
        master_gain: float = 0.85,
        on_track=None,
    ) -> None:
        """Потоковый рендер: по одному треку за раз, без «N треков в памяти» (C0).

        Готовый буфер сразу отдаётся в on_track(track_index, buf): вызывающий код
        (Transport) подмешивает трек с учётом громкости/мьюта и освобождает его
        (del buf). Пик памяти: 1 трек + служебные данные.
        Автобаланс применяется к треку сразу же (он поэлементный), поэтому
        результат совпадает с render_all_tracks_1x бит-в-бит.
        """
        total = song.total_samples()
        if total <= 0:
            return

        if self._has_valid_sf2():
            import tinysoundfont

            synth = tinysoundfont.Synth(samplerate=song.sample_rate)
            sfid = synth.sfload(self.user_bank_path)
            try:
                for tr in song.tracks:
                    buf = self._render_tsf_single_with_synth(song, synth, sfid, total, tr.index)
                    buf *= float(master_gain)
                    if self.auto_balance:
                        self._auto_balance_track(tr, buf)
                    if callable(on_track):
                        on_track(tr.index, buf)
                    del buf
            finally:
                try:
                    synth.delsynth()
                except Exception:
                    pass
        else:
            for tr in song.tracks:
                buf = _render_karplus_region(
                    song, 0, total, speed_factor=1.0,
                    include_tracks={tr.index}, ignore_track_gain=True,
                )
                buf *= float(master_gain)
                if self.auto_balance:
                    self._auto_balance_track(tr, buf)
                if callable(on_track):
                    on_track(tr.index, buf)
                del buf

    def render_all_tracks_1x(self, song: Song, master_gain: float = 0.85) -> dict[int, np.ndarray]:
        """Обратно совместимая обёртка: собирает dict[track_index, buf] из streaming-рендера."""
        result: dict[int, np.ndarray] = {}

        def _collect(track_index: int, buf: np.ndarray) -> None:
            result[track_index] = buf

        self.render_all_tracks_streaming(song, master_gain=master_gain, on_track=_collect)
        return result

    def _render_tsf_single_with_synth(self, song: Song, synth, sfid, target_len: int, track_index: int) -> np.ndarray:
        """Рендер одной дорожки через уже загруженный Synth (без повторного sfload)."""
        events: list[tuple[int, int, str, int, int, int]] = []
        for track in song.tracks:
            if track.index != track_index:
                continue
            is_drum = track.instrument_role == "drums"
            ch = 9 if is_drum else (track.index if track.index < 9 else min(15, track.index + 1))
            bank = 128 if is_drum else 0
            prog = 0 if is_drum else max(0, min(127, int(track.program)))

            try:
                synth.program_select(ch, sfid, bank, prog)
            except Exception:
                try:
                    synth.program_select(ch, sfid, 0, 0)
                except Exception:
                    pass

            synth.control_change(ch, 7, 115)
            if not is_drum:
                synth.pitchbend_range(ch, 2.0)
                synth.pitchbend(ch, 8192)

            for m in track.measures:
                for beat in m.beats:
                    if beat.is_rest or not beat.notes:
                        continue
                    for note in beat.notes:
                        on_pos = max(0, int(note.start_sample))
                        off_pos = min(target_len - 1, on_pos + max(32, int(note.duration_sample)))
                        if on_pos >= target_len:
                            continue
                        midi = note_to_midi(track, note)
                        vel = 48 if note.technique == Technique.DEAD_NOTE else max(1, min(127, note.velocity))
                        bend_val = 8192
                        if note.technique == Technique.BEND and note.bend_semitones > 0:
                            bend_val = min(16383, int(8192 + (min(2.0, note.bend_semitones) / 2.0) * 8191))
                        if not is_drum:
                            events.append((on_pos, 1, "bend", ch, bend_val, 0))
                        events.append((on_pos, 2, "on", ch, midi, vel))
                        events.append((off_pos, 0, "off", ch, midi, 0))

        events.sort(key=lambda e: (e[0], e[1]))
        mix = np.zeros((target_len, 2), dtype=np.float32)
        cursor, ev_idx, total_ev = 0, 0, len(events)
        while cursor < target_len:
            next_pos = max(cursor, min(target_len, events[ev_idx][0] if ev_idx < total_ev else target_len))
            if next_pos > cursor:
                raw = synth.generate(next_pos - cursor)
                mix[cursor:next_pos] = np.frombuffer(raw, dtype=np.float32).reshape(-1, 2)
                cursor = next_pos
            while ev_idx < total_ev and events[ev_idx][0] <= cursor:
                _pos, _prio, act, ch, a1, a2 = events[ev_idx]
                if act == "on":
                    synth.noteon(ch, a1, a2)
                elif act == "off":
                    synth.noteoff(ch, a1)
                elif act == "bend":
                    synth.pitchbend(ch, a1)
                ev_idx += 1
        return mix