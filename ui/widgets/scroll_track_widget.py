from __future__ import annotations

import bisect
import math
from PySide6.QtCore import Qt, QPointF, QRect, QRectF, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QWidget

# C3.1: единая палитра струн с грифом (ui/widgets/fretboard_widget.py)
from ui.widgets.fretboard_widget import STRING_COLORS  # noqa: F401  (реэкспорт для тестов)

OPEN_NAMES = ["1 E", "2 B", "3 G", "4 D", "5 A", "6 E"]


def _contrast_text(color: QColor) -> QColor:
    """C3.1: контрастный текст на капсуле (светлая струна -> тёмный, тёмная -> #f5eee6)."""
    lum = 0.299 * color.red() + 0.587 * color.green() + 0.114 * color.blue()
    return QColor("#12100e") if lum >= 140.0 else QColor("#f5eee6")

_TECH_BADGE = {
    "bend": "B",
    "dead": "X",
    "slide": "S",
    "hammer": "H",
}


class ScrollTrackWidget(QWidget):
    """Оптимизированная 60 FPS дорожка + авто-масштаб + зона петли A–B."""

    seekBeat = Signal(float)
    noteClicked = Signal(float, int, int)
    noteContextMenuRequested = Signal(float, int, int, object)

    RULER_H = 32.0
    BASE_PX_PER_BEAT = 100.0
    PH_GLOW_HALF_W = 22.0
    # C3.1: ровно 3 такта на всю ширину дорожки (+33% к прежним 4 тактам)
    VISIBLE_BARS = 3.0
    # C3.1: компактные скруглённые капсулы нот
    CAPSULE_H = 30.0
    CAPSULE_R = 6.0
    CAPSULE_W_WIDE = 34.0
    CAPSULE_W_NARROW = 26.0
    # C3.2: локальный ореол активной ноты (полуширина в px, не на всю дорожку)
    STR_GLOW_HALF = 28.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumHeight(340)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

        self.zoom_factor = 1.0
        self.px_per_beat = self.BASE_PX_PER_BEAT
        self.beats_per_bar = 4.0
        self.bpm = 120
        self.tab_mode = True
        self.current_beat: float = 0.0

        # Авто-масштаб
        self._auto_zoom_enabled = True
        self._auto_zoom_seconds = 5.0
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(150)
        self._resize_timer.timeout.connect(self._recompute_auto_zoom)

        self._items: list = []
        self._item_offsets: list[float] = []
        self._hover_hit: tuple[float, int, int] | None = None
        self._selected_note: tuple[float, int, int] | None = None

        # Зона петли A–B
        self._loop_zone_active: bool = False
        self._loop_start_beat: float | None = None
        self._loop_end_beat: float | None = None

        self._font_ruler = QFont("Segoe UI", 10, QFont.Bold)
        self._font_string = QFont("Segoe UI", 11, QFont.Bold)
        self._font_tab = QFont("Consolas", 19, QFont.Bold)
        self._font_tech = QFont("Segoe UI", 8, QFont.Bold)

        self._qcolors = [QColor(c) for c in STRING_COLORS]
        # C3.2: цвет струны у хвоста только у активных нот; прошедшие — нейтральные,
        # у будущих нот хвоста нет вовсе (визуальная разгрузка).
        self._tail_active = [QColor(c.red(), c.green(), c.blue(), 150) for c in self._qcolors]
        self._tail_played = QColor("#241f1b")
        self._open_names = list(OPEN_NAMES)
        self._string_rows = 6

        # Тёплая тёмная база
        self._c_bg = QColor("#12100e")
        self._c_border = QColor("#241e1a")
        self._c_ruler = QColor("#1a1613")
        self._c_ruler_line = QColor("#2a231e")
        # Кэшированные градиенты ореола playhead (локальные координаты 0..44)
        self._ph_grad_act = QLinearGradient(0.0, 0.0, self.PH_GLOW_HALF_W * 2.0, 0.0)
        self._ph_grad_act.setColorAt(0.00, QColor(16, 185, 129, 0))
        self._ph_grad_act.setColorAt(0.30, QColor(16, 185, 129, 45))
        self._ph_grad_act.setColorAt(0.50, QColor(16, 185, 129, 51))
        self._ph_grad_act.setColorAt(0.70, QColor(16, 185, 129, 45))
        self._ph_grad_act.setColorAt(1.00, QColor(16, 185, 129, 0))
        self._ph_grad_idle = QLinearGradient(0.0, 0.0, self.PH_GLOW_HALF_W * 2.0, 0.0)
        self._ph_grad_idle.setColorAt(0.00, QColor(226, 180, 95, 0))
        self._ph_grad_idle.setColorAt(0.50, QColor(226, 180, 95, 18))
        self._ph_grad_idle.setColorAt(1.00, QColor(226, 180, 95, 0))
        self._c_bar_text = QColor("#d8cfc4")
        self._c_act_fill = QColor("#10b981")
        self._c_act_core = QColor("#34d399")
        self._c_act_text = QColor("#041f14")
        self._c_played_fill = QColor("#1c1815")
        self._c_played_border = QColor("#342c26")
        self._c_played_text = QColor("#7a6f65")
        self._c_fut_border = QColor("#12100e")
        self._c_fut_text = QColor("#0c0a08")

        self._c_hover_border = QColor("#f5eee6")
        self._c_sel_border = QColor("#fde047")
        self._c_tech_badge = QColor("#facc15")
        self._c_tech_text = QColor("#12100e")

        # Полупрозрачные подсветки
        self._c_bar_hl = QColor(16, 185, 129, 10)
        self._c_preview = QColor(226, 180, 95, 14)
        self._c_loop_fill = QColor(16, 185, 129, 26)
        self._c_loop_edge = QColor(16, 185, 129, 170)

        self._pen_bar = QPen(QColor("#4a3f37"), 1.6)
        self._pen_str_thin = QPen(QColor("#2f2722"), 1.2)
        self._pen_str_thick = QPen(QColor("#2f2722"), 2.0)
        self._pen_act_border = QPen(QColor("#f5eee6"), 2.0)
        self._pen_hover_border = QPen(self._c_hover_border, 2.0)
        self._pen_sel_border = QPen(self._c_sel_border, 3.0)

        # --- C3.1/C3.2: кэш капсул нот и подсветки активной струны (только чтение в paintEvent) ---
        self._pen_loop_edge = QPen(self._c_loop_edge, 1.5)
        self._brush_glow_act = QBrush(self._ph_grad_act)
        self._brush_glow_idle = QBrush(self._ph_grad_idle)

        # C3.2: будущие ноты — спокойные монохромные капсулы (цвет струны только у активных)
        self._cap_future_fill = QBrush(QColor("#1e1a17"))
        self._cap_future_pen = QPen(QColor("#362f29"), 1.0)
        self._cap_future_text = QColor("#d8d0c5")
        self._cap_played_fill: list[QColor] = []
        self._cap_active_fill: list[QColor] = []
        self._cap_active_pen: list[QPen] = []
        self._cap_active_text: list[QColor] = []
        self._str_hl_pen: list[QPen] = []
        self._str_glow_brush: list[QBrush] = []
        for c in self._qcolors:
            r, g, b = c.red(), c.green(), c.blue()
            # C3.2: прошедшие ноты — мягкое затухание цветом струны (alpha 40, без рамки)
            self._cap_played_fill.append(QColor(r, g, b, 40))
            self._cap_active_fill.append(QColor(r, g, b))
            self._cap_active_pen.append(QPen(c, 1.6))
            self._cap_active_text.append(_contrast_text(c))
            # Локальный горизонтальный ореол вокруг активной ноты (56×12 px, не во всю ширину)
            grad = QLinearGradient(0.0, 0.0, self.STR_GLOW_HALF * 2.0, 0.0)
            grad.setColorAt(0.0, QColor(r, g, b, 0))
            grad.setColorAt(0.5, QColor(r, g, b, 55))
            grad.setColorAt(1.0, QColor(r, g, b, 0))
            self._str_glow_brush.append(QBrush(grad))
            self._str_hl_pen.append(QPen(QColor(r, g, b, 150), 1.5))

        # Активные струны под курсором (обновляются в set_position/set_window)
        self._active_strings: tuple = ()
        self._prev_active_strings: tuple = ()
        self._max_item_dur: float = 0.0

    @property
    def playhead_x(self) -> float:
        w = max(560.0, float(self.width()))
        return min(360.0, max(220.0, w * 0.20))

    def _playhead_dirty_rect(self) -> QRect:
        """Dirty rect вокруг ореола: 44 px полосы + 3 px запаса с каждой стороны."""
        x = int(self.playhead_x - self.PH_GLOW_HALF_W) - 3
        return QRect(x, 0, int(self.PH_GLOW_HALF_W * 2.0) + 6, int(self.height()))

    def set_zoom(self, factor: float) -> None:
        self._auto_zoom_enabled = False
        self.zoom_factor = max(0.30, min(1.25, float(factor)))
        self.px_per_beat = self.BASE_PX_PER_BEAT * self.zoom_factor
        self.update()

    def set_auto_zoom_enabled(self, enabled: bool) -> None:
        self._auto_zoom_enabled = bool(enabled)
        if self._auto_zoom_enabled:
            self._recompute_auto_zoom()

    def _recompute_auto_zoom(self) -> None:
        if not self._auto_zoom_enabled:
            return
        # C3.1: ровно 3 такта на всю ширину дорожки (от x=56 до правого края)
        w = max(560.0, float(self.width()))
        bpb = max(1.0, float(self.beats_per_bar))
        px_needed = max(1.0, (w - 56.0)) / (self.VISIBLE_BARS * bpb)
        factor = px_needed / self.BASE_PX_PER_BEAT
        self.zoom_factor = max(0.30, min(1.25, float(factor)))
        self.px_per_beat = self.BASE_PX_PER_BEAT * self.zoom_factor
        self.update()

    def set_auto_zoom_seconds(self, seconds: float) -> None:
        self._auto_zoom_seconds = max(1.0, min(15.0, float(seconds)))
        if self._auto_zoom_enabled:
            self._recompute_auto_zoom()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._auto_zoom_enabled:
            self._resize_timer.start()

    def _string_y(self, idx: int) -> float:
        h = max(220.0, float(self.height()))
        top = self.RULER_H + 28.0
        bot = h - 28.0
        return top + idx * (bot - top) / max(1, self._string_rows - 1)

    def set_beats_per_bar(self, beats: float) -> None:
        self.beats_per_bar = max(1.0, float(beats or 4.0))
        if self._auto_zoom_enabled:
            self._recompute_auto_zoom()
        self.update()

    def set_string_labels(self, labels: list[str]) -> None:
        if 4 <= len(labels) <= 7:
            self._open_names = list(labels)
            self._string_rows = len(labels)
            self.update()

    def set_tab_mode(self, enabled: bool) -> None:
        self.tab_mode = bool(enabled)
        self.update()

    def set_window(self, items: list) -> None:
        self._items = list(items or [])
        self._item_offsets = [float(it[0]) for it in self._items]
        self._max_item_dur = max((float(it[2]) for it in self._items), default=0.0)
        self._prev_active_strings = ()
        self._active_strings = self._compute_active_strings(self.current_beat)
        self.repaint()

    def _compute_active_strings(self, beat: float) -> tuple:
        """C3.1: индексы струн (0-based), на которых под курсором звучит нота."""
        if not self._items:
            return ()
        lo = bisect.bisect_left(self._item_offsets, beat - self._max_item_dur - 1e-6)
        hi = bisect.bisect_right(self._item_offsets, beat)
        found: list[int] = []
        for i in range(lo, hi):
            item = self._items[i]
            offset, pos, dur = item[0], item[1], item[2]
            if not pos or not (offset <= beat < (offset + dur)):
                continue
            for st, _fr in pos:
                if 1 <= st <= self._string_rows and (st - 1) not in found:
                    found.append(st - 1)
        return tuple(sorted(found))

    def _active_string_dirty_rect(self) -> QRect:
        """C3.1: dirty rect по предыдущей и новой активной струне (±8 px ореола)."""
        rows = set(self._active_strings) | set(self._prev_active_strings)
        if not rows:
            return QRect()
        ys = [self._string_y(r) for r in rows]
        y0 = max(0, int(min(ys) - 8.0))
        y1 = int(max(ys) + 8.0)
        return QRect(0, y0, int(self.width()), max(1, y1 - y0))

    def _capsule_rect(self, x: float, y: float, fret: int) -> QRectF:
        """C3.1: геометрия капсулы ноты (общая для отрисовки и hit-test)."""
        is_drum_note = 27 <= fret <= 87
        bw = self.CAPSULE_W_WIDE if (fret >= 10 and not is_drum_note) else self.CAPSULE_W_NARROW
        return QRectF(x - bw * 0.5, y - self.CAPSULE_H * 0.5, bw, self.CAPSULE_H)

    def set_position(self, target_beat: float, bpm: int, snap: bool = False) -> None:
        prev_bpm = self.bpm
        prev_beat = self.current_beat
        self.bpm = max(15, int(bpm or 120))
        self.current_beat = float(target_beat)
        new_active = self._compute_active_strings(self.current_beat)
        if new_active != self._active_strings:
            self._prev_active_strings = self._active_strings
            self._active_strings = new_active
        if self.bpm != prev_bpm or abs(self.current_beat - prev_beat) > 1e-6:
            self.update()
        else:
            rect = self._playhead_dirty_rect()
            active_rect = self._active_string_dirty_rect()
            if not active_rect.isEmpty():
                rect = rect.united(active_rect)
            self.update(rect)

    def show_paused(self, bpm: int, beat: float) -> None:
        self.set_position(beat, bpm, snap=True)

    def stop(self) -> None:
        rect = self._playhead_dirty_rect()
        active_rect = self._active_string_dirty_rect()
        if not active_rect.isEmpty():
            rect = rect.united(active_rect)
        self.update(rect)

    def set_loop_zone(self, start_beat: float, end_beat: float, active: bool = True) -> None:
        """Зона петли A–B на дорожке. Вызывается из main_window."""
        s = float(start_beat) if active else 0.0
        e = float(end_beat) if active else 0.0
        changed = (
            self._loop_zone_active != bool(active)
            or abs((self._loop_start_beat or 0.0) - s) > 1e-6
            or abs((self._loop_end_beat or 0.0) - e) > 1e-6
        )
        self._loop_zone_active = bool(active)
        self._loop_start_beat = s if active else None
        self._loop_end_beat = e if active else None
        if changed:
            self.update()

    def set_selected_note(self, note: tuple[float, int, int] | None) -> None:
        self._selected_note = note
        self.update()

    def clear_selection(self) -> bool:
        if self._selected_note is None:
            return False
        self._selected_note = None
        self.update()
        return True

    def _hit_test(self, pos: QPointF) -> tuple[float, int, int] | None:
        if not self._items:
            return None
        w = float(self.width())
        ph_x = self.playhead_x
        elapsed = self.current_beat
        ppb = self.px_per_beat

        left_beat = elapsed - ((ph_x - 56.0) / ppb) - 16.0
        right_beat = elapsed + ((w - ph_x) / ppb) + 2.0
        i_start = max(0, bisect.bisect_left(self._item_offsets, left_beat) - 2)
        i_end = min(len(self._items), bisect.bisect_right(self._item_offsets, right_beat) + 1)

        for i in range(i_end - 1, i_start - 1, -1):
            item = self._items[i]
            offset, pos_list = item[0], item[1]
            if not pos_list:
                continue
            x = ph_x + (offset - elapsed) * ppb
            if not (-60.0 <= x <= w + 60.0):
                continue
            for st, fr in pos_list:
                if not (1 <= st <= self._string_rows):
                    continue
                y = self._string_y(st - 1)
                rect = self._capsule_rect(x, y, int(fr))
                if rect.contains(pos):
                    return (float(offset), int(st), int(fr))
        return None

    def mouseMoveEvent(self, event) -> None:
        hit = self._hit_test(event.position())
        if hit != self._hover_hit:
            self._hover_hit = hit
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_hit is not None:
            self._hover_hit = None
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:
        hit = self._hit_test(event.position())

        if event.button() == Qt.RightButton:
            if hit is not None:
                self._selected_note = hit
                self.update()
                beat, st, fr = hit
                self.noteContextMenuRequested.emit(beat, st, fr, event.globalPosition().toPoint())
            return

        if event.button() != Qt.LeftButton:
            return

        if hit is not None:
            self._selected_note = hit
            beat, st, fr = hit
            self.noteClicked.emit(beat, st, fr)
            self.seekBeat.emit(max(0.0, beat))
            self.update()
            return

        self._selected_note = None
        ex = float(event.position().x())
        clicked_beat = self.current_beat + (ex - self.playhead_x) / self.px_per_beat
        self.seekBeat.emit(max(0.0, clicked_beat))
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())
        ph_x = self.playhead_x
        elapsed = self.current_beat
        ppb = self.px_per_beat
        rh = self.RULER_H

        p.fillRect(self.rect(), self._c_bg)
        p.setPen(self._c_border)
        p.drawRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0))

        p.fillRect(QRectF(1.0, 1.0, w - 2.0, rh), self._c_ruler)
        p.setPen(self._c_ruler_line)
        p.drawLine(QPointF(1.0, rh), QPointF(w - 1.0, rh))

        # --- Зона петли A–B (полупрозрачная изумрудная полоса) ---
        if (
            self._loop_zone_active
            and self._loop_start_beat is not None
            and self._loop_end_beat is not None
        ):
            s_beat = self._loop_start_beat
            e_beat = self._loop_end_beat
            if e_beat > s_beat:
                lx0 = ph_x + (s_beat - elapsed) * ppb
                lx1 = ph_x + (e_beat - elapsed) * ppb
                x0l = max(54.0, lx0)
                x1l = min(w - 2.0, lx1)
                if x1l > x0l:
                    p.fillRect(QRectF(x0l, rh + 1.0, x1l - x0l, h - rh - 2.0), self._c_loop_fill)
                p.setPen(self._pen_loop_edge)
                if 54.0 <= lx0 <= w - 2.0:
                    p.drawLine(QPointF(lx0, rh + 1.0), QPointF(lx0, h - 2.0))
                if 54.0 <= lx1 <= w - 2.0:
                    p.drawLine(QPointF(lx1, rh + 1.0), QPointF(lx1, h - 2.0))

        # --- Подсветка текущего такта ---
        bar_len = self.beats_per_bar
        cur_bar_start = math.floor(elapsed / bar_len) * bar_len
        cur_bar_end = cur_bar_start + bar_len
        bx_cs = ph_x + (cur_bar_start - elapsed) * ppb
        bx_ce = ph_x + (cur_bar_end - elapsed) * ppb
        x0 = max(54.0, bx_cs)
        x1 = min(w - 2.0, bx_ce)
        if x1 > x0:
            p.fillRect(QRectF(x0, rh + 1.0, x1 - x0, h - rh - 2.0), self._c_bar_hl)

        # --- Зона предпросмотра (2 секунды впереди) ---
        if self.bpm > 0:
            preview_px = (self.bpm / 60.0) * 2.0 * ppb
            px0 = ph_x + 2.0
            px1 = min(w - 2.0, ph_x + preview_px)
            if px1 > px0:
                p.fillRect(QRectF(px0, rh + 1.0, px1 - px0, h - rh - 2.0), self._c_preview)

        left_beat = elapsed - ((ph_x - 56.0) / ppb) - 16.0
        right_beat = elapsed + ((w - ph_x) / ppb) + 2.0
        i_start = max(0, bisect.bisect_left(self._item_offsets, left_beat) - 2)
        i_end = min(len(self._items), bisect.bisect_right(self._item_offsets, right_beat) + 1)
        visible_items = self._items[i_start:i_end]

        any_active = any(item[0] <= elapsed < (item[0] + item[2]) and item[1] for item in visible_items)
        glow_brush = self._brush_glow_act if any_active else self._brush_glow_idle
        p.save()
        p.translate(ph_x - self.PH_GLOW_HALF_W, 0.0)
        p.fillRect(
            QRectF(0.0, rh + 1.0, self.PH_GLOW_HALF_W * 2.0, h - rh - 3.0),
            glow_brush,
        )
        p.restore()

        end_b = elapsed + (w - ph_x) / ppb + bar_len
        first_bar = int(math.floor(max(0.0, left_beat) / bar_len))
        b0 = first_bar * bar_len

        p.setFont(self._font_ruler)
        bar_idx = first_bar
        beat = b0
        while beat <= end_b:
            bx = ph_x + (beat - elapsed) * ppb
            if bx >= 54.0:
                p.setPen(self._pen_bar)
                p.drawLine(QPointF(bx, rh), QPointF(bx, h - 2.0))
                p.setPen(self._c_bar_text)
                p.drawText(
                    QRectF(bx + 8.0, 2.0, 86.0, rh - 2.0),
                    Qt.AlignVCenter | Qt.AlignLeft,
                    f"Такт {bar_idx + 1}",
                )
            for step in range(1, int(round(bar_len))):
                sx = bx + step * ppb
                if 54.0 <= sx <= w - 4.0:
                    p.setPen(self._c_border)
                    p.drawLine(QPointF(sx, rh + 1.0), QPointF(sx, h - 2.0))
            beat += bar_len
            bar_idx += 1

        string_ys = [self._string_y(i) for i in range(self._string_rows)]
        p.setFont(self._font_string)
        for i in range(self._string_rows):
            y = string_ys[i]
            p.setPen(self._pen_str_thin if i < 3 else self._pen_str_thick)
            p.drawLine(QPointF(54.0, y), QPointF(w - 2.0, y))
            p.setPen(self._qcolors[i % len(self._qcolors)])
            p.drawText(QRectF(8.0, y - 12.0, 42.0, 24.0), Qt.AlignVCenter | Qt.AlignLeft, self._open_names[i])

        # --- C3.1/C3.2: деликатная подсветка активной струны (линия 1.5 px, без «шпал») ---
        if self._active_strings:
            for r in self._active_strings:
                if not (0 <= r < self._string_rows):
                    continue
                y = string_ys[r]
                ci = r % len(self._qcolors)
                p.setPen(self._str_hl_pen[ci])
                p.drawLine(QPointF(54.0, y), QPointF(w - 2.0, y))

        p.setFont(self._font_tab)
        for item in visible_items:
            offset, pos, dur = item[0], item[1], item[2]
            tech_map = item[3] if len(item) > 3 and isinstance(item[3], dict) else {}
            if not pos:
                continue
            x = ph_x + (offset - elapsed) * ppb
            tail_end = x + max(0.0, dur * ppb - 10.0)
            active = offset <= elapsed < (offset + dur)
            played = x < ph_x - 12.0

            # C3.2: хвост рисуется только у активных (цвет струны) и прошедших (нейтральный);
            # у будущих нот хвоста нет — только спокойная капсула.
            if (active or played) and tail_end > max(54.0, x + 8.0) and x <= w + 28.0:
                x0t = max(54.0, x)
                x1t = min(w - 2.0, tail_end)
                if x1t > x0t:
                    for st, _fr in pos:
                        if 1 <= st <= self._string_rows:
                            y = string_ys[st - 1]
                            t_col = (
                                self._tail_active[(st - 1) % len(self._qcolors)]
                                if active
                                else self._tail_played
                            )
                            p.fillRect(QRectF(x0t, y - 4.0, x1t - x0t, 8.0), t_col)

            if not (50.0 <= x <= w + 28.0):
                continue

            for st, fr in pos:
                if not (1 <= st <= self._string_rows):
                    continue
                y = string_ys[st - 1]
                ci = (st - 1) % len(self._qcolors)
                rect = self._capsule_rect(x, y, int(fr))
                if active:
                    # C3.2: мягкий локальный ореол из кэша (56×12 px) вместо внешней рамки
                    p.save()
                    p.translate(x - self.STR_GLOW_HALF, y - 6.0)
                    p.fillRect(QRectF(0.0, 0.0, self.STR_GLOW_HALF * 2.0, 12.0), self._str_glow_brush[ci])
                    p.restore()
                    p.setBrush(self._cap_active_fill[ci])
                    p.setPen(self._cap_active_pen[ci])
                    p.drawRoundedRect(rect, self.CAPSULE_R, self.CAPSULE_R)
                    p.setPen(self._cap_active_text[ci])
                elif played:
                    p.setBrush(self._cap_played_fill[ci])
                    p.setPen(Qt.NoPen)
                    p.drawRoundedRect(rect, self.CAPSULE_R, self.CAPSULE_R)
                    p.setPen(self._c_played_text)
                else:
                    # C3.2: спокойная монохромная капсула (цвет струны — только у активных/прошедших)
                    p.setBrush(self._cap_future_fill)
                    p.setPen(self._cap_future_pen)
                    p.drawRoundedRect(rect, self.CAPSULE_R, self.CAPSULE_R)
                    p.setPen(self._cap_future_text)
                if 27 <= fr <= 87:
                    p.drawText(rect, Qt.AlignCenter, "×" if fr >= 42 else "●")
                else:
                    p.drawText(rect, Qt.AlignCenter, str(fr))

                if self._selected_note == (float(offset), st, fr):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(self._pen_sel_border)
                    p.drawRoundedRect(rect.adjusted(-2.5, -2.5, 2.5, 2.5), self.CAPSULE_R + 2.0, self.CAPSULE_R + 2.0)

                if self._hover_hit == (float(offset), st, fr):
                    p.setBrush(Qt.NoBrush)
                    p.setPen(self._pen_hover_border)
                    p.drawRoundedRect(rect.adjusted(-1.0, -1.0, 1.0, 1.0), self.CAPSULE_R + 1.0, self.CAPSULE_R + 1.0)

                tech_key = tech_map.get(f"{st}:{fr}", "")
                badge_txt = _TECH_BADGE.get(tech_key, "")
                if badge_txt:
                    badge_rect = QRectF(rect.right() - 12.0, rect.top() - 10.0, 14.0, 14.0)
                    p.fillRect(badge_rect, self._c_tech_badge)
                    p.setFont(self._font_tech)
                    p.setPen(self._c_tech_text)
                    p.drawText(badge_rect, Qt.AlignCenter, badge_txt)
                    p.setFont(self._font_tab)

        p.fillRect(
            QRectF(ph_x - 1.5, 1.0, 3.0, h - 2.0),
            self._c_act_fill if any_active else self._qcolors[0],
        )
        if any_active:
            p.fillRect(QRectF(ph_x - 0.5, 1.0, 1.0, h - 2.0), self._c_act_core)
        p.end()