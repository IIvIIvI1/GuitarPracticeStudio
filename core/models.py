from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Technique(Enum):
    NONE = "none"
    HAMMER_ON = "hammer_on"
    PULL_OFF = "pull_off"
    SLIDE = "slide"
    BEND = "bend"
    VIBRATO = "vibrato"
    PALM_MUTE = "palm_mute"
    DEAD_NOTE = "dead_note"
    LET_RING = "let_ring"


@dataclass(slots=True)
class Note:
    string: int
    fret: int
    start_sample: int
    duration_sample: int
    velocity: int = 100
    technique: Technique = Technique.NONE
    bend_semitones: float = 0.0  # Р-6: срез для Этапа 0/1; таймлайн бенда отложен до синтеза


@dataclass(slots=True)
class Beat:
    start_sample: int
    duration_sample: int
    notes: list[Note] = field(default_factory=list)
    is_rest: bool = False


@dataclass(slots=True)
class Measure:
    index: int
    time_sig: tuple[int, int]
    start_sample: int
    duration_sample: int
    tempo_bpm: float
    repeat_count: int = 1      # Метаданные для UI (Р-2)
    volt: int | None = None    # Метаданные для UI (Р-2)
    beats: list[Beat] = field(default_factory=list)


@dataclass(slots=True)
class SectionMark:
    """Закладка секции песни (Intro / Verse / Chorus …) — B5.3."""

    measure_index: int      # индекс такта в раскрытой аранжировке (0-based)
    title: str = ""         # «Intro», «Куплет 1», …
    letter: str = ""        # буква секции A/B/C из Guitar Pro 7+ (часто пусто)
    start_sample: int = 0   # начало такта в сэмплах


@dataclass(slots=True)
class Track:
    index: int
    name: str
    instrument_role: str
    program: int
    channel_hint: int
    volume: float = 1.0
    is_muted: bool = False
    measures: list[Measure] = field(default_factory=list)
    # Строй трека: индекс 0 = 1-я (самая высокая) струна, значения — MIDI открытых струн.
    # Пустой кортеж = «строй не задан» (используется стандартный строй по роли инструмента).
    tuning: tuple[int, ...] = ()
    # C3.2: каподастр — лад, на котором стоит каподастр (0 = без каподастра).
    # Лады в табулатуре считаются относительно каподастра, звук выше на capo полутонов.
    capo: int = 0


@dataclass(slots=True)
class Song:
    title: str = ""
    artist: str = ""
    sample_rate: int = 48000
    tracks: list[Track] = field(default_factory=list)
    is_expanded: bool = False  # Флаг разворота вольт и повторов (Р-2)
    import_warnings: list[str] = field(default_factory=list)
    sections: list[SectionMark] = field(default_factory=list)  # B5.3: маркеры секций

    def total_samples(self) -> int:
        if not self.is_expanded:
            raise RuntimeError(
                "Контракт Р-2: вызов total_samples() запрещён до разворота аранжировки (build_expanded)."
            )
        if not self.tracks:
            return 0
        return max(
            (sum(m.duration_sample for m in track.measures) for track in self.tracks),
            default=0,
        )


@dataclass(slots=True)
class LoopRegion:
    start_sample: int
    end_sample: int
    speed_factor: float = 1.0
    ramp_step: float = 0.05
    pre_roll_clicks: int = 4


@dataclass(slots=True)
class StumbleMark:
    sample_pos: int
    measure_index: int
    reason: str  # "early_stop" | "transport_pause" | "repeat_stall" (Р-10)


@dataclass(slots=True)
class PracticeSession:
    started_at: datetime
    song_ref: str
    loops_run: int = 0
    stumble_marks: list[StumbleMark] = field(default_factory=list)

@dataclass
class Exercise:
    """Сущность «Упражнение» (.gsp) — объект первого класса для ежедневной практики."""
    id: str
    title: str
    source_path: str
    source_sha256: str
    track_index: int = 0
    pass_index: int = 0
    loop_start_beat: float = 0.0
    loop_end_beat: float = 16.0
    local_bpm: int = 120
    song_bpm: int = 120
    lead_in_bars: int = 0
    part_mode: str = "full"  # "full" | "guide" | "minus"
    note: str = ""
    updated_at: str = ""

