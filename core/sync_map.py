"""Монотонная карта синхронизации «табулатура <-> MP3» и хэш временной сетки (C0).

SyncMap хранит опорные точки (tab_sample, mp3_sample) и переводит позицию
табулатуры в позицию MP3 и обратно кусочно-линейной интерполяцией за O(log N)
(bisect_right по кэшу отсортированных сэмплов).

Инвариант монотонности: и tab_sample, и mp3_sample строго возрастают, поэтому
при добавлении точки значения mp3 clamp'ятся между соседями (и при загрузке
из JSON немонотонные данные нормализуются).

compute_timeline_sha256(song) — SHA-256 только временной сетки (размеры, темпы,
длительности тактов). Ноты, лады, техники и секции НЕ входят: правки
TabEditStore не сбрасывают привязку MP3, а смена темпов/размеров — сбрасывает.
"""

from __future__ import annotations

import bisect
import hashlib
import struct
from dataclasses import dataclass, field

TIMELINE_HASH_PREFIX = b"gps-timeline-v1"


@dataclass
class SyncPoint:
    """Опорная точка: сэмпл в табулатуре <-> сэмпл в MP3-буфере."""

    tab_sample: int
    mp3_sample: int

    def __post_init__(self) -> None:
        try:
            tab = int(self.tab_sample)
            mp3 = int(self.mp3_sample)
        except (TypeError, ValueError) as exc:
            raise ValueError("SyncPoint: tab_sample и mp3_sample должны быть целыми") from exc
        if tab < 0 or mp3 < 0:
            raise ValueError("SyncPoint: tab_sample и mp3_sample не могут быть отрицательными")
        self.tab_sample = tab
        self.mp3_sample = mp3


