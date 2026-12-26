from __future__ import annotations

import gc
import threading
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
import numpy as np

from core.audio_clocks import AudioClocks, OffsetConfig
from core.audio_out import AudioOut
from core.count_in import (
    DEFAULT_COUNT_IN_BARS,
    EMPTY_PLAN,
    LOOP_FIRST,
    MODE_CLICKS,
    MODE_NONE,
    clamp_count_in_bars,
    normalize_loop_mode,
    normalize_mode,
    plan_count_in,
)
from core.gp_importer import LazySongHandle
from core.loop_stretch_cache import LoopStretchCache
from core.models import LoopRegion, PracticeSession, Song
from core.mp3_loader import Mp3LoadResult, Mp3Loader
from core.mp3_mixer import Mp3Mixer
from core.mp3_resampler import resample_mp3_by_sync_map
from core.peak_envelope import (
    MAX_OFFSET_MS,
    PeakEnvelope,
    compute_peak_envelope,
    correlation_score,
    estimate_initial_mp3_offset,
)
from core.pitch_shift import clamp_semitones, effective_pitch_for_role, pitch_shift
from core.sync_map import SyncMap, compute_timeline_sha256
from core.synth_engine import SynthEngine, render_metronome_click, render_stick_click
from core.time_stretch import (
    MAX_STRETCH_SECONDS,
    MIN_SAMPLES_FOR_WSOLA,
    resample_fast,
    stretch_wsola,
)
from storage.tab_mp3_store import Mp3Binding, TabMp3Store

# C1: Qt нужен только для сигналов Transport -> UI. В окружении без PySide6
# (часть unit-тестов) подставляется no-op заглушка, поэтому core/transport.py
# остаётся импортируемым без Qt.
try:  # pragma: no cover - ветка зависит от окружения
    from PySide6.QtCore import QObject as _QtObject, Signal as _QtSignal
except Exception:  # pragma: no cover

    class _QtObject:  # type: ignore[no-redef]
        pass

    def _QtSignal(*_args, **_kwargs):  # type: ignore[no-redef]
        class _NoopSignal:
            def connect(self, *_a, **_k):
                return None

            def disconnect(self, *_a, **_k):
                return None

            def emit(self, *_a, **_k):
                return None

        return _NoopSignal()


class _TransportSignals(_QtObject):
    """C1: мост Transport -> UI. Эмит идёт из фоновых потоков, Qt ставит в очередь."""

    mp3_ready = _QtSignal(float)
    mp3_progress = _QtSignal(float)
    mp3_error = _QtSignal(str)
    peaks_ready = _QtSignal()  # C3.3: огибающая пиков MP3 посчитана в фоне


class BuildState(Enum):
    """C0: состояние фоновой сборки буферов (независимо для synth и mp3)."""

    IDLE = "idle"
    BUILDING = "building"
    READY = "ready"
    CANCELLED = "cancelled"


