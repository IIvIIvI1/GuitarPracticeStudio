from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.widgets.sync_points_overlay import SyncPointsOverlay

# --- Геометрия (B5.3): сверху полоса секций, ниже — тело карты с петлёй A-B ---
CARD_PAD = 6.0
STRIP_TOP = 3.0
STRIP_BOTTOM = 17.0
BODY_TOP = 19.0
MIN_LABEL_W = 24.0
WIDGET_HEIGHT = 48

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

        # C2: редактор опорных точек синхронизации поверх карты (скрыт по умолчанию)
        self._sync_editing = False
        self._loop_dragging_enabled = True
        self._sync_overlay = SyncPointsOverlay(self)
        self._sync_overlay.setGeometry(self.rect())
        self._sync_overlay.setVisible(False)
        self._sync_overlay.sync_map_changed.connect(self._on_sync_map_changed)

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
        self._brush_done = QBrush(QColor("#3b9b7e"))
        self._brush_future = QBrush(QColor("#3b312b"))

        self._pen_playhead = QPen(QColor("#10b981"), 2.2)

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
        """B5.4: язык подсказки секции («такты 17–24» / «bars 17–24»)."""
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.setToolTip(self._section_tooltip(self._hover_section))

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
        if enabled:
            self._sync_overlay.raise_()
            self._drag_anchor = None
            self._drag_current = None
            self._dragging = False
            self._rebuild_overlay_rects()
        self.update()

    def set_sync_map(self, sync_map) -> None:
        """Передаёт карту опорных точек в overlay (без эмита sync_map_changed)."""
        self._sync_overlay.set_sync_map(sync_map)
        self.update()

    def set_durations(self, tab_samples: int, mp3_samples: int) -> None:
        """Длительности в сэмплах: табулатура и декодированный MP3."""
        self._sync_overlay.set_song_duration(tab_samples, mp3_samples)

    def _on_sync_map_changed(self, sync_map) -> None:
        try:
            self.sync_map_changed.emit(sync_map)
        except Exception:
            pass
        self.update()

    # --- Геометрия (пересчитывается только при resize/смене данных/состояния) ---

    def _rebuild_geometry(self) -> None:
        w = float(self.width())
        h = float(self.height())
        self._inner_x = CARD_PAD
        self._inner_w = max(10.0, w - 2.0 * CARD_PAD)
        self._body_top = BODY_TOP
        self._body_bottom = max(BODY_TOP + 6.0, h - CARD_PAD)

        self._card_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        self._strip_rect = QRectF(self._inner_x, STRIP_TOP, self._inner_w, STRIP_BOTTOM - STRIP_TOP)

        # Плашки секций + кэш обрезанных подписей
        sec_rects = []
        sec_text_rects = []
        sec_labels = []
        strip_h = STRIP_BOTTOM - STRIP_TOP
        for sec in self._sections:
            x0 = self._inner_x + sec["start_ratio"] * self._inner_w
            x1 = self._inner_x + sec["end_ratio"] * self._inner_w
            rect = QRectF(x0, STRIP_TOP, max(2.0, min(self._inner_w, x1 - x0 - 1.0)), strip_h)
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
                bx = self._inner_x + (i / float(total)) * self._inner_w
                bw = max(2.0, (step / float(total)) * self._inner_w - 0.6)
                bh = min(body_h - 6.0, 5.0 + (notes_cnt / float(step)) * 4.5)
                bh = max(2.0, bh)
                by = self._body_top + (body_h - bh) * 0.5
                bars.append((i, step, QRectF(bx, by, bw, bh)))
        self._bars = bars

        self._rebuild_overlay_rects()

    def _rebuild_overlay_rects(self) -> None:
        total = len(self._segments)
        body_h = self._body_bottom - self._body_top

        if total > 0 and self._loop_end is not None and self._loop_end > self._loop_start:
            lx0 = self._inner_x + (self._loop_start / float(total)) * self._inner_w
            lx1 = self._inner_x + (min(total, self._loop_end) / float(total)) * self._inner_w
            self._loop_rect = QRectF(lx0, self._body_top, max(4.0, lx1 - lx0), body_h)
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
            px0 = self._inner_x + (a / float(total)) * self._inner_w
            px1 = self._inner_x + (min(total, b) / float(total)) * self._inner_w
            self._preview_rect = QRectF(px0, self._body_top, max(4.0, px1 - px0), body_h)
        else:
            self._preview_rect = None

        if total > 0:
            self._playhead_x = self._inner_x + (min(total - 1, self._current_idx) / float(total)) * self._inner_w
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
        if not (STRIP_TOP <= y <= STRIP_BOTTOM):
            return False
        return self._inner_x <= x <= (self._inner_x + self._inner_w)

    def section_index_at(self, pos):
        """B5.3: индекс секции под точкой pos (только верхняя полоса), иначе None."""
        if not self._sections or not self.in_section_strip(pos):
            return None
        ratio = (float(pos.x()) - self._inner_x) / max(1e-6, self._inner_w)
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
        ratio = (float(pos.x()) - self._inner_x) / max(1.0, self._inner_w)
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

        # Вертикальный бегунок текущей позиции
        p.setPen(self._pen_playhead)
        p.drawLine(self._playhead_x, 2.0, self._playhead_x, h - 2.0)
        p.end()