@dataclass
class SyncMap:
    """Карта опорных точек синхронизации. Пустая карта = identity (1:1)."""

    points: list[SyncPoint] = field(default_factory=list)
    _tab_samples: list[int] = field(default_factory=list, repr=False, compare=False)
    _mp3_samples: list[int] = field(default_factory=list, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._rebuild_cache()

    # --- Кэш и нормализация ---

    def _rebuild_cache(self) -> None:
        ordered = sorted(self.points, key=lambda p: p.tab_sample)
        cleaned: list[SyncPoint] = []
        for p in ordered:
            if cleaned:
                prev = cleaned[-1]
                if p.tab_sample <= prev.tab_sample:
                    continue  # дубликат tab_sample — оставляем первую точку
                if p.mp3_sample <= prev.mp3_sample:
                    p = SyncPoint(p.tab_sample, prev.mp3_sample + 1)
            cleaned.append(p)
        self.points = cleaned
        self._tab_samples = [p.tab_sample for p in self.points]
        self._mp3_samples = [p.mp3_sample for p in self.points]

    # --- Изменение карты ---

    def add_point(self, tab_sample: int, mp3_sample: int) -> bool:
        """Добавляет точку с clamp монотонности. False — если вставка невозможна."""
        try:
            tab = int(tab_sample)
            mp3 = int(mp3_sample)
        except (TypeError, ValueError):
            return False
        if tab < 0 or mp3 < 0:
            return False

        n = len(self.points)
        idx = bisect.bisect_left(self._tab_samples, tab)

        # Точка с таким же tab_sample уже есть — обновляем mp3 между соседями.
        if idx < n and self.points[idx].tab_sample == tab:
            lo = self.points[idx - 1].mp3_sample + 1 if idx > 0 else 0
            hi = self.points[idx + 1].mp3_sample - 1 if idx + 1 < n else None
            if hi is not None and lo > hi:
                return False
            new_mp3 = max(lo, mp3)
            if hi is not None:
                new_mp3 = min(hi, new_mp3)
            self.points[idx] = SyncPoint(tab, new_mp3)
            self._rebuild_cache()
            return True

        lo = self.points[idx - 1].mp3_sample + 1 if idx > 0 else 0
        hi = self.points[idx].mp3_sample - 1 if idx < n else None
        if hi is not None and lo > hi:
            return False
        new_mp3 = max(lo, mp3)
        if hi is not None:
            new_mp3 = min(hi, new_mp3)
        self.points.insert(idx, SyncPoint(tab, new_mp3))
        self._rebuild_cache()
        return True

    def remove_point(self, index: int) -> bool:
        if not isinstance(index, int) or isinstance(index, bool):
            return False
        if index < 0 or index >= len(self.points):
            return False
        del self.points[index]
        self._rebuild_cache()
        return True

    def clear(self) -> None:
        """Сброс карты к identity (без опорных точек)."""
        self.points = []
        self._rebuild_cache()

    # --- Переводы позиций ---

    def _slope_mp3_per_tab(self) -> float:
        if len(self.points) < 2:
            return 1.0
        p0, p1 = self.points[-2], self.points[-1]
        return (p1.mp3_sample - p0.mp3_sample) / float(p1.tab_sample - p0.tab_sample)

    def _slope_tab_per_mp3(self) -> float:
        if len(self.points) < 2:
            return 1.0
        p0, p1 = self.points[-2], self.points[-1]
        return (p1.tab_sample - p0.tab_sample) / float(p1.mp3_sample - p0.mp3_sample)

    def tab_to_mp3(self, tab_sample: int) -> int:
        """Позиция MP3 для позиции табулатуры. O(log N), результат >= 0."""
        tab = int(tab_sample)
        n = len(self.points)
        if n == 0:
            return max(0, tab)
        idx = bisect.bisect_right(self._tab_samples, tab)
        if idx == 0:
            p0 = self.points[0]
            slope = 1.0 if n == 1 else self._slope_mp3_per_tab()
            return max(0, int(round(p0.mp3_sample + (tab - p0.tab_sample) * slope)))
        if idx >= n:
            p_last = self.points[-1]
            slope = 1.0 if n == 1 else self._slope_mp3_per_tab()
            return max(0, int(round(p_last.mp3_sample + (tab - p_last.tab_sample) * slope)))
        p0 = self.points[idx - 1]
        p1 = self.points[idx]
        t = (tab - p0.tab_sample) / float(p1.tab_sample - p0.tab_sample)
        return max(0, int(p0.mp3_sample + t * (p1.mp3_sample - p0.mp3_sample)))

    def mp3_to_tab(self, mp3_sample: int) -> int:
        """Обратный перевод: позиция табулатуры для позиции MP3. O(log N), >= 0."""
        mp3 = int(mp3_sample)
        n = len(self.points)
        if n == 0:
            return max(0, mp3)
        idx = bisect.bisect_right(self._mp3_samples, mp3)
        if idx == 0:
            p0 = self.points[0]
            slope = 1.0 if n == 1 else self._slope_tab_per_mp3()
            return max(0, int(round(p0.tab_sample + (mp3 - p0.mp3_sample) * slope)))
        if idx >= n:
            p_last = self.points[-1]
            slope = 1.0 if n == 1 else self._slope_tab_per_mp3()
            return max(0, int(round(p_last.tab_sample + (mp3 - p_last.mp3_sample) * slope)))
        p0 = self.points[idx - 1]
        p1 = self.points[idx]
        t = (mp3 - p0.mp3_sample) / float(p1.mp3_sample - p0.mp3_sample)
        return max(0, int(p0.tab_sample + t * (p1.tab_sample - p0.tab_sample)))

    # --- Сериализация ---

    def to_dict(self) -> dict:
        return {"points": [{"tab": p.tab_sample, "mp3": p.mp3_sample} for p in self.points]}

    @classmethod
    def from_dict(cls, data) -> "SyncMap":
        pts: list[SyncPoint] = []
        raw = data.get("points") if isinstance(data, dict) else None
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                try:
                    tab = int(item.get("tab", item.get("tab_sample", -1)))
                    mp3 = int(item.get("mp3", item.get("mp3_sample", -1)))
                except (TypeError, ValueError):
                    continue
                if tab < 0 or mp3 < 0:
                    continue
                pts.append(SyncPoint(tab, mp3))
        return cls(points=pts)

    def __len__(self) -> int:
        return len(self.points)


def compute_timeline_sha256(song) -> str:
    """SHA-256 временной сетки песни (без нот, ладов, техник и секций).

    Хэшируются такты первого трека (сетка одинакова у всех треков) кортежем
    (index, time_sig_num, time_sig_den, tempo_bpm, duration_sample), упакованным
    через struct '<IbbfI' (uint32, int8, int8, float32, uint32).

    ВАЖНО: raw_m_idx (номер такта в исходном файле до разворота реприз) в модели
    Song НЕ хранится — используется Measure.index, то есть индекс такта в
    РАСКРЫТОЙ аранжировке (0, 1, 2, ...). Для привязки MP3 это корректно:
    изменение темпов, размеров, длительностей или структуры повторов меняет
    хэш и сбрасывает привязку, а правки нот (TabEditStore) — не меняет.
    """
    digest = hashlib.sha256()
    digest.update(TIMELINE_HASH_PREFIX)
    tracks = getattr(song, "tracks", None) or []
    measures = tracks[0].measures if tracks else []
    for m in measures:
        try:
            num, den = m.time_sig
        except (TypeError, ValueError):
            num, den = 4, 4
        num_i = max(-128, min(127, int(num)))
        den_i = max(-128, min(127, int(den)))
        digest.update(
            struct.pack(
                "<IbbfI",
                int(m.index) & 0xFFFFFFFF,
                num_i,
                den_i,
                float(m.tempo_bpm),
                int(m.duration_sample) & 0xFFFFFFFF,
            )
        )
    return digest.hexdigest()