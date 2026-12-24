from __future__ import annotations

from core.models import Song, Technique, Track

_TECH_SHORT = {
    Technique.BEND: "bend",
    Technique.DEAD_NOTE: "dead",
    Technique.PALM_MUTE: "dead",
    Technique.SLIDE: "slide",
    Technique.HAMMER_ON: "hammer",
    Technique.PULL_OFF: "hammer",
}


def track_to_view_segments(song: Song, track: Track):
    """Сегменты с раздельными полями:
    duration   — длительность ноты (для хвоста блока),
    step_beats — шаг времени до следующего события (для равномерного скролла и синхронности треков)."""
    sr = int(song.sample_rate)
    is_drum = track.instrument_role == "drums"
    total_samples = song.total_samples()

    events = []  # (start_sample, measure_idx, tempo_bpm, notes_list)

    for m in track.measures:
        notes_flat = []
        for b in m.beats:
            for n in b.notes:
                notes_flat.append(n)

        if not notes_flat:
            events.append((m.start_sample, m.index, m.tempo_bpm, []))
            continue

        notes_flat.sort(key=lambda n: (n.start_sample, n.string))
        groups = []
        for n in notes_flat:
            if groups and abs(groups[-1][0].start_sample - n.start_sample) <= 1:
                groups[-1].append(n)
            else:
                groups.append([n])

        # Якорь на начало такта: если первая нота позже старта такта,
        # добавляем пустое событие, чтобы доля 0 соответствовала началу такта.
        if groups and groups[0][0].start_sample > m.start_sample + 1:
            events.append((m.start_sample, m.index, m.tempo_bpm, []))

        for grp in groups:
            start_s = int(grp[0].start_sample)
            events.append((start_s, m.index, m.tempo_bpm, grp))

    events.sort(key=lambda e: e[0])
    dedup = []
    for ev in events:
        if dedup and dedup[-1][0] == ev[0]:
            if not dedup[-1][3] and ev[3]:
                dedup[-1] = ev
        else:
            dedup.append(ev)
    events = dedup

    segments = []
    beat_offsets = []
    sample_starts = []
    cur_beat = 0.0

    for i, (start_s, measure_idx, tempo_bpm, grp) in enumerate(events):
        next_start = events[i + 1][0] if (i + 1) < len(events) else max(start_s + 1, total_samples)
        gap_samples = max(1, next_start - start_s)
        tempo = float(tempo_bpm) if tempo_bpm and tempo_bpm > 0 else 120.0
        step_beats = max(0.0625, gap_samples / float(sr) * (tempo / 60.0))

        if grp:
            max_note_end = max(int(n.start_sample + n.duration_sample) for n in grp)
            note_dur_samples = max(1, max_note_end - start_s)
        else:
            note_dur_samples = gap_samples
        note_dur_beats = max(0.0625, note_dur_samples / float(sr) * (tempo / 60.0))

        pos_list = []
        tech_map = {}
        for n in grp:
            if is_drum:
                st = max(1, min(6, int(n.string)))
                fr = int(n.fret)
                if not (27 <= fr <= 87):
                    fr = 0
                pos_list.append((st, fr))
            else:
                if 1 <= n.string <= 6:
                    pos_list.append((n.string, n.fret))
                    t_str = _TECH_SHORT.get(n.technique, "")
                    if t_str:
                        tech_map[f"{n.string}:{n.fret}"] = t_str

        segments.append({
            "pos": pos_list,
            "duration": note_dur_beats,
            "step_beats": step_beats,
            "tech": tech_map,
            "chord": "",
            "measure_idx": measure_idx,
            "note_refs": list(grp),
        })
        beat_offsets.append(cur_beat)
        sample_starts.append(start_s)
        cur_beat += step_beats

    return segments, beat_offsets, sample_starts


def sample_to_segment_and_beat(
    sample_pos: int, sample_starts: list[int], beat_offsets: list[float], segments: list[dict]
) -> tuple[int, float]:
    if not sample_starts or not segments:
        return 0, 0.0

    lo, hi = 0, len(sample_starts) - 1
    idx = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if sample_starts[mid] <= sample_pos:
            idx = mid
            lo = mid + 1
        else:
            hi = mid - 1

    s0 = sample_starts[idx]
    s1 = sample_starts[idx + 1] if (idx + 1) < len(sample_starts) else (s0 + 1)
    span = max(1, s1 - s0)
    frac = max(0.0, min(1.0, (sample_pos - s0) / float(span)))
    step_b = float(segments[idx].get("step_beats", segments[idx].get("duration", 1.0)))
    exact_beat = beat_offsets[idx] + frac * step_b
    return idx, exact_beat