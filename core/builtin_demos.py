from __future__ import annotations

from core.models import Beat, Measure, Note, Song, Technique, Track

DEMO_CATALOG: list[tuple[str, str, str, float]] = [
    ("chromatic_1234", "Хроматика", "1. Хроматическая разминка 1–2–3–4", 90.0),
    ("spider_1324", "Хроматика", "2. Координация «Паук» (1–3–2–4)", 85.0),
    ("penta_box1", "Пентатоника", "3. Бокс 1 Пентатоники Am (5 лад)", 100.0),
    ("penta_all5", "Пентатоника", "4. Все 5 боксов Пентатоники Am (сквозной гриф)", 95.0),
    ("blues_scale", "Блюз", "5. Блюзовый лад Am с blue-note (♭5)", 92.0),
    ("etude_arpeggio", "Этюды", "6. Этюд №1: Арпеджио Em – Am – H7 – Em", 105.0),
    ("etude_malaguena", "Этюды", "7. Этюд №2: Испанский мотив (Malagueña)", 115.0),
]

class _DemoSongHandle:
    """Лёгкая обёртка для встроенных упражнений, совместимая с LazySongHandle."""

    def __init__(self, builder, sample_rate: int) -> None:
        self._builder = builder
        self.sample_rate = int(sample_rate)
        self._song: Song = self._builder(self.sample_rate)

    def get_song(self) -> Song:
        return self._song

    def rebuild_for_samplerate(self, new_sample_rate: int) -> None:
        self.sample_rate = int(new_sample_rate)
        self._song = self._builder(self.sample_rate)

def _build_song_from_bars(title: str, bpm: float, bars_data: list[list[tuple[int, int, int]]], sample_rate: int = 48000) -> Song:
    sec_per_beat = 60.0 / float(bpm)
    samples_per_16th = int(round((sec_per_beat / 4.0) * sample_rate))

    measures: list[Measure] = []
    cur_sample = 0
    for m_idx, bar in enumerate(bars_data):
        beats: list[Beat] = []
        bar_start = cur_sample
        for st, fr, dur_16 in bar:
            dur_s = max(1, dur_16 * samples_per_16th)
            notes: list[Note] = []
            is_rest = not (1 <= st <= 6 and fr >= 0)
            if not is_rest:
                notes.append(
                    Note(
                        string=st,
                        fret=fr,
                        start_sample=cur_sample,
                        duration_sample=dur_s,
                        velocity=98,
                        technique=Technique.NONE,
                    )
                )
            beats.append(Beat(start_sample=cur_sample, duration_sample=dur_s, notes=notes, is_rest=is_rest))
            cur_sample += dur_s

        measures.append(
            Measure(
                index=m_idx,
                time_sig=(4, 4),
                start_sample=bar_start,
                duration_sample=max(1, cur_sample - bar_start),
                tempo_bpm=float(bpm),
                beats=beats,
            )
        )

    track = Track(
        index=0,
        name="Lead Guitar (Etude)",
        instrument_role="guitar",
        program=27,
        channel_hint=0,
        volume=1.0,
        is_muted=False,
        measures=measures,
    )
    return Song(
        title=title,
        artist="Guitar Practice Studio",
        sample_rate=sample_rate,
        tracks=[track],
        is_expanded=True,
        import_warnings=[],
    )

