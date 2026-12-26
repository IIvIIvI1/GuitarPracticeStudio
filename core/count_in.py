from __future__ import annotations

"""B5.4: расчёт отсчёта (Count-in) и разгона петли.

Чистый модуль без Qt и sounddevice — вся «математика» отсчёта проверяется
unit-тестами без звуковой карты. Transport только исполняет готовый план.

Режимы:
  clicks  — пустой отсчёт: звучат только клики метронома;
  preroll — музыкальный разгон: такт A − 1 табулатуры вплоть до точки старта
            (если A == 1 / индекс 0 — автоматический откат на клики).

Повтор петли:
  first — разгон только на 1-м круге (далее бесшовное зацикливание);
  every — разгон на каждом круге;
  off   — без отсчёта.
"""

from dataclasses import dataclass

COUNT_IN_BAR_CHOICES = (0, 1, 2, 4)
DEFAULT_COUNT_IN_BARS = 1

MODE_NONE = "none"
MODE_CLICKS = "clicks"
MODE_PREROLL = "preroll"

LOOP_FIRST = "first"
LOOP_EVERY = "every"
LOOP_OFF = "off"

FAST_BPM = 180.0
SLOW_BPM = 60.0
MAX_FAST_BARS = 2
MAX_SLOW_CLICKS = 4
MAX_COUNT_IN_SECONDS = 12.0
PICKUP_RATIO = 0.75


def clamp_count_in_bars(value) -> int:
    """Ближайшее допустимое значение из 0 / 1 / 2 / 4 такта."""
    try:
        v = int(value)
    except (TypeError, ValueError):
        return DEFAULT_COUNT_IN_BARS
    return min(COUNT_IN_BAR_CHOICES, key=lambda c: abs(c - v))


def normalize_mode(value) -> str:
    return MODE_PREROLL if str(value or "").strip().lower() == MODE_PREROLL else MODE_CLICKS


def normalize_loop_mode(value) -> str:
    v = str(value or "").strip().lower()
    if v in (LOOP_EVERY, LOOP_OFF):
        return v
    return LOOP_FIRST


def bar_pulses(num: int, den: int) -> int:
    """Сколько ударов в такте: 6/8, 9/8, 12/8 считаем по триольным долям."""
    num = max(1, int(num or 1))
    den = max(1, int(den or 1))
    if den == 8 and num in (6, 9, 12):
        return num // 3
    return num


def _measure_tempo(measure) -> float:
    try:
        bpm = float(getattr(measure, "tempo_bpm", 0.0) or 0.0)
    except (TypeError, ValueError):
        bpm = 0.0
    return bpm if bpm > 0 else 120.0


def _measure_time_sig(measure) -> tuple[int, int]:
    ts = getattr(measure, "time_sig", None) or (4, 4)
    try:
        num, den = int(ts[0]), int(ts[1])
    except (TypeError, ValueError, IndexError):
        return 4, 4
    return max(1, num), max(1, den)


def _song_measures(song) -> list:
    tracks = getattr(song, "tracks", None) or []
    if not tracks:
        return []
    return list(getattr(tracks[0], "measures", None) or [])


def nominal_measure_samples(measure, sample_rate: int) -> int:
    num, den = _measure_time_sig(measure)
    bpm = _measure_tempo(measure)
    sr = float(max(1, int(sample_rate or 48000)))
    return max(1, int(round((60.0 / bpm) * num * (4.0 / den) * sr)))


def is_pickup_measure(measure, sample_rate: int) -> bool:
    """Затакт (неполный такт): реальная длина заметно короче номинальной."""
    try:
        dur = int(getattr(measure, "duration_sample", 0) or 0)
    except (TypeError, ValueError):
        return False
    if dur <= 0:
        return False
    nominal = nominal_measure_samples(measure, sample_rate)
    return dur < int(nominal * PICKUP_RATIO)


def measure_index_at(song, sample_pos: int) -> int:
    """Позиция такта в списке measures[0] (позиционная, а не measure.index)."""
    measures = _song_measures(song)
    if not measures:
        return 0
    pos = int(sample_pos)
    first_start = int(getattr(measures[0], "start_sample", 0) or 0)
    if pos <= first_start:
        return 0
    for i, m in enumerate(measures):
        start = int(getattr(m, "start_sample", 0) or 0)
        dur = max(1, int(getattr(m, "duration_sample", 0) or 0))
        if start <= pos < start + dur:
            return i
    return len(measures) - 1


def _full_measure_index(measures: list, idx: int, sample_rate: int) -> int:
    idx = max(0, min(int(idx), len(measures) - 1))
    if not is_pickup_measure(measures[idx], sample_rate):
        return idx
    for j in range(idx + 1, len(measures)):
        if not is_pickup_measure(measures[j], sample_rate):
            return j
    return idx


def count_in_time_sig(song, measure_idx: int, sample_rate: int | None = None) -> tuple[int, int]:
    """Размер для отсчёта: у затакта берём размер первого полного такта."""
    measures = _song_measures(song)
    if not measures:
        return 4, 4
    sr = int(sample_rate or getattr(song, "sample_rate", 48000) or 48000)
    idx = _full_measure_index(measures, measure_idx, sr)
    return _measure_time_sig(measures[idx])


