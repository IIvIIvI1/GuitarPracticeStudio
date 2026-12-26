import numpy as np
from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.i18n import tr
from ui.widgets.sync_points_overlay import SyncPointsOverlay

# --- Геометрия (B5.3): сверху полоса секций, ниже — тело карты с петлёй A-B ---
CARD_PAD = 6.0
STRIP_TOP = 3.0
STRIP_BOTTOM = 17.0   # базовая полоса для высоты 48 px (legacy-константа)
BODY_TOP = 19.0       # базовое тело для высоты 48 px (legacy-константа)
MIN_LABEL_W = 24.0
WIDGET_HEIGHT = 58        # C3.2: компактная высота в обычном режиме
WIDGET_HEIGHT_SYNC = 128  # C3.4: раскрытие в sync-режиме (две дорожки пиков по 28 px)
STRIP_H_REF = 24.0        # высота полосы секций при 96 px (масштабируется от высоты)
STRIP_H_MAX = 24.0        # C3.4: полоса секций не растёт выше 24 px (место для пиков)
ZOOM_LEVELS = (1, 2, 4)   # C3.1: горизонтальный зум в режиме синхронизации
PEAK_ROW_H = 28.0         # C3.4: высота одной дорожки пиков (было ~7 px)
PEAK_ROW_GAP = 2.0        # C3.3: зазор между полосами пиков Tab и MP3
PEAK_STRIP_H = 2.0 * PEAK_ROW_H + PEAK_ROW_GAP  # C3.4: 58 px на обе дорожки
PEAK_COLUMN_W = 1.0       # C3.3: ширина столбика пика (1 px)
PEAK_MIN_H = 1.5          # C3.4: минимальная видимая высота пика
PEAK_CAP_RATIO = 0.55     # C3.4: доля высоты строки, выше которой рисуется шапка
BAR_LINE_W = 1.0          # C3.4: ширина риски начала такта
BAR_LABEL_GAP = 10.0      # C3.4: минимальный зазор между подписями тактов
BAR_LABEL_H = 12.0        # C3.4: высота прямоугольника подписи такта

# Палитра секций: ключевые слова названия (ru + en) -> индекс цвета
_SECTION_KEYWORDS = (
    ("intro", 0),
    ("вступ", 0),
    ("verse", 1),
    ("куплет", 1),
    ("chorus", 2),
    ("припев", 2),
    ("bridge", 3),
    ("бридж", 3),
    ("solo", 4),
    ("соло", 4),
    ("outro", 5),
    ("harmony", 5),
    ("coda", 5),
)
_SECTION_RGB = (
    (74, 127, 158),   # 0 intro           — стальной синий
    (16, 185, 129),   # 1 verse           — изумруд (главный акцент)
    (217, 139, 58),   # 2 chorus          — янтарь
    (125, 107, 176),  # 3 bridge          — фиолет
    (192, 106, 138),  # 4 solo            — роза
    (107, 98, 87),    # 5 outro/harmony/… — тёплый серый
)
_DEFAULT_SECTION = 5


def section_palette_id(title: str) -> int:
    """B5.3: индекс цвета палитры секций по названию (Intro/Verse/Chorus/…)."""
    low = str(title or "").strip().lower()
    for key, idx in _SECTION_KEYWORDS:
        if key in low:
            return idx
    return _DEFAULT_SECTION