def create_builtin_demo_handle(demo_id: str, sample_rate: int = 48000) -> _DemoSongHandle:
    if demo_id == "spider_1324":
        title, bpm = "Координация «Паук» (1–3–2–4)", 85.0
        bars = [
            [(6, 5, 2), (6, 7, 2), (6, 6, 2), (6, 8, 2), (5, 5, 2), (5, 7, 2), (5, 6, 2), (5, 8, 2)],
            [(4, 5, 2), (4, 7, 2), (4, 6, 2), (4, 8, 2), (3, 5, 2), (3, 7, 2), (3, 6, 2), (3, 8, 2)],
            [(2, 5, 2), (2, 7, 2), (2, 6, 2), (2, 8, 2), (1, 5, 2), (1, 7, 2), (1, 6, 2), (1, 8, 2)],
            [(1, 8, 2), (1, 6, 2), (1, 7, 2), (1, 5, 2), (2, 8, 2), (2, 6, 2), (2, 7, 2), (2, 5, 4)],
        ]
    elif demo_id == "penta_box1":
        title, bpm = "Бокс 1 Пентатоники Am (5 лад)", 100.0
        bars = [
            [(6, 5, 2), (6, 8, 2), (5, 5, 2), (5, 7, 2), (4, 5, 2), (4, 7, 2), (3, 5, 2), (3, 7, 2)],
            [(2, 5, 2), (2, 8, 2), (1, 5, 2), (1, 8, 2), (1, 5, 2), (2, 8, 2), (2, 5, 2), (3, 7, 2)],
            [(3, 5, 2), (4, 7, 2), (4, 5, 2), (5, 7, 2), (5, 5, 2), (6, 8, 2), (6, 5, 2), (5, 7, 2)],
            [(3, 7, 4), (2, 8, 4), (1, 8, 8)],
        ]
    elif demo_id == "penta_all5":
        title, bpm = "Все 5 боксов Пентатоники Am (сквозной гриф)", 95.0
        bars = [
            [(6, 3, 2), (6, 5, 2), (5, 3, 2), (5, 5, 2), (4, 5, 2), (4, 7, 2), (3, 5, 2), (3, 7, 2)],
            [(2, 8, 2), (2, 10, 2), (1, 8, 2), (1, 10, 2), (1, 12, 2), (2, 13, 2), (3, 12, 2), (4, 12, 2)],
            [(4, 14, 2), (3, 14, 2), (2, 13, 2), (2, 15, 2), (1, 15, 2), (1, 12, 2), (2, 13, 2), (3, 14, 2)],
            [(4, 14, 2), (4, 12, 2), (5, 12, 2), (5, 10, 2), (6, 10, 2), (6, 8, 2), (6, 5, 4)],
        ]
    elif demo_id == "blues_scale":
        title, bpm = "Блюзовый лад Am с blue-note (♭5)", 92.0
        bars = [
            [(6, 5, 2), (6, 8, 2), (5, 5, 2), (5, 6, 2), (5, 7, 2), (4, 5, 2), (4, 7, 2), (3, 5, 2)],
            [(3, 7, 2), (3, 8, 2), (2, 5, 2), (2, 8, 2), (1, 5, 2), (1, 8, 2), (2, 8, 2), (2, 5, 2)],
            [(3, 8, 2), (3, 7, 2), (3, 5, 2), (4, 7, 2), (4, 5, 2), (5, 7, 2), (5, 6, 2), (5, 5, 2)],
            [(6, 8, 2), (6, 5, 2), (5, 7, 4), (4, 7, 8)],
        ]
    elif demo_id == "etude_arpeggio":
        title, bpm = "Этюд №1: Арпеджио Em – Am – H7 – Em", 105.0
        bars = [
            [(6, 0, 2), (3, 0, 2), (2, 0, 2), (1, 0, 2), (2, 0, 2), (3, 0, 2), (4, 2, 2), (3, 0, 2)],
            [(5, 0, 2), (3, 2, 2), (2, 1, 2), (1, 0, 2), (2, 1, 2), (3, 2, 2), (4, 2, 2), (3, 2, 2)],
            [(5, 2, 2), (3, 2, 2), (2, 0, 2), (1, 2, 2), (2, 0, 2), (3, 2, 2), (4, 1, 2), (3, 2, 2)],
            [(6, 0, 2), (4, 2, 2), (3, 0, 2), (2, 0, 2), (1, 0, 8)],
        ]
    elif demo_id == "etude_malaguena":
        title, bpm = "Этюд №2: Испанский мотив (Malagueña)", 115.0
        bars = [
            [(6, 0, 2), (1, 0, 2), (5, 2, 2), (1, 0, 2), (5, 3, 2), (1, 0, 2), (4, 2, 2), (1, 0, 2)],
            [(4, 3, 2), (1, 0, 2), (4, 2, 2), (1, 0, 2), (5, 3, 2), (1, 0, 2), (5, 2, 2), (1, 0, 2)],
            [(5, 0, 2), (1, 0, 2), (4, 2, 2), (1, 0, 2), (3, 2, 2), (1, 0, 2), (4, 2, 2), (1, 0, 2)],
            [(6, 1, 2), (1, 0, 2), (6, 3, 2), (1, 0, 2), (6, 1, 2), (1, 0, 2), (6, 0, 4)],
        ]
    else:
        title, bpm = "Хроматическая разминка 1–2–3–4", 90.0
        bars = [
            [(6, 1, 2), (6, 2, 2), (6, 3, 2), (6, 4, 2), (5, 1, 2), (5, 2, 2), (5, 3, 2), (5, 4, 2)],
            [(4, 1, 2), (4, 2, 2), (4, 3, 2), (4, 4, 2), (3, 1, 2), (3, 2, 2), (3, 3, 2), (3, 4, 2)],
            [(2, 1, 2), (2, 2, 2), (2, 3, 2), (2, 4, 2), (1, 1, 2), (1, 2, 2), (1, 3, 2), (1, 4, 2)],
            [(1, 4, 2), (1, 3, 2), (1, 2, 2), (1, 1, 2), (2, 4, 2), (2, 3, 2), (2, 2, 2), (2, 1, 4)],
        ]

    return _DemoSongHandle(
        lambda sr: _build_song_from_bars(title, bpm=bpm, bars_data=bars, sample_rate=sr),
        sample_rate=sample_rate,
    )