def pulse_glyph(offset_beats: float, pulse_beats: float = 1.0) -> str:
    """Мягкий визуальный пульс для быстрых темпов: ● / ○ по границе крупной доли."""
    try:
        beats_left = abs(float(offset_beats))
        step = max(0.25, float(pulse_beats))
    except (TypeError, ValueError):
        return "●"
    return "●" if (int(beats_left / step) % 2 == 0) else "○"


@dataclass(frozen=True)
class CountInPlan:
    mode: str = MODE_NONE
    bars: int = 0
    clicks: int = 0
    pulse_samples: int = 0           # шаг клика в сэмплах (уже с учётом speed)
    total_samples: int = 0           # длина preroll-буфера
    beats: float = 0.0               # сколько долей отсчитывается (для UI)
    pulse_beats: float = 1.0         # 1.0 обычно, 2.0 при темпе > 180 BPM
    visual_pulse_only: bool = False  # быстрый темп: пульс вместо мелькающих цифр
    preroll_start_sample: int = 0    # окно музыкального разгона [start, end)
    preroll_end_sample: int = 0
    repeat_each_loop: bool = False   # разгон на каждом круге
    fallback_used: bool = False      # preroll при A == 0 откатился на клики


EMPTY_PLAN = CountInPlan()


def plan_count_in(
    song,
    start_sample: int,
    *,
    bars: int = DEFAULT_COUNT_IN_BARS,
    mode: str = MODE_CLICKS,
    loop_mode: str = LOOP_FIRST,
    speed: float = 1.0,
    measure_index: int | None = None,
) -> CountInPlan:
    """Собирает план отсчёта перед точкой старта / точкой A петли.

    audible_sample_pos основной песни при этом НЕ сдвигается: отсчёт живёт
    в отдельном preroll-буфере AudioOut перед телом петли.
    """
    measures = _song_measures(song)
    if not measures:
        return EMPTY_PLAN

    bars_i = clamp_count_in_bars(bars)
    loop_s = normalize_loop_mode(loop_mode)
    if bars_i <= 0 or loop_s == LOOP_OFF:
        return EMPTY_PLAN

    mode_s = normalize_mode(mode)
    try:
        spd = max(0.10, min(2.5, float(speed or 1.0)))
    except (TypeError, ValueError):
        spd = 1.0
    sr = int(getattr(song, "sample_rate", 48000) or 48000)
    start_s = max(0, int(start_sample))
    if measure_index is None:
        m0 = measure_index_at(song, start_s)
    else:
        m0 = max(0, min(int(measure_index), len(measures) - 1))
    repeat = loop_s == LOOP_EVERY
    max_total = max(1, int(MAX_COUNT_IN_SECONDS * sr))

    # --- Режим 2: музыкальный разгон по такту A − 1 ---
    if mode_s == MODE_PREROLL and m0 > 0:
        prev = measures[m0 - 1]
        cur = measures[m0]
        offset = max(0, start_s - int(getattr(cur, "start_sample", 0) or 0))
        p_start = max(0, int(getattr(prev, "start_sample", 0) or 0) + offset)
        p_end = start_s if start_s > p_start else p_start + 1
        span = max(1, p_end - p_start)
        total = min(max_total, max(1, int(round(span / spd))))
        bpm_orig = _measure_tempo(prev)
        beats = (span / float(sr)) * (bpm_orig / 60.0)
        return CountInPlan(
            mode=MODE_PREROLL,
            bars=1,
            clicks=0,
            pulse_samples=0,
            total_samples=total,
            beats=float(beats),
            pulse_beats=1.0,
            visual_pulse_only=(bpm_orig * spd) > FAST_BPM,
            preroll_start_sample=p_start,
            preroll_end_sample=p_end,
            repeat_each_loop=repeat,
            fallback_used=False,
        )

    fallback_used = mode_s == MODE_PREROLL  # A == 0 → предыдущего такта нет

    # --- Режим 1: пустой отсчёт (клики) ---
    full_i = _full_measure_index(measures, m0, sr)
    full = measures[full_i]
    num, den = _measure_time_sig(full)
    ppb_orig = bar_pulses(num, den)
    work_bpm = _measure_tempo(full) * spd

    pulse_mult = 1.0
    visual_pulse_only = False
    bars_eff = bars_i
    if work_bpm > FAST_BPM:
        pulse_mult = 2.0
        bars_eff = min(bars_i, MAX_FAST_BARS)
        visual_pulse_only = True

    ppb = max(1, int(round(ppb_orig / pulse_mult)))
    clicks = max(1, ppb * bars_eff)
    if work_bpm < SLOW_BPM and clicks > MAX_SLOW_CLICKS:
        clicks = MAX_SLOW_CLICKS

    nominal = nominal_measure_samples(full, sr)
    pulse_orig = nominal / float(ppb_orig)
    pulse_samples = max(1, int(round(pulse_orig * pulse_mult / spd)))
    total = clicks * pulse_samples
    if total > max_total:
        clicks = max(1, max_total // pulse_samples)
        total = clicks * pulse_samples

    quarter_beats_per_pulse = (num * 4.0 / den) / float(ppb_orig)
    beats = clicks * quarter_beats_per_pulse * pulse_mult

    return CountInPlan(
        mode=MODE_CLICKS,
        bars=bars_eff,
        clicks=clicks,
        pulse_samples=pulse_samples,
        total_samples=total,
        beats=float(beats),
        pulse_beats=pulse_mult,
        visual_pulse_only=visual_pulse_only,
        preroll_start_sample=0,
        preroll_end_sample=0,
        repeat_each_loop=repeat,
        fallback_used=fallback_used,
    )