class MinimapWidget(QWidget):
    """Сквозная карта всей композиции: плашки секций, петля A-B, тепловая карта ошибок.

    B5.3: верхняя полоса (3..17 px) — секции песни, основное тело — петля A-B.
    Приоритет hit-test: клик по полосе всегда обрабатывается как выбор секции
    и никогда не сбрасывает/не сдвигает петлю A-B.
    """

    seekSegment = Signal(int)        # клик в теле: перейти к сегменту
    seekSection = Signal(int)        # клик по плашке секции: seg_index начала секции
    loopRangeSelected = Signal(int, int)  # перетаскивание в теле: индексы сегментов A..B
    sync_map_changed = Signal(object)     # C2: карта опорных точек изменена в overlay
    zoom_changed = Signal(int)            # C3.1: уровень зума 1x/2x/4x
    view_changed = Signal(int)            # C3.1: сдвиг видимого окна (view_start_sample)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(WIDGET_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

        self._segments = []
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts = {}

        self._sections = []
        self._hover_section = None
        self._lang = "ru"

        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False

        # C3.1: горизонтальный зум и видимое окно в режиме синхронизации
        self._zoom = 1
        self._view_start_sample = 0
        self._tab_total = 0
        self._mp3_total = 0
        self._strip_bottom = STRIP_BOTTOM
        self._view_start_ratio = 0.0
        self._view_span_ratio = 1.0

        # C2: редактор опорных точек синхронизации поверх карты (скрыт по умолчанию)
        self._sync_editing = False
        self._loop_dragging_enabled = True
        self._sync_overlay = SyncPointsOverlay(self)
        self._sync_overlay.setGeometry(self.rect())
        self._sync_overlay.setVisible(False)
        self._sync_overlay.sync_map_changed.connect(self._on_sync_map_changed)

        # C3.3: пиковые огибающие Tab/MP3 (полоса под телом карты в sync-режиме)
        self._tab_env = None
        self._mp3_env = None
        self._mp3_offset_ms = 0
        self._peak_rects_tab = []
        self._peak_rects_mp3 = []
        self._peak_strip_top = 0.0
        self._peak_strip_bottom = 0.0
        # C3.4: яркие «шапки» пиков, сетка тактов и дорожки (кэш — только чтение в paint)
        self._peak_caps_tab = []
        self._peak_caps_mp3 = []
        self._measure_starts = []
        self._measure_numbers = []
        self._sample_rate_hint = 48000
        self._bar_lines = []
        self._bar_labels = []
        self._tab_row_top = 0.0
        self._mp3_row_top = 0.0

        # Кэш отрисовки и геометрии (в paintEvent ничего не создаём)
        self._inner_x = CARD_PAD
        self._inner_w = 10.0
        self._body_top = BODY_TOP
        self._body_bottom = WIDGET_HEIGHT - CARD_PAD
        self._card_rect = QRectF(0.5, 0.5, 1.0, 1.0)
        self._strip_rect = QRectF(CARD_PAD, STRIP_TOP, 10.0, STRIP_BOTTOM - STRIP_TOP)
        self._sec_rects = []
        self._sec_text_rects = []
        self._sec_labels = []
        self._bars = []
        self._loop_rect = None
        self._preview_rect = None
        self._playhead_x = CARD_PAD

        self._build_caches()
        self._rebuild_geometry()

    # --- Кэш кистей/шрифтов (один раз) ---

    def _build_caches(self) -> None:
        self._pen_card = QPen(QColor("#241e1a"), 1.0)
        self._brush_card = QBrush(QColor("#151210"))

        self._pen_loop = QPen(QColor("#10b981"), 1.0)
        self._brush_loop = QBrush(QColor(16, 185, 129, 36))
        self._brush_loop_preview = QBrush(QColor(16, 185, 129, 70))

        self._brush_err_hi = QBrush(QColor("#ef4444"))
        self._brush_err_mid = QBrush(QColor("#f59e0b"))
        # C3.2: деликатная, менее контрастная гребёнка плотности
        self._brush_done = QBrush(QColor(59, 155, 126, 140))
        self._brush_future = QBrush(QColor(59, 49, 43, 170))

        self._pen_playhead = QPen(QColor("#10b981"), 2.2)

        # C3.3: полупрозрачные кисти полосы пиков (Tab — изумруд, MP3 — светло-изумруд)
        # C3.4: читаемые дорожки 28 px — база #10b981 + яркие «шапки» #34d399
        self._brush_peak_tab = QBrush(QColor(16, 185, 129, 190))
        self._brush_peak_mp3 = QBrush(QColor(16, 185, 129, 200))
        self._brush_peak_tab_hi = QBrush(QColor(52, 211, 153, 230))
        self._brush_peak_mp3_hi = QBrush(QColor(52, 211, 153, 255))

        # C3.4: сетка тактов (полупрозрачные риски + подписи «Т.N»/«B.N»)
        self._brush_bar_line = QBrush(QColor(245, 238, 230, 38))
        self._pen_bar_text = QPen(QColor(245, 238, 230, 150))
        self._bar_font = QFont("Segoe UI", 7)
        self._bar_fm = QFontMetrics(self._bar_font)
        self._bar_text_flags = int(Qt.AlignLeft | Qt.AlignTop)

        self._sec_font = QFont("Segoe UI", 8)
        self._sec_fm = QFontMetrics(self._sec_font)
        self._pen_sec_text = QPen(QColor("#f5eee6"))
        self._sec_text_flags = int(Qt.AlignVCenter | Qt.AlignLeft)

        self._sec_fills = []
        self._sec_borders = []
        self._sec_fills_hover = []
        self._sec_borders_hover = []
        for (r, g, b) in _SECTION_RGB:
            self._sec_fills.append(QBrush(QColor(r, g, b, 60)))
            self._sec_borders.append(QPen(QColor(r, g, b, 170), 1.0))
            self._sec_fills_hover.append(QBrush(QColor(r, g, b, 110)))
            self._sec_borders_hover.append(QPen(QColor(r, g, b, 255), 1.0))

    # --- Публичное API ---

    def set_song_data(self, segments, sections=None, lang=None):
        self._segments = list(segments or [])
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts.clear()
        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False
        self.set_sections(sections or [], lang=lang)

    def set_language(self, lang) -> None:
        """B5.4/C3.4: язык подсказки секции и подписей тактов («Т.N» / «B.N»)."""
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self._sync_overlay.set_language(self._lang)
        self.setToolTip(self._section_tooltip(self._hover_section))
        if self._measure_starts:
            self._rebuild_geometry()
        self.update()

    def set_sections(self, sections, lang=None):
        """B5.3: секции в нормализованных долях [0..1] (см. ui/song_adapter.sections_to_minimap)."""
        if lang is not None:
            self._lang = "en" if str(lang).strip().lower().startswith("en") else "ru"
        cleaned = []
        for sec in sections or []:
            if not isinstance(sec, dict):
                continue
            title = str(sec.get("title", "") or "").strip()
            if not title:
                continue
            try:
                r0 = float(sec.get("start_ratio", 0.0))
                r1 = float(sec.get("end_ratio", 0.0))
                seg_index = int(sec.get("seg_index", 0))
            except (TypeError, ValueError):
                continue
            r0 = max(0.0, min(1.0, r0))
            r1 = max(0.0, min(1.0, r1))
            if r1 <= r0:
                continue
            try:
                sm = sec.get("start_measure")
                em = sec.get("end_measure")
                start_measure = int(sm) if sm is not None else None
                end_measure = int(em) if em is not None else None
            except (TypeError, ValueError):
                start_measure = None
                end_measure = None
            cleaned.append(
                {
                    "title": title,
                    "start_ratio": r0,
                    "end_ratio": r1,
                    "seg_index": seg_index,
                    "start_measure": start_measure,
                    "end_measure": end_measure,
                    "palette": section_palette_id(title),
                }
            )
        cleaned.sort(key=lambda d: d["start_ratio"])
        self._sections = cleaned
        self._hover_section = None
        self.setToolTip("")
        self._rebuild_geometry()
        self.update()

    def set_state(self, current_idx, loop_start=0, loop_end=None):
        self._current_idx = max(0, int(current_idx))
        self._loop_start = max(0, int(loop_start))
        self._loop_end = loop_end
        self._rebuild_overlay_rects()
        self.update()

    def mark_error(self, seg_idx):
        self._error_counts[seg_idx] = self._error_counts.get(seg_idx, 0) + 1
        self.update()

    def clear_errors(self):
        self._error_counts.clear()
        self.update()

    # --- C2: редактор опорных точек синхронизации ---

    @property
    def sync_overlay(self) -> SyncPointsOverlay:
        """Оверлей редактора точек синхронизации (для проводки и тестов)."""
        return self._sync_overlay

    def is_sync_editing(self) -> bool:
        return self._sync_editing

    def set_sync_editing_enabled(self, enabled: bool) -> None:
        """Включает/выключает редактор точек.

        В режиме редактирования overlay лежит поверх карты и перехватывает
        клики/drag (приоритет: точки синхронизации > полоса секций > тело),
        а перетаскивание петли A-B отключается.
        """
        enabled = bool(enabled)
        self._sync_editing = enabled
        self._loop_dragging_enabled = not enabled
        self._sync_overlay.setVisible(enabled)
        # C3.2: адаптивная высота — 96 px только в режиме редактирования синхронизации
        target_h = WIDGET_HEIGHT_SYNC if enabled else WIDGET_HEIGHT
        if self.height() != target_h or self.minimumHeight() != target_h:
            self.setFixedHeight(target_h)
            self._rebuild_geometry()
            self._sync_overlay.setGeometry(self.rect())
        if enabled:
            self._sync_overlay.raise_()
            self._drag_anchor = None
            self._drag_current = None
            self._dragging = False
            self._sync_overlay_view()
            self._rebuild_overlay_rects()
        else:
            # C3.1: вне режима синхронизации зум всегда 1x (как раньше)
            had_zoom = self._zoom != 1 or self._view_start_sample != 0
            self._zoom = 1
            self._view_start_sample = 0
            self._sync_overlay_view()
            if had_zoom:
                self._rebuild_geometry()
                self.zoom_changed.emit(1)
        self.update()

    def set_sync_map(self, sync_map) -> None:
        """Передаёт карту опорных точек в overlay (без эмита sync_map_changed)."""
        self._sync_overlay.set_sync_map(sync_map)
        # C3.3: окно пиков MP3 зависит от карты — пересчитываем кэш
        self._rebuild_peak_rects()
        self.update()

    def set_durations(self, tab_samples: int, mp3_samples: int) -> None:
        """Длительности в сэмплах: табулатура и декодированный MP3."""
        try:
            self._tab_total = max(0, int(tab_samples or 0))
        except (TypeError, ValueError):
            self._tab_total = 0
        try:
            self._mp3_total = max(0, int(mp3_samples or 0))
        except (TypeError, ValueError):
            self._mp3_total = 0
        self._clamp_view_start()
        self._sync_overlay.set_song_duration(self._tab_total, self._mp3_total)
        self._sync_overlay_view()
        self._rebuild_geometry()
        self.update()

    # --- C3.3: пиковые огибающие Tab/MP3 на мини-карте ---

    @property
    def peak_rects_tab(self) -> list:
        """Кэш прямоугольников пиков Tab (только чтение; используется тестами)."""
        return self._peak_rects_tab

    @property
    def peak_rects_mp3(self) -> list:
        """Кэш прямоугольников пиков MP3 (только чтение; используется тестами)."""
        return self._peak_rects_mp3

    def has_peaks(self) -> bool:
        return bool(self._peak_rects_tab or self._peak_rects_mp3)

    def set_peak_envelopes(self, tab_env=None, mp3_env=None, mp3_offset_ms: int = 0) -> None:
        """C3.3: огибающие пиков Tab/MP3 и сдвиг MP3 для полосы под картой.

        Рисуются только в режиме синхронизации (set_sync_editing_enabled(True)).
        """
        self._tab_env = tab_env
        self._mp3_env = mp3_env
        try:
            self._mp3_offset_ms = int(mp3_offset_ms or 0)
        except (TypeError, ValueError):
            self._mp3_offset_ms = 0
        self._rebuild_peak_rects()
        self.update()

    # --- C3.4: сетка тактов и яркие «шапки» пиков ---

    @property
    def bar_lines(self) -> list:
        """Кэш вертикальных рисок тактов (QRectF, только чтение; для тестов)."""
        return self._bar_lines

    @property
    def bar_labels(self) -> list:
        """Кэш подписей тактов [(QRectF, str)] (только чтение; для тестов)."""
        return self._bar_labels

    @property
    def peak_caps_tab(self) -> list:
        """Кэш ярких «шапок» пиков Tab (только чтение; для тестов)."""
        return self._peak_caps_tab

    @property
    def peak_caps_mp3(self) -> list:
        """Кэш ярких «шапок» пиков MP3 (только чтение; для тестов)."""
        return self._peak_caps_mp3

    def set_measure_grid(self, measure_starts, measure_numbers=None, sample_rate: int = 48000) -> None:
        """C3.4: начала тактов (сэмплы) + номера -> риски и подписи «Т.N»/«B.N».

        Сетка живёт в координатах видимого окна зума и пересчитывается в
        _rebuild_geometry; overlay получает те же данные для подписи точки.
        """
        raw_num = list(measure_numbers or [])
        pairs = []
        for i, value in enumerate(list(measure_starts or [])):
            try:
                start = int(value)
            except (TypeError, ValueError):
                continue
            if start < 0:
                continue
            number = None
            if i < len(raw_num):
                try:
                    number = int(raw_num[i])
                except (TypeError, ValueError):
                    number = None
            pairs.append((start, number))
        pairs.sort(key=lambda pair: pair[0])
        starts: list[int] = []
        numbers: list[int] = []
        for start, number in pairs:
            starts.append(start)
            numbers.append(int(number) if number is not None else len(starts))
        self._measure_starts = starts
        self._measure_numbers = numbers
        try:
            self._sample_rate_hint = max(1, int(sample_rate or 48000))
        except (TypeError, ValueError):
            self._sample_rate_hint = 48000
        self._sync_overlay.set_measure_grid(starts, numbers, sample_rate=self._sample_rate_hint)
        self._rebuild_geometry()
        self.update()

    # --- C3.1: горизонтальный зум 1x/2x/4x и прокрутка видимого окна ---

    def zoom_level(self) -> int:
        return int(self._zoom)

    def set_zoom(self, level) -> None:
        """Уровень зума 1x/2x/4x; вне режима синхронизации всегда 1x."""
        try:
            lvl = int(level)
        except (TypeError, ValueError):
            lvl = 1
        if lvl not in ZOOM_LEVELS:
            lvl = min(ZOOM_LEVELS, key=lambda z: abs(z - lvl))
        if not self._sync_editing:
            lvl = 1
        if lvl == self._zoom:
            return
        self._zoom = lvl
        if lvl == 1:
            self._view_start_sample = 0
        else:
            self._clamp_view_start()
        self._apply_view()
        self.zoom_changed.emit(int(self._zoom))

    def view_span_samples(self) -> int:
        """Ширина видимого окна в сэмплах (tab_total / zoom)."""
        if self._tab_total <= 0:
            return 0
        return max(1, int(self._tab_total) // max(1, int(self._zoom)))

    def view_start_sample(self) -> int:
        if self._tab_total <= 0:
            return 0
        return int(self._view_start_sample)

    def set_view_start_sample(self, sample) -> None:
        """Сдвигает видимое окно (используется скроллбаром и колесом мыши)."""
        try:
            value = max(0, int(sample))
        except (TypeError, ValueError):
            value = 0
        if self._tab_total > 0:
            span = self.view_span_samples()
            value = min(value, max(0, self._tab_total - span))
        if value == self._view_start_sample:
            return
        self._view_start_sample = value
        self._apply_view()

    def scroll_view(self, delta_samples) -> None:
        """Прокрутка видимого окна на delta_samples (знак: + вправо по песне)."""
        if self._zoom <= 1 or self._tab_total <= 0:
            return
        try:
            delta = int(delta_samples)
        except (TypeError, ValueError):
            return
        self.set_view_start_sample(self._view_start_sample + delta)

    def _clamp_view_start(self) -> None:
        if self._tab_total <= 0:
            self._view_start_sample = 0
            return
        span = self.view_span_samples()
        self._view_start_sample = max(
            0, min(int(self._view_start_sample), max(0, self._tab_total - span))
        )

    def _sync_overlay_view(self) -> None:
        if self._zoom > 1 and self._tab_total > 0:
            self._sync_overlay.set_view(self._view_start_sample, self.view_span_samples())
        else:
            self._sync_overlay.set_view(0, 0)

    def _apply_view(self) -> None:
        self._clamp_view_start()
        self._sync_overlay_view()
        self._rebuild_geometry()
        try:
            self.view_changed.emit(self.view_start_sample())
        except Exception:
            pass
        self.update()

    def wheelEvent(self, event):
        """C3.1: колесо мыши прокручивает видимое окно при зуме > 1."""
        if self._sync_editing and self._zoom > 1 and self._tab_total > 0:
            delta_y = event.angleDelta().y() or event.angleDelta().x()
            if delta_y:
                step = max(1, int(self.view_span_samples() * 0.1))
                self.scroll_view(-step if delta_y > 0 else step)
                event.accept()
                return
        super().wheelEvent(event)

    def _on_sync_map_changed(self, sync_map) -> None:
        try:
            self.sync_map_changed.emit(sync_map)
        except Exception:
            pass
        # C3.3: карта изменилась — пересчитываем окно пиков MP3
        self._rebuild_peak_rects()
        self.update()

    # --- Геометрия (пересчитывается только при resize/смене данных/состояния) ---

    def _ratio_to_x(self, ratio: float) -> float:
        """C3.1: доля песни [0..1] -> x в координатах видимого окна зума."""
        return self._inner_x + ((ratio - self._view_start_ratio) / self._view_span_ratio) * self._inner_w

    def _x_to_ratio(self, x: float) -> float:
        """C3.1: x -> доля песни [0..1] с учётом видимого окна зума."""
        screen = (float(x) - self._inner_x) / max(1.0, self._inner_w)
        return self._view_start_ratio + screen * self._view_span_ratio

    def _update_view_ratios(self) -> None:
        """C3.1: пересчёт видимого окна (доли 0..1) из зума и view_start_sample."""
        if self._zoom > 1 and self._tab_total > 0:
            span = self.view_span_samples()
            start = max(0, min(self._view_start_sample, max(0, self._tab_total - span)))
            self._view_start_ratio = start / float(self._tab_total)
            self._view_span_ratio = max(1e-6, span / float(self._tab_total))
        else:
            self._view_start_ratio = 0.0
            self._view_span_ratio = 1.0

    def _rebuild_geometry(self) -> None:
        w = float(self.width())
        h = float(self.height())
        self._inner_x = CARD_PAD
        self._inner_w = max(10.0, w - 2.0 * CARD_PAD)
        # C3.1: полоса секций и тело масштабируются пропорционально высоте (96 px -> полоса 24 px)
        # C3.4: при 128 px полоса секций ограничена STRIP_H_MAX, чтобы дорожки пиков были 28 px
        strip_h = min(STRIP_H_MAX, max(12.0, STRIP_H_REF * (h / 96.0)))
        self._strip_bottom = STRIP_TOP + strip_h
        self._body_top = self._strip_bottom + 2.0
        # C3.3/C3.4: в режиме синхронизации снизу резервируем полосу пиков Tab/MP3
        # (+1 px зазор до дорожек, чтобы каждая дорожка была ровно PEAK_ROW_H = 28 px)
        peak_reserve = (PEAK_STRIP_H + 1.0) if self._sync_editing else 0.0
        self._body_bottom = max(self._body_top + 6.0, h - CARD_PAD - peak_reserve)
        if self._sync_editing:
            self._peak_strip_top = self._body_bottom + 1.0
            self._peak_strip_bottom = max(self._peak_strip_top, h - CARD_PAD)
            self._tab_row_top = self._peak_strip_top
            self._mp3_row_top = self._peak_strip_top + PEAK_ROW_H + PEAK_ROW_GAP
        else:
            self._peak_strip_top = 0.0
            self._peak_strip_bottom = 0.0
            self._tab_row_top = 0.0
            self._mp3_row_top = 0.0
        # C3.4: якоря точек синхронизации — центры дорожек пиков (или по высоте)
        if self._sync_editing and self._tab_row_top > 0.0:
            self._sync_overlay.set_anchor_ys(
                int(round(self._tab_row_top + PEAK_ROW_H * 0.5)),
                int(round(self._mp3_row_top + PEAK_ROW_H * 0.5)),
            )
        else:
            self._sync_overlay.set_anchor_ys(0, 0)
        self._update_view_ratios()

        self._card_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        self._strip_rect = QRectF(self._inner_x, STRIP_TOP, self._inner_w, strip_h)

        # Плашки секций + кэш обрезанных подписей (в координатах видимого окна)
        sec_rects = []
        sec_text_rects = []
        sec_labels = []
        for sec in self._sections:
            x0 = self._ratio_to_x(sec["start_ratio"])
            x1 = self._ratio_to_x(sec["end_ratio"])
            bx0 = max(self._inner_x, x0)
            bx1 = min(self._inner_x + self._inner_w, x1)
            if bx1 - bx0 < 1.0:
                sec_rects.append(QRectF(bx0, STRIP_TOP, 0.0, strip_h))
                sec_text_rects.append(QRectF(bx0, STRIP_TOP, 1.0, strip_h))
                sec_labels.append("")
                continue
            rect = QRectF(bx0, STRIP_TOP, max(2.0, bx1 - bx0 - 1.0), strip_h)
            sec_rects.append(rect)
            sec_text_rects.append(QRectF(rect.left() + 3.0, rect.top(), max(1.0, rect.width() - 5.0), strip_h))
            if rect.width() >= MIN_LABEL_W:
                avail = int(max(8.0, rect.width() - 6.0))
                sec_labels.append(self._sec_fm.elidedText(sec["title"], Qt.ElideRight, avail))
            else:
                sec_labels.append("")
        self._sec_rects = sec_rects
        self._sec_text_rects = sec_text_rects
        self._sec_labels = sec_labels

        # Столбики плотности нот внутри тела карты
        total = len(self._segments)
        bars = []
        if total > 0:
            step = max(1, total // int(max(40, self._inner_w // 3)))
            body_h = self._body_bottom - self._body_top
            for i in range(0, total, step):
                chunk = self._segments[i : i + step]
                notes_cnt = sum(len(s.get("pos") or []) for s in chunk)
                if notes_cnt == 0:
                    continue
                bx = self._ratio_to_x(i / float(total))
                bw = max(2.0, ((step / float(total)) / self._view_span_ratio) * self._inner_w - 0.6)
                if bx >= self._inner_x + self._inner_w:
                    continue
                if bx < self._inner_x:
                    bw -= self._inner_x - bx
                    bx = self._inner_x
                bw = min(bw, self._inner_x + self._inner_w - bx)
                if bw < 2.0:
                    continue
                bh = min(body_h * 0.42, 3.5 + (notes_cnt / float(step)) * 3.0)
                bh = max(2.0, bh)
                by = self._body_top + (body_h - bh) * 0.5
                bars.append((i, step, QRectF(bx, by, bw, bh)))
        self._bars = bars

        self._rebuild_peak_rects()
        self._rebuild_bar_grid()
        self._rebuild_overlay_rects()

    def _build_peak_row(self, env, window, top: float, row_h: float) -> tuple:
        """C3.4: (base_rects, cap_rects) одной дорожки пиков в окне window=(start, span).

        Высота столбика = sqrt(strength) * row_h (не ниже PEAK_MIN_H): тихие
        пики читаемы, громкие — во всю дорожку. Для столбиков выше
        PEAK_CAP_RATIO * row_h строится яркая «шапка» (#34d399).
        """
        empty = ([], [])
        if env is None or getattr(env, "is_empty", True):
            return empty
        try:
            win_start = int(window[0])
            win_span = int(window[1])
        except (TypeError, ValueError):
            return empty
        if win_span <= 0:
            return empty
        peaks = np.asarray(getattr(env, "peaks", ()), dtype=np.int64)
        strengths = np.asarray(getattr(env, "strengths", ()), dtype=np.float32)
        if peaks.size == 0 or strengths.size != peaks.size:
            return empty
        cols = max(1, int(round(float(self._inner_w))))
        step = float(win_span) / float(cols)
        if step <= 0.0:
            return empty
        edges = win_start + np.arange(cols + 1, dtype=np.float64) * step
        idx = np.searchsorted(peaks, edges, side="left")
        rects = []
        caps = []
        x0 = float(self._inner_x)
        bottom = top + row_h
        cap_limit = row_h * PEAK_CAP_RATIO
        for c in range(cols):
            a = int(idx[c])
            b = int(idx[c + 1])
            if b <= a:
                continue
            s = float(np.max(strengths[a:b]))
            if s <= 0.0:
                continue
            h = float(np.sqrt(min(1.0, s))) * row_h
            if h < PEAK_MIN_H:
                h = PEAK_MIN_H
            top_y = bottom - h
            rects.append(QRectF(x0 + float(c), top_y, PEAK_COLUMN_W, h))
            if h >= cap_limit:
                cap_h = max(1.0, h * 0.35)
                caps.append(QRectF(x0 + float(c), top_y, PEAK_COLUMN_W, cap_h))
        return rects, caps

    def _rebuild_peak_rects(self) -> None:
        """C3.3/C3.4: пересчёт прямоугольников и «шапок» пиков (вне paintEvent)."""
        if not self._sync_editing:
            self._peak_rects_tab = []
            self._peak_rects_mp3 = []
            self._peak_caps_tab = []
            self._peak_caps_mp3 = []
            return
        strip_h = max(1.0, float(self._peak_strip_bottom - self._peak_strip_top))
        row_h = max(1.0, min(PEAK_ROW_H, (strip_h - PEAK_ROW_GAP) / 2.0))
        tab_top = float(self._tab_row_top or self._peak_strip_top)
        mp3_top = float(self._mp3_row_top or (tab_top + row_h + PEAK_ROW_GAP))

        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if self._zoom > 1 and tab_total > 0:
            span = self.view_span_samples()
            start = max(0, min(int(self._view_start_sample), max(0, tab_total - span)))
            tab_win = (start, span)
        else:
            tab_win = (0, tab_total)

        tab_rects, tab_caps = self._build_peak_row(self._tab_env, tab_win, tab_top, row_h)

        mp3_rects = []
        mp3_caps = []
        if (
            self._mp3_env is not None
            and not getattr(self._mp3_env, "is_empty", True)
            and tab_total > 0
            and tab_win[1] > 0
        ):
            sr = int(getattr(self._mp3_env, "sample_rate", 48000) or 48000)
            off_s = int(round(float(self._mp3_offset_ms) * sr / 1000.0))
            smap = self._sync_overlay.sync_map
            t0 = int(tab_win[0])
            t1 = int(tab_win[0] + tab_win[1])
            try:
                m0 = int(round(float(smap.tab_to_mp3(t0 + off_s))))
                m1 = int(round(float(smap.tab_to_mp3(t1 + off_s))))
            except Exception:
                m0, m1 = t0 + off_s, t1 + off_s
            mp3_len = int(getattr(self._mp3_env, "duration_samples", 0) or 0)
            if mp3_len > 0:
                m0 = max(0, min(m0, mp3_len))
                m1 = max(0, min(m1, mp3_len))
            if m1 > m0:
                mp3_rects, mp3_caps = self._build_peak_row(
                    self._mp3_env, (m0, m1 - m0), mp3_top, row_h
                )
        self._peak_rects_tab = tab_rects
        self._peak_rects_mp3 = mp3_rects
        self._peak_caps_tab = tab_caps
        self._peak_caps_mp3 = mp3_caps

    def _rebuild_bar_grid(self) -> None:
        """C3.4: вертикальные риски тактов и подписи «Т.N»/«B.N» (вне paintEvent)."""
        if not self._sync_editing or not self._measure_starts:
            self._bar_lines = []
            self._bar_labels = []
            return
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0:
            self._bar_lines = []
            self._bar_labels = []
            return
        top = float(self._peak_strip_top)
        height = max(1.0, float(self._peak_strip_bottom - self._peak_strip_top))
        right_edge = self._inner_x + self._inner_w
        lines = []
        visible = []
        for i, start in enumerate(self._measure_starts):
            x = self._ratio_to_x(float(start) / float(tab_total))
            if x < self._inner_x - 0.5 or x > right_edge + 0.5:
                continue
            x = max(self._inner_x, min(right_edge, x))
            lines.append(QRectF(x, top, BAR_LINE_W, height))
            number = self._measure_numbers[i] if i < len(self._measure_numbers) else i + 1
            visible.append((x, int(number)))
        self._bar_lines = lines
        if not visible:
            self._bar_labels = []
            return
        tpl = tr(self._lang, "sync_bar_short")
        if not tpl or tpl == "sync_bar_short" or tpl.startswith("sync_bar_short"):
            tpl = "Т.{0}" if self._lang == "ru" else "B.{0}"
        try:
            min_gap = float(self._bar_fm.horizontalAdvance(tpl.format("888"))) + BAR_LABEL_GAP
        except Exception:
            min_gap = 34.0
        min_gap = max(24.0, min_gap)
        labels = []
        last_x = -1e9
        for x, number in visible:
            if x - last_x < min_gap:
                continue
            try:
                text = tpl.format(number)
            except Exception:
                text = str(number)
            labels.append((QRectF(x + 2.0, top + 1.0, min_gap, BAR_LABEL_H), text))
            last_x = x
        self._bar_labels = labels

    def _rebuild_overlay_rects(self) -> None:
        total = len(self._segments)
        body_h = self._body_bottom - self._body_top
        right_edge = self._inner_x + self._inner_w

        if total > 0 and self._loop_end is not None and self._loop_end > self._loop_start:
            lx0 = max(self._inner_x, self._ratio_to_x(self._loop_start / float(total)))
            lx1 = min(right_edge, self._ratio_to_x(min(total, self._loop_end) / float(total)))
            if lx1 - lx0 >= 2.0:
                self._loop_rect = QRectF(lx0, self._body_top, max(4.0, lx1 - lx0), body_h)
            else:
                self._loop_rect = None
        else:
            self._loop_rect = None

        if (
            total > 0
            and self._dragging
            and self._drag_anchor is not None
            and self._drag_current is not None
        ):
            a = min(self._drag_anchor, self._drag_current)
            b = max(self._drag_anchor, self._drag_current) + 1
            px0 = max(self._inner_x, self._ratio_to_x(a / float(total)))
            px1 = min(right_edge, self._ratio_to_x(min(total, b) / float(total)))
            if px1 - px0 >= 2.0:
                self._preview_rect = QRectF(px0, self._body_top, max(4.0, px1 - px0), body_h)
            else:
                self._preview_rect = None
        else:
            self._preview_rect = None

        if total > 0:
            px = self._ratio_to_x(min(total - 1, self._current_idx) / float(total))
            self._playhead_x = max(self._inner_x, min(right_edge, px))
        else:
            self._playhead_x = self._inner_x

    # --- Hit-test (чистые методы: используются мышью и тестами) ---

    def section_strip_rect(self) -> QRectF:
        return QRectF(self._strip_rect)

    def in_section_strip(self, pos) -> bool:
        if pos is None:
            return False
        x = float(pos.x())
        y = float(pos.y())
        if not (STRIP_TOP <= y <= self._strip_bottom):
            return False
        return self._inner_x <= x <= (self._inner_x + self._inner_w)

    def section_index_at(self, pos):
        """B5.3: индекс секции под точкой pos (только верхняя полоса), иначе None."""
        if not self._sections or not self.in_section_strip(pos):
            return None
        ratio = self._x_to_ratio(float(pos.x()))
        candidate = None
        for i, sec in enumerate(self._sections):
            if sec["start_ratio"] <= ratio:
                candidate = i
        if candidate is None:
            return None
        if ratio <= self._sections[candidate]["end_ratio"] + 1e-9:
            return candidate
        return None

    def body_index_at(self, pos) -> int:
        """Индекс сегмента под точкой pos в основном теле карты (как раньше)."""
        total = len(self._segments)
        if total <= 0:
            return 0
        ratio = self._x_to_ratio(float(pos.x()))
        ratio = max(0.0, min(0.9999, ratio))
        return int(ratio * total)

    def _section_tooltip(self, idx) -> str:
        if idx is None or not (0 <= idx < len(self._sections)):
            return ""
        sec = self._sections[idx]
        title = sec["title"]
        sm = sec.get("start_measure")
        em = sec.get("end_measure")
        if sm is None or em is None:
            return title
        if em < sm:
            em = sm
        bars_word = "bars" if self._lang == "en" else "такты"
        return f"{title} ({bars_word} {sm + 1}–{em + 1})"

    # --- События мыши: явный приоритет полосы секций над телом ---

    def mousePressEvent(self, event):
        if self._sync_editing:
            # C2: в режиме редактирования синхронизации клики обрабатывает overlay
            return
        if event.button() != Qt.LeftButton or not self._segments:
            return
        pos = event.position()

        if self.in_section_strip(pos):
            # Приоритет 1: клик по верхней полосе — только переход к секции.
            # Петля A-B и состояние перетаскивания не затрагиваются.
            idx = self.section_index_at(pos)
            if idx is not None:
                self.seekSection.emit(int(self._sections[idx]["seg_index"]))
            return

        # Приоритет 2: тело карты — переход + возможное выделение петли A-B перетаскиванием
        idx = self.body_index_at(pos)
        self.seekSegment.emit(idx)
        if not self._loop_dragging_enabled:
            # C2: в режиме синхронизации drag петли отключён — только переход
            return
        self._drag_anchor = idx
        self._drag_current = idx
        self._dragging = False
        self._rebuild_overlay_rects()
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.position()

        if self._loop_dragging_enabled and self._drag_anchor is not None:
            if event.buttons() & Qt.LeftButton:
                idx = self.body_index_at(pos)
                if idx != self._drag_current:
                    self._drag_current = idx
                    self._dragging = idx != self._drag_anchor
                    self._rebuild_overlay_rects()
                    self.update()
            return

        idx = self.section_index_at(pos) if self.in_section_strip(pos) else None
        if idx != self._hover_section:
            self._hover_section = idx
            self.setToolTip(self._section_tooltip(idx))
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self._drag_anchor is None:
            return

        anchor = self._drag_anchor
        current = self._drag_current if self._drag_current is not None else anchor
        was_dragging = self._dragging and current != anchor

        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False
        self._rebuild_overlay_rects()

        if was_dragging:
            a, b = (anchor, current) if anchor <= current else (current, anchor)
            self.loopRangeSelected.emit(int(a), int(b))
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rebuild_geometry()
        self._sync_overlay.setGeometry(self.rect())

    # --- Отрисовка: только чтение кэша (ни QPen/QBrush/QFont/QColor, ни QRectF) ---

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        h = float(self.height())

        # Тёплая карточка
        p.setPen(self._pen_card)
        p.setBrush(self._brush_card)
        p.drawRoundedRect(self._card_rect, 8, 8)

        # Верхняя полоса: цветные плашки секций (B5.3)
        if self._sec_rects:
            p.setFont(self._sec_font)
            for i, sec in enumerate(self._sections):
                if self._sec_rects[i].width() < 0.5:
                    continue  # C3.1: секция вне видимого окна зума
                pal = sec["palette"]
                if i == self._hover_section:
                    p.setPen(self._sec_borders_hover[pal])
                    p.setBrush(self._sec_fills_hover[pal])
                else:
                    p.setPen(self._sec_borders[pal])
                    p.setBrush(self._sec_fills[pal])
                p.drawRoundedRect(self._sec_rects[i], 3, 3)

                label = self._sec_labels[i]
                if label:
                    p.setPen(self._pen_sec_text)
                    p.drawText(self._sec_text_rects[i], self._sec_text_flags, label)

        if not self._segments:
            p.end()
            return

        # Петля A - B: изумрудная полупрозрачная зона в теле карты
        if self._loop_rect is not None:
            p.setPen(self._pen_loop)
            p.setBrush(self._brush_loop)
            p.drawRoundedRect(self._loop_rect, 4, 4)

        # Столбики плотности нот и тепловая карта ошибок
        p.setPen(Qt.NoPen)
        error_counts = self._error_counts
        for first_idx, span, rect in self._bars:
            errs = sum(error_counts.get(k, 0) for k in range(first_idx, first_idx + span))
            if errs > 0:
                p.setBrush(self._brush_err_hi if errs >= 2 else self._brush_err_mid)
            elif first_idx <= self._current_idx:
                p.setBrush(self._brush_done)
            else:
                p.setBrush(self._brush_future)
            p.drawRoundedRect(rect, 1.5, 1.5)

        # Превью выделяемой петли при перетаскивании
        if self._preview_rect is not None:
            p.setPen(self._pen_loop)
            p.setBrush(self._brush_loop_preview)
            p.drawRoundedRect(self._preview_rect, 4, 4)

        # C3.4: сетка тактов — полупрозрачные риски под пиками (только чтение кэша)
        if self._bar_lines:
            p.setPen(Qt.NoPen)
            p.setBrush(self._brush_bar_line)
            for rect in self._bar_lines:
                p.drawRect(rect)

        # C3.3/C3.4: читаемые дорожки пиков Tab/MP3 (база + яркие «шапки»)
        if (
            self._peak_rects_tab
            or self._peak_rects_mp3
            or self._peak_caps_tab
            or self._peak_caps_mp3
        ):
            p.setPen(Qt.NoPen)
            if self._peak_rects_tab:
                p.setBrush(self._brush_peak_tab)
                for rect in self._peak_rects_tab:
                    p.drawRect(rect)
            if self._peak_caps_tab:
                p.setBrush(self._brush_peak_tab_hi)
                for rect in self._peak_caps_tab:
                    p.drawRect(rect)
            if self._peak_rects_mp3:
                p.setBrush(self._brush_peak_mp3)
                for rect in self._peak_rects_mp3:
                    p.drawRect(rect)
            if self._peak_caps_mp3:
                p.setBrush(self._brush_peak_mp3_hi)
                for rect in self._peak_caps_mp3:
                    p.drawRect(rect)

        # C3.4: подписи тактов «Т.N»/«B.N» поверх пиков (шрифт/цвет из кэша)
        if self._bar_labels:
            p.setFont(self._bar_font)
            p.setPen(self._pen_bar_text)
            for rect, text in self._bar_labels:
                p.drawText(rect, self._bar_text_flags, text)

        # Вертикальный бегунок текущей позиции
        p.setPen(self._pen_playhead)
        p.drawLine(self._playhead_x, 2.0, self._playhead_x, h - 2.0)
        p.end()
