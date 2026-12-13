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

def track_to_view_segments(song: Song, track: Track) -> tuple[list[dict], list[float], list[int]]:
    """Преобразует Track из core/models.py в формат сегментов для Minimap/ScrollTrack/Fretboard."""
    segments: list[dict] = []
    beat_offsets: list[float] = []
    sample_starts: list[int] = []

    cur_beat = 0.0
    for m in track.measures:
        num, den = m.time_sig
        bar_beats = float(num) * (4.0 / float(max(1, den)))
        m_samples = max(1, m.duration_sample)

        if not m.beats:
            segments.append({"pos": [], "duration": bar_beats, "tech": {}, "chord": "", "measure_idx": m.index})
            beat_offsets.append(cur_beat)
            sample_starts.append(m.start_sample)
            cur_beat += bar_beats
            continue

        for b in m.beats:
            dur_beats = max(0.0625, (b.duration_sample / float(m_samples)) * bar_beats)
            pos_list = []
            tech_map = {}
            for n in b.notes:
                if track.instrument_role != "drums" and 1 <= n.string <= 6:
                    pos_list.append((n.string, n.fret))
                    t_str = _TECH_SHORT.get(n.technique, "")
                    if t_str:
                        tech_map[f"{n.string}:{n.fret}"] = t_str

            segments.append({
                "pos": pos_list,
                "duration": dur_beats,
                "tech": tech_map,
                "chord": "",
                "measure_idx": m.index,
            })
            beat_offsets.append(cur_beat)
            sample_starts.append(b.start_sample)
            cur_beat += dur_beats

    return segments, beat_offsets, sample_starts

def sample_to_segment_and_beat(
    sample_pos: int, sample_starts: list[int], beat_offsets: list[float], segments: list[dict]
) -> tuple[int, float]:
    """Находит индекс активного сегмента и точную дробную позицию в долях по sample_pos транспорта."""
    if not sample_starts or not segments:
        return 0, 0.0

    # Бинарный поиск текущего сегмента по сэмплу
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
    exact_beat = beat_offsets[idx] + frac * float(segments[idx].get("duration", 1.0))
    return idx, exact_beat