class Transport:
    """Транспорт: мгновенные изменения громкостей + точный отсчёт под метр + WSOLA + синхронизация курсора."""

    def __init__(
        self,
        song_handle: LazySongHandle,
        audio_out: AudioOut,
        synth: SynthEngine,
        song_ref: str = "unknown",
        storage_dir: str | None = None,
        source_sha256: str = "",
    ) -> None:
        self.song_handle = song_handle
        self.audio = audio_out
        self.synth = synth
        self._storage_dir = storage_dir
        self._source_sha256 = str(source_sha256 or "")

        self.loop: LoopRegion | None = None
        self.target_track_idx: int = 0
        self.target_gain: float = 1.0

        # C1: три раздельных offset'а (core/audio_clocks.py). sync_offset_ms —
        # только аудио-видео (UI-курсор), mp3_offset_ms — только привязка внешнего
        # файла, input_offset_ms — только вход AudioIn (Этап E). Знак sync_offset_ms:
        # положительный = курсор отстаёт (visual = audible - offset), не инвертировать.
        self._offsets = OffsetConfig()

        self.metro_mode: str = "all"
        self.metro_volume: float = 0.70

        # B5.4: отсчёт (Count-in) и умный разгон петли
        self.count_in_bars: int = DEFAULT_COUNT_IN_BARS
        self.count_in_mode: str = MODE_CLICKS
        self.count_in_loop_mode: str = LOOP_FIRST

        self._track_buffers_1x: list[np.ndarray] = []
        self._track_volumes: list[float] = []
        self._track_muted: list[bool] = []
        self._solo_idx: int | None = None
        self._tracks_ready: bool = False
        self._synth_gen: int = 0
        self._mp3_gen: int = 0
        self._mp3_buf: np.ndarray | None = None
        self._build_state: BuildState = BuildState.IDLE

        # --- C1: привязка MP3/WAV, фоновое декодирование и баланс громкости ---
        self._mp3_mixer = Mp3Mixer()
        self._mp3_loader = Mp3Loader(
            on_ready=self._on_mp3_ready,
            on_error=self._on_mp3_error,
            on_progress=self._on_mp3_progress,
        )
        self._mp3_binding: Mp3Binding | None = None
        self._mp3_result: Mp3LoadResult | None = None
        self._mp3_pending_gen: int = 0
        # C2: _mp3_raw_buf — как декодирован Mp3Loader; _mp3_buf — то, что реально
        # играет (либо raw при identity-карте, либо выровненный по SyncMap буфер).
        # _mp3_sync_gen растёт при каждой правке карты/сдвига и отменяет фоновый
        # ресемплинг; _mp3_gen по-прежнему растёт ТОЛЬКО в attach/detach/release.
        self._mp3_raw_buf: np.ndarray | None = None
        self._mp3_aligned: bool = False
        self._mp3_sync_gen: int = 0
        self._sync_map = SyncMap()
        # C3.3: пиковые огибающие Tab/MP3 (мини-карта) и авто-сдвиг mp3_offset_ms
        self._tab_env: PeakEnvelope | None = None
        self._mp3_env: PeakEnvelope | None = None
        self._last_auto_offset_score: float = 0.0
        self._mp3_peaks_gen: int = 0
        self._tab_mp3_store: TabMp3Store | None = (
            TabMp3Store(storage_dir) if storage_dir else None
        )
        self._mp3_lock = threading.Lock()
        self._signals = _TransportSignals()
        setter = getattr(self.audio, "set_mp3_mixer", None)
        if callable(setter):
            try:
                setter(self._mp3_mixer)
            except Exception:
                pass

        self._is_playing: bool = False
        self._play_start_sample: int = 0
        self._preroll_total_samples: int = 0
        self._preroll_clicks: int = 0
        self._preroll_beats: float = 0.0
        self._preroll_pulse_beats: float = 1.0
        self._count_in_visual_only: bool = False
        self._preroll_each_loop: bool = False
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

        # --- C3: транспонирование ±6 полутонов (только аудио-буферы) и кэш петель ---
        self._loop_cache = LoopStretchCache()
        self._pitch_semitones: int = 0
        # C3: MP3 в петле играет отдельный loop-буфер (замедленный/транспонированный);
        # _mp3_loop_state — готовый аффинный снимок (buf, slope, intercept) для AudioOut.
        self._mp3_loop_buf: np.ndarray | None = None
        self._mp3_loop_active: bool = False
        self._mp3_loop_state: tuple | None = None

        self.session = PracticeSession(
            started_at=datetime.now(timezone.utc).astimezone(),
            song_ref=song_ref,
        )

    # --- Свойства ---

    # --- C0: generation ID и состояние сборки ---

    @property
    def _build_gen(self) -> int:
        """Совместимость: историческое имя генерации сборки = _synth_gen."""
        return self._synth_gen

    @_build_gen.setter
    def _build_gen(self, value: int) -> None:
        self._synth_gen = int(value)

    @property
    def build_state(self) -> BuildState:
        """Текущее состояние фоновой сборки буферов (C0)."""
        return self._build_state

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

    @property
    def sync_offset_ms(self) -> int:
        """C1: сдвиг курсора аудио-видео (живёт в OffsetConfig, clamp -300..+300)."""
        return int(self._offsets.sync_offset_ms)

    @sync_offset_ms.setter
    def sync_offset_ms(self, ms: int) -> None:
        self._offsets.sync_offset_ms = int(ms)

    def set_sync_offset_ms(self, ms: int) -> None:
        self.sync_offset_ms = int(ms)

    # --- C1: MP3/WAV (привязка, фоновое декодирование, баланс) ---

    @property
    def offsets(self) -> OffsetConfig:
        return self._offsets

    @property
    def mp3_mixer(self) -> Mp3Mixer:
        return self._mp3_mixer

    @property
    def mp3_ready(self):
        """Qt-сигнал mp3_ready(float duration_sec) — для connect из UI."""
        return self._signals.mp3_ready

    @property
    def mp3_progress(self):
        """Qt-сигнал mp3_progress(float 0..1) — прогресс фонового декодирования."""
        return self._signals.mp3_progress

    @property
    def mp3_error(self):
        """Qt-сигнал mp3_error(str) — i18n-ключ mp3_err_* либо текст ошибки."""
        return self._signals.mp3_error

    @property
    def mp3_available(self) -> bool:
        return self._mp3_buf is not None

    @property
    def mp3_offset_ms(self) -> int:
        return int(self._offsets.mp3_offset_ms)

    @property
    def mp3_binding(self) -> Mp3Binding | None:
        return self._mp3_binding

    @property
    def mp3_duration_seconds(self) -> float:
        res = self._mp3_result
        return float(getattr(res, "duration_seconds", 0.0) or 0.0) if res is not None else 0.0

    @property
    def mp3_duration_samples(self) -> int:
        """C2: длина декодированного MP3 в сэмплах (для редактора точек)."""
        buf = self._mp3_raw_buf if self._mp3_raw_buf is not None else self._mp3_buf
        if buf is None:
            return 0
        try:
            return int(buf.shape[0])
        except Exception:
            return 0

    @property
    def sync_map(self) -> SyncMap:
        """C2: текущая карта опорных точек синхронизации (только чтение)."""
        return self._sync_map

    @property
    def mp3_aligned_by_sync_map(self) -> bool:
        """C2: True, если играет выровненный по карте буфер (снимок identity)."""
        return bool(self._mp3_aligned)

    @property
    def preroll_mutes_mp3(self) -> bool:
        """C1: контракт Count-in — во время отсчёта/разгона MP3 молчит."""
        return True

    @property
    def mp3_store_read_only(self) -> bool:
        store = self._tab_mp3_store
        return bool(getattr(store, "read_only", False)) if store is not None else False

    @property
    def mp3_store_warning(self) -> str:
        store = self._tab_mp3_store
        return str(getattr(store, "warning", "") or "") if store is not None else ""

    # --- C3.3: пиковые огибающие Tab/MP3 и авто-оценка сдвига mp3_offset_ms ---

    @property
    def peaks_ready(self):
        """Qt-сигнал peaks_ready() — фоновая огибающая пиков MP3 готова."""
        return self._signals.peaks_ready

    @property
    def tab_peak_envelope(self) -> PeakEnvelope | None:
        """C3.3: огибающая атак табулатуры (задаёт UI по сегментам дорожки)."""
        return self._tab_env

    @property
    def mp3_peak_envelope(self) -> PeakEnvelope | None:
        """C3.3: огибающая пиков декодированного MP3 (считается в фоне)."""
        return self._mp3_env

    @property
    def last_auto_offset_score(self) -> float:
        """C3.3: совпадение пиков (0..1) последней авто-оценки сдвига MP3."""
        return float(self._last_auto_offset_score)

    def set_tab_peak_envelope(self, env) -> None:
        """C3.3: сохраняет огибающую атак табулатуры (PeakEnvelope или None)."""
        self._tab_env = env if isinstance(env, PeakEnvelope) else None

    def _start_mp3_peaks_async(self) -> None:
        """C3.3: фоновая огибающая MP3 (отмена по _mp3_gen, буфер только читается)."""
        raw = self._mp3_raw_buf
        if raw is None:
            self._mp3_env = None
            return
        gen = self._mp3_gen
        sr = self._sample_rate()
        self._mp3_peaks_gen += 1
        peaks_gen = self._mp3_peaks_gen

        def _worker():
            try:
                env = compute_peak_envelope(
                    raw,
                    sample_rate=sr,
                    is_cancelled=lambda: self._mp3_gen != gen,
                )
            except Exception:
                return
            with self._mp3_lock:
                if self._mp3_gen != gen or self._mp3_peaks_gen != peaks_gen:
                    return
                self._mp3_env = env
            try:
                self._signals.peaks_ready.emit()
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True, name="Mp3Peaks").start()

    def auto_align_mp3_offset(self, max_offset_ms: int = MAX_OFFSET_MS) -> int | None:
        """C3.3/C3.4: авто-оценка и применение mp3_offset_ms по пикам Tab и MP3.

        C3.4: диапазон по умолчанию ±15 с (MAX_OFFSET_MS), т.к. вступления
        MP3 часто сдвинуты на 1–10 секунд. Возвращает применённый сдвиг (мс)
        в пределах ±max_offset_ms или None, если огибающих ещё нет.
        Совпадение пиков сохраняется в last_auto_offset_score (0..1).
        """
        tab_env = self._tab_env
        with self._mp3_lock:
            mp3_env = self._mp3_env
        if tab_env is None or mp3_env is None or tab_env.is_empty or mp3_env.is_empty:
            return None
        offset = int(
            estimate_initial_mp3_offset(tab_env, mp3_env, max_offset_ms=int(max_offset_ms))
        )
        self._last_auto_offset_score = float(correlation_score(tab_env, mp3_env, offset))
        self.set_mp3_offset(offset)
        return offset

    def _get_mp3_store(self) -> TabMp3Store | None:
        """Ленивое создание хранилища привязок (без storage_dir — не пишем на диск)."""
        if self._tab_mp3_store is None:
            if not self._storage_dir:
                return None
            try:
                self._tab_mp3_store = TabMp3Store(self._storage_dir)
            except Exception:
                return None
        return self._tab_mp3_store

    def _song_keys(self) -> tuple[str, str]:
        """(source_sha256, timeline_sha256) для привязки MP3; пустые, если песни нет."""
        if self.song_handle is None or not self._source_sha256:
            return "", ""
        try:
            song = self.song_handle.get_song()
            return self._source_sha256, compute_timeline_sha256(song)
        except Exception:
            return "", ""

    def _sample_rate(self) -> int:
        try:
            sr = int(self.audio.sample_rate)
        except Exception:
            sr = 0
        return sr if sr > 0 else 48000

    def _mp3_affine(self, sr: int) -> tuple[float, int]:
        """Аффинное приближение карты синхронизации: mp3 = intercept + tab * slope.

        C2: если играет выровненный по SyncMap буфер (карта «запечена» в аудио
        через core/mp3_resampler.py), отображение «табулатура -> буфер» —
        чистая identity: slope = 1.0, intercept = 0 (mp3_offset_samples тоже
        запечён при выравнивании как tab_offset).
        C1: SyncMap пустая (identity) -> slope = 1.0, intercept = mp3_offset_samples
        (включая ОТРИЦАТЕЛЬНЫЙ сдвиг: до начала MP3 звучит тишина — см.
        core/audio_out.py, где mp3_pos < 0 означает «пропустить начало блока»).
        Одна точка карты — тоже линейный сдвиг slope = 1.0.
        """
        if self._mp3_aligned:
            return 1.0, 0
        off = self._offsets.mp3_offset_samples(sr)
        points = self._sync_map.points
        if len(points) == 0:
            # C3.4: без карты сдвиг — чистый intercept (знак сохраняем!)
            return 1.0, int(off)
        if len(points) == 1:
            p = points[0]
            return 1.0, int(p.mp3_sample - p.tab_sample + off)
        try:
            total = max(1, int(self.song_handle.get_song().total_samples()))
        except Exception:
            total = 48000
        m0 = self._sync_map.tab_to_mp3(max(0, off))
        m1 = self._sync_map.tab_to_mp3(max(0, total + off))
        slope = (m1 - m0) / float(total) if total > 0 else 1.0
        return float(slope), int(m0)

    def _publish_mp3_state(self) -> None:
        """Публикует аффинный снимок MP3 в AudioOut (или снимает его)."""
        setter = getattr(self.audio, "set_mp3_state", None)
        if not callable(setter):
            return
        try:
            # C3: в петле играет отдельный loop-буфер MP3 (замедленный/транспонированный),
            # для него уже посчитан аффинный снимок «позиция табулатуры -> индекс петли».
            if self._mp3_loop_active and self._mp3_loop_state is not None:
                loop_buf, loop_slope, loop_intercept = self._mp3_loop_state
                if loop_buf is not None and int(getattr(loop_buf, "shape", (0,))[0]) > 0:
                    setter((loop_buf, float(loop_slope), int(loop_intercept)))
                    return
            buf = self._mp3_buf
            if buf is None or int(getattr(buf, "shape", (0,))[0]) <= 0:
                setter(None)
                return
            slope, intercept = self._mp3_affine(self._sample_rate())
            setter((buf, float(slope), int(intercept)))
        except Exception:
            pass

    # --- C2: карта опорных точек синхронизации ---

    def set_sync_map(self, sync_map, persist: bool = True) -> bool:
        """C2: обновляет карту опорных точек синхронизации.

        Файл MP3 НЕ перечитывается (_mp3_gen не растёт): при двух и более точках
        в фоне пересобирается выровненный буфер (отмена по _mp3_gen/_mp3_sync_gen),
        после чего аффинный снимок в AudioOut снова точный (slope = 1.0, intercept = 0).
        Карта сохраняется в TabMp3Store (storage/tab_mp3.json).
        """
        if isinstance(sync_map, SyncMap):
            normalized = SyncMap.from_dict(sync_map.to_dict())
        elif isinstance(sync_map, dict):
            normalized = SyncMap.from_dict(sync_map)
        else:
            normalized = SyncMap()
        with self._mp3_lock:
            self._sync_map = normalized
            self._mp3_sync_gen += 1
            binding = self._mp3_binding
            if binding is not None:
                binding.sync_map = normalized.to_dict()
                if persist:
                    src_sha, tl_sha = self._song_keys()
                    store = self._get_mp3_store()
                    if store is not None and src_sha and tl_sha:
                        store.set_binding(src_sha, tl_sha, binding)
        self._publish_mp3_state()
        self._rebuild_mp3_sync_async()
        # C3: карта изменилась — loop-буфер MP3 устарел, пересобираем петлю в фоне
        self._clear_loop_mp3_state()
        self._publish_mp3_state()
        if self._tracks_ready and self.loop is not None and (
            int(self._pitch_semitones) != 0 or abs(self.current_speed_factor - 1.0) > 1e-3
        ):
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        return True

    def _rebuild_mp3_sync_async(self) -> None:
        """C2: фоновое выравнивание MP3 по SyncMap (отмена по _mp3_gen/_mp3_sync_gen).

        Менее двух точек — карта identity: играет исходный декодированный буфер.
        Иначе resample_mp3_by_sync_map строит буфер длиной песни, где
        aligned[t] = raw[sync_map.tab_to_mp3(t + mp3_offset_samples)]; после этого
        позиция MP3 линейна по позиции табулатуры (slope = 1.0, intercept = 0).
        """
        raw = self._mp3_raw_buf
        if raw is None:
            return
        with self._mp3_lock:
            gen = self._mp3_gen
            sync_gen = self._mp3_sync_gen
            smap = SyncMap.from_dict(self._sync_map.to_dict())
            sr = self._sample_rate()
            off = int(self._offsets.mp3_offset_samples(sr))

        if len(smap) < 2:
            with self._mp3_lock:
                if self._mp3_gen != gen:
                    return
                self._mp3_buf = raw
                self._mp3_aligned = False
            self._publish_mp3_state()
            return

        try:
            total = int(self.song_handle.get_song().total_samples())
        except Exception:
            return
        if total <= 0:
            return

        def _cancelled() -> bool:
            return self._mp3_gen != gen or self._mp3_sync_gen != sync_gen

        def _worker():
            try:
                aligned = resample_mp3_by_sync_map(
                    raw,
                    smap,
                    total,
                    sample_rate=sr,
                    is_cancelled=_cancelled,
                    tab_offset=off,
                )
            except Exception:
                return
            if aligned is None or int(getattr(aligned, "shape", (0,))[0]) <= 0:
                return
            with self._mp3_lock:
                if self._mp3_gen != gen or self._mp3_sync_gen != sync_gen:
                    return  # отменено: остаётся прежний буфер
                self._mp3_buf = aligned
                self._mp3_aligned = True
            self._publish_mp3_state()

        threading.Thread(target=_worker, daemon=True, name="Mp3SyncRebuild").start()

    # --- C3: транспонирование ±6 полутонов и кэш петель ---

    @property
    def pitch_semitones(self) -> int:
        """C3: текущее транспонирование (-6..+6 полутонов); Song и табы не меняются."""
        return int(self._pitch_semitones)

    @property
    def loop_cache(self) -> LoopStretchCache:
        """C3: LRU-кэш растянутых/транспонированных петель (диагностика и тесты)."""
        return self._loop_cache

    @property
    def mp3_loop_active(self) -> bool:
        """C3: True, если MP3 играет отдельный loop-буфер (петля со speed/pitch)."""
        return bool(self._mp3_loop_active)

    def set_pitch(self, semitones: int) -> None:
        """C3: смена строя ±6 полутонов без изменения Song/табов.

        Инвалидирует весь кэш петель (полутона входят в ключ LoopKey) и запускает
        фоновую пересборку буфера воспроизведения: петля -> WSOLA (тон и длина),
        полная композиция -> только ресемпл без WSOLA.
        """
        val = clamp_semitones(semitones)
        if val == self._pitch_semitones:
            return
        self._pitch_semitones = val
        self._loop_cache.invalidate()
        self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def _pitch_ratio(self) -> float:
        p = int(self._pitch_semitones)
        return 2.0 ** (p / 12.0) if p != 0 else 1.0

    def _clear_loop_mp3_state(self) -> None:
        self._mp3_loop_buf = None
        self._mp3_loop_active = False
        self._mp3_loop_state = None

    def _publish_loop_mp3_state(self, mp3_loop, start_s: int, end_s: int) -> None:
        """C3: публикация loop-буфера MP3 с аффинным снимком.

        AudioOut считает orig_at = start_s + s0 * (end_s - start_s) / len(буфер),
        поэтому mp3_pos = intercept + orig_at * slope = s0 * L / S: на начале круга
        петли mp3_pos = 0, на конце — L (зацикливание совпадает с петлёй).
        """
        if mp3_loop is None or int(getattr(mp3_loop, "shape", (0,))[0]) <= 0:
            self._clear_loop_mp3_state()
            self._publish_mp3_state()
            return
        span = max(1, int(end_s) - int(start_s))
        length = int(mp3_loop.shape[0])
        slope = float(length) / float(span)
        intercept = int(round(-float(start_s) * slope))
        self._mp3_loop_buf = mp3_loop
        self._mp3_loop_active = True
        self._mp3_loop_state = (mp3_loop, float(slope), int(intercept))
        self._publish_mp3_state()

    def _mp3_loop_range(self, start_s: int, end_s: int, sr: int) -> tuple[int, int]:
        """C3: границы сегмента MP3, соответствующего петле [start_s, end_s)."""
        if self._mp3_aligned:
            # Выровненный по SyncMap буфер уже живёт в домене табулатуры
            return int(start_s), int(end_s)
        off = int(self._offsets.mp3_offset_samples(sr))
        m0 = int(self._sync_map.tab_to_mp3(max(0, int(start_s) + off)))
        m1 = int(self._sync_map.tab_to_mp3(max(0, int(end_s) + off)))
        return m0, m1

    def _metro_for_loop(
        self, song: Song, start_s: int, end_s: int, spd: float, target_len: int
    ) -> np.ndarray:
        """C3: метроном петли, растянутый до длины буфера петли."""
        target = max(0, int(target_len))
        metro_1x = self._build_metro_1x_range(song, start_s, end_s)
        if metro_1x.shape[0] == 0:
            return np.zeros((target, 2), dtype=np.float32)
        if abs(float(spd) - 1.0) < 1e-3:
            stretched = metro_1x
        else:
            stretched = resample_fast(metro_1x, float(spd))
        if stretched.shape[0] > target:
            return np.ascontiguousarray(stretched[:target], dtype=np.float32)
        if stretched.shape[0] < target:
            pad = np.zeros((target - stretched.shape[0], 2), dtype=np.float32)
            return np.vstack([stretched, pad]).astype(np.float32, copy=False)
        return stretched

    def _build_loop_buffers(
        self,
        song: Song,
        start_s: int,
        end_s: int,
        spd: float,
        gen: int,
        cancelled=None,
        allow_compute: bool = True,
    ):
        """C3: петля через LoopStretchCache (треки синтезатора + MP3).

        Возвращает (track_bufs, metro_buf, mp3_loop) либо None, если петля не
        поместилась в лимит кэша (> 30 с) или вычисление отменено.
        """
        sr = self._sample_rate()
        # _track_buffers_1x собраны по возрастанию track.index — роли в том же порядке
        roles = (
            [tr.instrument_role for tr in sorted(song.tracks, key=lambda t: t.index)]
            if song is not None and song.tracks
            else []
        )
        track_bufs: list[np.ndarray] = []
        for i, b in enumerate(self._track_buffers_1x):
            role = roles[i] if i < len(roles) else ""
            # Ударные (drums) не транспонируются, но замедляются по speed
            pitch_i = effective_pitch_for_role(role, self._pitch_semitones)
            buf = self._loop_cache.get_or_compute(
                b,
                start_s,
                end_s,
                spd,
                pitch_i,
                sample_rate=sr,
                gen_id=gen,
                is_cancelled=cancelled,
                source_tag="synth:{0}".format(i),
                allow_compute=allow_compute,
            )
            if buf is None:
                return None
            track_bufs.append(buf)
        if not track_bufs:
            return None
        target_len = int(track_bufs[0].shape[0])
        metro_buf = self._metro_for_loop(song, start_s, end_s, spd, target_len)

        mp3_loop = None
        mp3_src = self._mp3_buf
        if mp3_src is not None and int(getattr(mp3_src, "shape", (0,))[0]) > 0:
            m0, m1 = self._mp3_loop_range(start_s, end_s, sr)
            mp3_loop = self._loop_cache.get_or_compute(
                mp3_src,
                m0,
                m1,
                spd,
                self._pitch_semitones,
                sample_rate=sr,
                gen_id=gen,
                is_cancelled=cancelled,
                source_tag="mp3",
                allow_compute=allow_compute,
            )
            if mp3_loop is None:
                return None
        return track_bufs, metro_buf, mp3_loop

    def _apply_loop_buffers(
        self,
        track_bufs,
        metro_buf,
        mp3_loop,
        gen: int,
        start_s: int,
        end_s: int,
        audio_speed: float,
        preroll_buf,
        plan,
        saved_sample,
        is_loop: bool,
        check_gen: bool = True,
    ) -> bool:
        """C3: публикация собранных буферов петли (generation + MP3-снимок)."""
        if check_gen and self._build_gen != gen:
            self._build_state = BuildState.CANCELLED
            return False
        self._preroll_total_samples = int(preroll_buf.shape[0])
        self._publish_preroll_state(plan)
        self._play_start_sample = int(start_s)
        self.audio.metro_gain = 0.0 if self.metro_mode == "off" else self.metro_volume
        self.audio.set_prepared_audio(
            preroll_buf=preroll_buf,
            track_bufs=track_bufs,
            track_gains=self._compute_effective_gains(),
            is_loop=bool(is_loop),
            orig_start_sample=int(start_s),
            orig_span_samples=max(1, int(end_s) - int(start_s)),
            speed_factor=float(audio_speed),
            target_orig_sample=saved_sample,
            metro_buf=metro_buf,
            preroll_each_loop=self._preroll_each_loop,
        )
        self._publish_loop_mp3_state(mp3_loop, start_s, end_s)
        return True

    def attach_mp3(self, mp3_path, mp3_offset_ms: int = 0) -> bool:
        """C1: привязывает MP3/WAV к песне и запускает фоновое декодирование."""
        return self._attach_mp3_impl(Path(str(mp3_path)), int(mp3_offset_ms), None, persist=True)

    def _attach_mp3_impl(
        self,
        path: Path,
        offset_ms: int,
        restored: Mp3Binding | None,
        persist: bool,
    ) -> bool:
        if self.song_handle is None:
            return False
        with self._mp3_lock:
            # _mp3_gen растёт ТОЛЬКО здесь, в detach_mp3 и в release_buffers.
            self._mp3_gen += 1
            gen = self._mp3_gen
            self._mp3_pending_gen = gen
            self._mp3_env = None
            self._mp3_peaks_gen += 1
            self._offsets.mp3_offset_ms = int(offset_ms)
            if restored is not None:
                self._sync_map = SyncMap.from_dict(restored.sync_map)
                binding = restored
                binding.mp3_offset_ms = int(self._offsets.mp3_offset_ms)
            else:
                self._sync_map = SyncMap()
                binding = Mp3Binding(
                    mp3_path=str(path),
                    mp3_offset_ms=int(self._offsets.mp3_offset_ms),
                    sync_map=self._sync_map.to_dict(),
                    created_at=datetime.now(timezone.utc).isoformat(),
                    mp3_sha256=None,
                )
            self._mp3_binding = binding
            if persist:
                src_sha, tl_sha = self._song_keys()
                store = self._get_mp3_store()
                if store is not None and src_sha and tl_sha:
                    store.set_binding(src_sha, tl_sha, binding)
            self._mp3_loader.load_async(path, gen)
        return True

    def detach_mp3(self) -> None:
        """C1: отвязывает MP3, освобождает буфер и удаляет привязку из хранилища."""
        with self._mp3_lock:
            self._mp3_gen += 1
            self._mp3_sync_gen += 1
            self._mp3_pending_gen = self._mp3_gen
            try:
                self._mp3_loader.cancel()
                self._mp3_loader.unload()
            except Exception:
                pass
            self._mp3_buf = None
            self._mp3_raw_buf = None
            self._mp3_aligned = False
            self._mp3_loop_buf = None
            self._mp3_loop_active = False
            self._mp3_loop_state = None
            self._mp3_result = None
            self._mp3_binding = None
            self._mp3_env = None
            self._mp3_peaks_gen += 1
            self._sync_map = SyncMap()
            src_sha, tl_sha = self._song_keys()
            store = self._get_mp3_store()
            if store is not None and src_sha and tl_sha:
                store.remove_binding(src_sha, tl_sha)
        self._publish_mp3_state()

    def set_mp3_offset(self, offset_ms: int) -> None:
        """C1: сдвиг привязки MP3. Файл НЕ перечитывается (_mp3_gen не растёт).

        C2: сдвиг запекается в выровненный буфер (tab_offset в ресемплере),
        поэтому при активной карте запускается фоновая пересборка выравнивания.
        """
        with self._mp3_lock:
            self._offsets.mp3_offset_ms = int(offset_ms)
            self._mp3_sync_gen += 1
            binding = self._mp3_binding
            if binding is not None:
                binding.mp3_offset_ms = int(self._offsets.mp3_offset_ms)
                src_sha, tl_sha = self._song_keys()
                store = self._get_mp3_store()
                if store is not None and src_sha and tl_sha:
                    store.set_binding(src_sha, tl_sha, binding)
        self._publish_mp3_state()
        self._rebuild_mp3_sync_async()
        # C3: сдвиг MP3 изменился — loop-буфер MP3 устарел
        self._clear_loop_mp3_state()
        self._publish_mp3_state()
        if self._tracks_ready and self.loop is not None and (
            int(self._pitch_semitones) != 0 or abs(self.current_speed_factor - 1.0) > 1e-3
        ):
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def restore_mp3_binding(self) -> bool:
        """C1: восстанавливает привязку MP3 по (source_sha256, timeline_sha256)."""
        if self.song_handle is None or not self._source_sha256:
            return False
        if self._mp3_buf is not None or self._mp3_binding is not None:
            return False
        src_sha, tl_sha = self._song_keys()
        store = self._get_mp3_store()
        if store is None or not src_sha or not tl_sha:
            return False
        binding = store.get_binding(src_sha, tl_sha)
        if binding is None:
            return False
        if not Path(binding.mp3_path).is_file():
            self._emit_mp3_error(
                "Файл привязки не найден: {0}".format(binding.mp3_path),
                "mp3_err_not_found",
            )
            return False
        return self._attach_mp3_impl(
            Path(binding.mp3_path), int(binding.mp3_offset_ms), binding, persist=False
        )

    def _on_mp3_ready(self, result: Mp3LoadResult) -> None:
        """C1/C2: публикация готового буфера (вызывается из потока загрузчика).

        C2: декодированный буфер сохраняется как исходный (_mp3_raw_buf); если к
        нему уже привязана карта с двумя и более точками (автовосстановление
        привязки), в фоне запускается выравнивание по SyncMap.
        """
        with self._mp3_lock:
            if self._mp3_pending_gen != self._mp3_gen:
                return
            self._mp3_result = result
            self._mp3_buf = result.buffer
            self._mp3_raw_buf = result.buffer
            self._mp3_aligned = False
            # C3: новый буфер MP3 — прежний loop-буфер устарел
            self._mp3_loop_buf = None
            self._mp3_loop_active = False
            self._mp3_loop_state = None
            duration = float(getattr(result, "duration_seconds", 0.0) or 0.0)
        self._publish_mp3_state()
        try:
            self._signals.mp3_ready.emit(duration)
        except Exception:
            pass
        # C3.3: фоновая огибающая пиков MP3 для мини-карты и авто-сдвига
        self._start_mp3_peaks_async()
        if len(self._sync_map) >= 2:
            self._rebuild_mp3_sync_async()
        elif self._tracks_ready and self.loop is not None and (
            int(self._pitch_semitones) != 0 or abs(self.current_speed_factor - 1.0) > 1e-3
        ):
            # C3: петля уже замедлена/транспонирована — собираем MP3-петлю заново
            self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def _on_mp3_error(self, result: Mp3LoadResult) -> None:
        with self._mp3_lock:
            if self._mp3_pending_gen != self._mp3_gen:
                return
            self._mp3_buf = None
            self._mp3_raw_buf = None
            self._mp3_aligned = False
            self._mp3_loop_buf = None
            self._mp3_loop_active = False
            self._mp3_loop_state = None
            self._mp3_result = result
            self._mp3_env = None
            self._mp3_peaks_gen += 1
        self._publish_mp3_state()
        self._emit_mp3_error(
            str(getattr(result, "error_message", "") or ""),
            str(getattr(result, "error_key", "") or ""),
        )

    def _emit_mp3_error(self, message: str, key: str = "") -> None:
        payload = str(key or message or "")
        if not payload:
            return
        try:
            self._signals.mp3_error.emit(payload)
        except Exception:
            pass

    def _on_mp3_progress(self, fraction: float) -> None:
        with self._mp3_lock:
            if self._mp3_pending_gen != self._mp3_gen:
                return
        try:
            self._signals.mp3_progress.emit(float(fraction))
        except Exception:
            pass

    def get_clocks(self) -> AudioClocks:
        """C1: единый неизменяемый снимок аудио-часов (формулы C0.3).

        ИНВАРИАНТ: sync_offset_ms влияет ТОЛЬКО на visual_sample (UI),
        mp3_offset_ms влияет ТОЛЬКО на mp3_sample (аудио); смешивать нельзя.
        Знак sync_offset_ms — как в visual_sample_pos (положительный = курсор
        отстаёт, поэтому вычитание).
        """
        in_pre = False
        raw_pos = int(self._play_start_sample)
        loops = 0
        audio = self.audio
        if audio is not None:
            try:
                in_pre, raw_pos, loops = audio.get_smooth_playback_state()
            except Exception:
                in_pre, raw_pos, loops = False, int(self._play_start_sample), 0
        if not self._is_playing:
            in_pre = False
            raw_pos = int(self._play_start_sample)

        sr = self._sample_rate()
        audible = int(self._play_start_sample) if in_pre else int(raw_pos)
        visual = max(0, audible - int(self._offsets.sync_offset_samples(sr)))

        mp3_len = 0
        loop_buf = self._mp3_loop_buf if (self._mp3_loop_active and self._mp3_loop_buf is not None) else None
        buf = loop_buf if loop_buf is not None else self._mp3_buf
        if buf is not None:
            try:
                mp3_len = int(buf.shape[0])
            except Exception:
                mp3_len = 0
        if mp3_len > 0:
            if loop_buf is not None:
                # C3: в петле играет отдельный loop-буфер MP3 -> позиция по его снимку
                state = self._mp3_loop_state
                if state is not None:
                    mp3_sample = int(state[2] + int(audible) * float(state[1]))
                else:
                    mp3_sample = 0
                mp3_sample = max(0, min(mp3_sample, mp3_len - 1))
            elif self._mp3_aligned:
                # C2: выровненный по карте буфер индексируется позицией табулатуры
                # (mp3_offset_samples уже запечён в буфер при выравнивании)
                mp3_sample = max(0, min(int(audible), mp3_len - 1))
            else:
                tab_with_offset = max(0, audible + int(self._offsets.mp3_offset_samples(sr)))
                mp3_sample = int(self._sync_map.tab_to_mp3(tab_with_offset))
                mp3_sample = max(0, min(mp3_sample, mp3_len - 1))
        else:
            mp3_sample = 0

        return AudioClocks(
            audible_sample=audible,
            visual_sample=visual,
            mp3_sample=mp3_sample,
            in_preroll=bool(in_pre),
            completed_loops=int(loops),
            mp3_available=mp3_len > 0,
        )

    def shutdown(self) -> None:
        """C1: полная остановка транспорта (смена песни / выход приложения)."""
        try:
            self._mp3_loader.cancel()
            self._mp3_loader.unload()
            self._mp3_loader.shutdown()
        except Exception:
            pass
        self.release_buffers()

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

    def set_count_in_settings(self, bars: int, mode: str, loop_mode: str) -> None:
        """B5.4: длина отсчёта (0/1/2/4 такта), режим (клики / музыкальный разгон) и повтор петли.

        Значения применяются на следующем старте (play) или фоновой пересборке буфера —
        во время звучания отсчёт не меняется, чтобы не было рывков.
        """
        self.count_in_bars = clamp_count_in_bars(bars)
        self.count_in_mode = normalize_mode(mode)
        self.count_in_loop_mode = normalize_loop_mode(loop_mode)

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
                # C3: скорость входит в LoopKey — освобождаем записи прежней скорости
                self._loop_cache.invalidate(self.loop.start_sample, self.loop.end_sample)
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
        self.release_buffers()
        self._build_gen += 1
        gen = self._build_gen
        self._tracks_ready = False
        self._build_state = BuildState.BUILDING

        def _worker():
            try:
                song = self.song_handle.get_song()
                buffers = self.synth.render_all_tracks_1x(song, master_gain=0.85)
                if self._build_gen != gen:
                    self._build_state = BuildState.CANCELLED
                    return
                self._track_buffers_1x = [buffers[i] for i in sorted(buffers.keys())]
                self._track_volumes = [float(tr.volume) for tr in song.tracks]
                self._track_muted = [bool(tr.is_muted) for tr in song.tracks]
                self._solo_idx = None
                self._tracks_ready = True
                self._build_state = BuildState.READY
                self._stretch_cache.clear()
                self._rebuild_playback_buffer_async(keep_pos=True, with_preroll=True)
                # C1: автовосстановление привязки MP3/WAV по (source_sha256, timeline_sha256)
                try:
                    self.restore_mp3_binding()
                except Exception:
                    pass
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

    def release_buffers(self) -> None:
        """C0: явное освобождение старых буферов (смена песни / сброс кэша).

        Увеличивает обе генерации (отменяет фоновые задачи synth и mp3),
        удаляет ссылки на буферы, чистит кэш WSOLA, сбрасывает подготовленные
        буферы AudioOut (через set_prepared_audio с пустыми массивами) и просит
        сборщик мусора освободить память (del + gc.collect()).
        """
        self._synth_gen += 1
        self._mp3_gen += 1
        self._mp3_sync_gen += 1
        old_buffers = self._track_buffers_1x
        self._track_buffers_1x = []
        del old_buffers
        self._stretch_cache.clear()
        # C3: сбрасываем кэш петель и loop-буфер MP3 (память освобождается)
        self._loop_cache.clear()
        self._mp3_loop_buf = None
        self._mp3_loop_active = False
        self._mp3_loop_state = None
        self._mp3_buf = None
        self._mp3_raw_buf = None
        self._mp3_aligned = False
        self._mp3_result = None
        self._mp3_env = None
        self._mp3_peaks_gen += 1
        self._mp3_pending_gen = self._mp3_gen
        try:
            # C1: отменяем незавершённое декодирование MP3 (генерация уже выросла)
            self._mp3_loader.cancel()
        except Exception:
            pass
        self._tracks_ready = False
        self._is_rebuilding_buffer = False
        self._rebuild_pending = False
        self._pending_rebuild_args = None
        self._build_state = BuildState.CANCELLED
        audio = self.audio
        if audio is not None:
            try:
                audio.set_prepared_audio(
                    preroll_buf=np.zeros((0, 2), dtype=np.float32),
                    track_bufs=[],
                    track_gains=[],
                    is_loop=False,
                    orig_start_sample=0,
                    orig_span_samples=1,
                    speed_factor=1.0,
                    target_orig_sample=None,
                    metro_buf=None,
                    preroll_each_loop=False,
                )
            except Exception:
                pass
        # C1: снимаем аффинный снимок MP3 в AudioOut (буфер уже освобождён)
        self._publish_mp3_state()
        gc.collect()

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
        return -float(self._preroll_beats) * (1.0 - frac)

    @property
    def count_in_visual_pulse(self) -> bool:
        """B5.4: True при рабочем темпе > 180 BPM — UI показывает мягкий пульс без цифр."""
        return bool(self._count_in_visual_only)

    @property
    def count_in_pulse_beats(self) -> float:
        """B5.4: ширина одной «крупной доли» пульса (2.0 при темпе > 180 BPM)."""
        return float(self._preroll_pulse_beats)

    @property
    def preroll_total_samples(self) -> int:
        return int(self._preroll_total_samples)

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
        sr = self._sample_rate()
        # Знак как в core/audio_clocks.py: положительный sync_offset_ms = курсор отстаёт.
        off = int(self._offsets.sync_offset_samples(sr))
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

    # --- Отсчёт / разгон петли (B5.4) ---

    def _count_in_plan(self, song: Song, start_s: int, speed: float):
        """План отсчёта перед точкой старта / точкой A (чистая логика core/count_in.py)."""
        return plan_count_in(
            song,
            start_s,
            bars=self.count_in_bars,
            mode=self.count_in_mode,
            loop_mode=self.count_in_loop_mode,
            speed=speed,
        )

    def _publish_preroll_state(self, plan) -> None:
        """Публикует метаданные отсчёта для UI (только из GUI-потока или после проверки _build_gen)."""
        self._preroll_beats = float(plan.beats)
        self._preroll_pulse_beats = float(plan.pulse_beats)
        self._count_in_visual_only = bool(plan.visual_pulse_only)
        self._preroll_each_loop = bool(plan.repeat_each_loop)
        self._preroll_clicks = int(plan.clicks)

    def _mix_preroll_tracks(self, track_bufs: list[np.ndarray], target_len: int) -> np.ndarray:
        """Сводит дорожки такта A − 1 в один буфер той же длины, что и preroll."""
        mix = np.zeros((max(0, int(target_len)), 2), dtype=np.float32)
        if not track_bufs or target_len <= 0:
            return mix
        gains = self._compute_effective_gains()
        active = 0
        for i, buf in enumerate(track_bufs):
            g = gains[i] if i < len(gains) else 0.0
            if g <= 1e-4:
                continue
            take = min(int(target_len), buf.shape[0])
            if take > 0:
                mix[:take] += buf[:take] * g
                active += 1
        if active > 1:
            mix *= 1.0 / float(np.sqrt(active))
        np.clip(mix, -1.0, 1.0, out=mix)
        return mix

    def _build_count_in_buffer(
        self,
        song: Song,
        plan,
        speed: float,
        allow_wsola_compute: bool = True,
    ) -> np.ndarray:
        """B5.4: preroll-буфер по готовому плану — клики метронома или такт A − 1.

        Буфер играет ПЕРЕД телом петли, поэтому audible_sample_pos песни не сдвигается.
        """
        total = int(plan.total_samples)
        if plan.mode == MODE_NONE or total <= 0:
            return np.zeros((0, 2), dtype=np.float32)

        sr = song.sample_rate
        if plan.mode == MODE_CLICKS:
            buf = np.zeros((total, 2), dtype=np.float32)
            if plan.pulse_samples <= 0 or plan.clicks <= 0:
                return buf
            vol = max(0.35, self.metro_volume)
            ppb = max(1, int(plan.clicks // max(1, plan.bars))) if plan.bars > 0 else int(plan.clicks)
            stick_first = render_stick_click(sr, is_first=True) * vol
            stick_reg = render_stick_click(sr, is_first=False) * vol
            for c in range(int(plan.clicks)):
                pos = c * int(plan.pulse_samples)
                if pos >= total:
                    break
                clk = stick_first if (c % ppb == 0) else stick_reg
                take = min(clk.shape[0], total - pos)
                buf[pos : pos + take] += clk[:take]
            return buf

        # Музыкальный разгон: такт A − 1 вплоть до точки старта
        track_bufs, metro_buf = self._slice_tracks_and_metro(
            song,
            int(plan.preroll_start_sample),
            int(plan.preroll_end_sample),
            speed,
            allow_wsola_compute=allow_wsola_compute,
        )
        mix = self._mix_preroll_tracks(track_bufs, total)
        if self.metro_mode != "off" and metro_buf is not None and metro_buf.shape[0] > 0:
            take = min(total, metro_buf.shape[0])
            if take > 0:
                mix[:take] += metro_buf[:take] * self.metro_volume
        # C3: музыкальный разгон звучит в том же строе, что и петля (длина сохраняется)
        pitch = int(self._pitch_semitones)
        if pitch != 0 and mix.shape[0] > 0:
            try:
                shifted, _status = pitch_shift(mix, pitch, sr)
            except Exception:
                shifted = None
            if shifted is not None and int(getattr(shifted, "shape", (0,))[0]) > 0:
                if shifted.shape[0] >= total:
                    mix = np.ascontiguousarray(shifted[:total], dtype=np.float32)
                else:
                    pad = np.zeros((total - shifted.shape[0], shifted.shape[1]), dtype=np.float32)
                    mix = np.vstack([shifted, pad]).astype(np.float32, copy=False)
        return mix

    # --- Слайсинг с WSOLA ---

    def _slice_tracks_and_metro(
        self,
        song: Song,
        start_s: int,
        end_s: int,
        speed: float,
        allow_wsola_compute: bool = True,
        pitch_ratio: float = 1.0,
    ) -> tuple[list[np.ndarray], np.ndarray]:
        if not self._track_buffers_1x:
            return [], np.zeros((0, 2), dtype=np.float32)

        sr = song.sample_rate
        max_len = self._track_buffers_1x[0].shape[0]
        s0 = max(0, min(start_s, max_len - 1))
        s1 = max(s0 + 1, min(end_s, max_len))
        orig_span = s1 - s0

        metro_1x = self._build_metro_1x_range(song, s0, s1)

        # C3: pitch_ratio != 1.0 — транспонирование только ресемплом (без WSOLA);
        # WSOLA + pitch для петель делает кэш петель (LoopStretchCache).
        try:
            ratio = float(pitch_ratio)
        except (TypeError, ValueError):
            ratio = 1.0
        ratio = max(0.10, min(2.5, ratio))
        has_pitch = abs(ratio - 1.0) > 1e-6
        combined = max(0.10, float(speed) * ratio)

        if abs(speed - 1.0) < 1e-3 and not has_pitch:
            return [b[s0:s1] for b in self._track_buffers_1x], metro_1x

        target_len = max(1, int(round(orig_span / combined)))
        use_wsola = (
            (not has_pitch)
            and (orig_span >= MIN_SAMPLES_FOR_WSOLA)
            and (orig_span <= int(MAX_STRETCH_SECONDS * sr))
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
            track_bufs.append(resample_fast(sliced, combined))

        if metro_1x.shape[0] == 0:
            metro_stretched = np.zeros((target_len, 2), dtype=np.float32)
        else:
            metro_stretched = resample_fast(metro_1x, combined)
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
        self._build_state = BuildState.BUILDING
        self._last_stretch_engine = "none"
        self._last_stretch_error = ""
        saved_sample = self.audible_sample_pos if keep_pos else None

        def _worker():
            try:
                song = self.song_handle.get_song()
                total = song.total_samples()
                if total <= 0 or self._build_gen != gen:
                    self._build_state = BuildState.CANCELLED
                    return
                if self.loop is None:
                    self.loop = LoopRegion(0, total, self.current_speed_factor, 0.05, 0)

                start_s = max(0, min(self.loop.start_sample, total - 1))
                end_s = max(start_s + 1, min(self.loop.end_sample, total))
                is_loop = (end_s - start_s) < total
                spd = self.current_speed_factor

                plan = self._count_in_plan(song, start_s, spd) if with_preroll else EMPTY_PLAN
                preroll_buf = self._build_count_in_buffer(
                    song, plan, spd, allow_wsola_compute=True
                )
                pitch = int(self._pitch_semitones)
                ratio = self._pitch_ratio()
                combined = max(0.10, float(spd) * ratio)

                # C3: петля со speed/pitch -> кэш петель (один проход WSOLA, MP3 тоже)
                loop_path_used = False
                mp3_loop = None
                if is_loop and (pitch != 0 or abs(spd - 1.0) > 1e-3):
                    def _cancelled() -> bool:
                        return self._build_gen != gen

                    built = self._build_loop_buffers(
                        song, start_s, end_s, spd, gen, _cancelled, allow_compute=True
                    )
                    if built is not None:
                        track_bufs, metro_buf, mp3_loop = built
                        loop_path_used = True
                if not loop_path_used:
                    track_bufs, metro_buf = self._slice_tracks_and_metro(
                        song,
                        start_s,
                        end_s,
                        spd,
                        allow_wsola_compute=True,
                        pitch_ratio=(1.0 if is_loop else ratio),
                    )
                if self._build_gen != gen:
                    self._build_state = BuildState.CANCELLED
                    return

                audio_speed = spd if loop_path_used else combined
                published = self._apply_loop_buffers(
                    track_bufs,
                    metro_buf,
                    mp3_loop,
                    gen,
                    start_s,
                    end_s,
                    audio_speed,
                    preroll_buf,
                    plan,
                    saved_sample,
                    is_loop,
                )
                if not published:
                    return
                self._build_state = BuildState.READY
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
        prev_start = self.loop.start_sample if self.loop is not None else -1
        prev_end = self.loop.end_sample if self.loop is not None else -1
        if prev_start != s0 or prev_end != s1:
            # C3: границы петли изменились — инвалидируем только пересекающиеся записи
            self._loop_cache.invalidate(start_sample=s0, end_sample=s1)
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

        plan = self._count_in_plan(song, actual_start, spd)
        preroll_buf = self._build_count_in_buffer(song, plan, spd, allow_wsola_compute=False)

        pitch = int(self._pitch_semitones)
        ratio = self._pitch_ratio()
        combined = max(0.10, float(spd) * ratio)
        loop_built = False
        mp3_loop = None
        if is_loop and (pitch != 0 or abs(spd - 1.0) > 1e-3):
            # C3: петля со speed/pitch — берём из кэша (обычно прогрет фоновой сборкой)
            built = self._build_loop_buffers(
                song, actual_start, end_s, spd, self._build_gen, None, allow_compute=True
            )
            if built is not None:
                track_bufs, metro_buf, mp3_loop = built
                loop_built = True
        if not loop_built:
            track_bufs, metro_buf = self._slice_tracks_and_metro(
                song,
                actual_start,
                end_s,
                spd,
                allow_wsola_compute=False,
                pitch_ratio=(1.0 if is_loop else ratio),
            )
        audio_speed = spd if loop_built else combined

        self._preroll_total_samples = int(preroll_buf.shape[0])
        self._publish_preroll_state(plan)
        self._play_start_sample = actual_start
        self.audio.metro_gain = 0.0 if self.metro_mode == "off" else self.metro_volume
        self.audio.set_prepared_audio(
            preroll_buf=preroll_buf,
            track_bufs=track_bufs,
            track_gains=self._compute_effective_gains(),
            is_loop=is_loop,
            orig_start_sample=actual_start,
            orig_span_samples=(end_s - actual_start),
            speed_factor=audio_speed,
            target_orig_sample=None,
            metro_buf=metro_buf,
            preroll_each_loop=self._preroll_each_loop,
        )
        self._publish_loop_mp3_state(mp3_loop, actual_start, end_s)
        self.audio.start()
        self._is_playing = True

    def stop(self) -> None:
        self._build_gen += 1
        if self._is_playing:
            self._play_start_sample = self.audible_sample_pos
        self._is_playing = False
        self.audio.stop()