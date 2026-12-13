from __future__ import annotations

import bisect
import math
from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

STRING_COLORS = ["#38bdf8", "#34d399", "#a78bfa", "#f472b6", "#fbbf24", "#fb7185"]
OPEN_NAMES = ["1 E", "2 B", "3 G", "4 D", "5 A", "6 E"]


class ScrollTrackWidget(QWidget):
    """Оптимизированная 60 FPS дорожка: минимум аллокаций в paintEvent и плавное отсечение краёв."""

    seekBeat = Signal(float)

    RULER_H = 32.0
    BASE_PX_PER_BEAT = 115.0

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumHeight(340)
        self.setCursor(Qt.PointingHandCursor)

        self.zoom_factor = 1.0
        self.px_per_beat = self.BASE_PX_PER_BEAT
        self.beats_per_bar = 4.0
        self.bpm = 120
        self.tab_mode = True
        self.current_beat: float = 0.0

        self._items: list = []
        self._item_offsets: list[float] = []

        self._font_ruler = QFont("Segoe UI", 10, QFont.Bold)
        self._font_string = QFont("Segoe UI", 11, QFont.Bold)
        self._font_tab = QFont("Consolas", 19, QFont.Bold)

        self._qcolors = [QColor(c) for c in STRING_COLORS]
        self._tail_future = [QColor(c.red(), c.green(), c.blue(), 65) for c in self._qcolors]
        self._tail_active = [QColor(c.red(), c.green(), c.blue(), 190) for c in self._qcolors]
        self._tail_played = QColor("#182234")

        self._c_bg = QColor("#0a0f1c")
        self._c_border = QColor("#1e293b")
        self._c_ruler = QColor("#111827")
        self._c_ruler_line = QColor("#1f2937")
        self._c_ph_glow_act = QColor(16, 185, 129, 34)
        self._c_ph_glow_idle = QColor(56, 189, 248, 14)
        self._c_bar_text = QColor("#cbd5e1")
        self._c_act_fill = QColor("#10b981")
        self._c_act_text = QColor("#041f14")
        self._c_played_fill = QColor("#131b2b")
        self._c_played_border = QColor("#2c3a4f")
        self._c_played_text = QColor("#64748b")
        self._c_fut_border = QColor("#090d16")
        self._c_fut_text = QColor("#060911")

        self._pen_bar = QPen(QColor("#475569"), 1.6)
        self._pen_str_thin = QPen(QColor("#243042"), 1.2)
        self._pen_str_thick = QPen(QColor("#243042"), 2.0)
        self._pen_act_border = QPen(QColor("#ffffff"), 2.0)

    @property
    def playhead_x(self) -> float:
        w = max(560.0, float(self.width()))
        return min(460.0, max(320.0, w * 0.28))

    def set_zoom(self, factor: float) -> None:
        self.zoom_factor = max(0.45, min(1.25, float(factor)))
        self.px_per_beat = self.BASE_PX_PER_BEAT * self.zoom_factor
        self.update()

    def _string_y(self, idx: int) -> float:
        h = max(220.0, float(self.height()))
        top = self.RULER_H + 28.0
        bot = h - 28.0
        return top + idx * (bot - top) / 5.0

    def set_beats_per_bar(self, beats: float) -> None:
        self.beats_per_bar = max(1.0, float(beats or 4.0))
        self.update()

    def set_tab_mode(self, enabled: bool) -> None:
        self.tab_mode = bool(enabled)
        self.update()

    def set_window(self, items: list) -> None:
        self._items = list(items or [])
        self._item_offsets = [float(it[0]) for it in self._items]
        self.repaint()

    def set_position(self, target_beat: float, bpm: int, snap: bool = False) -> None:
        self.bpm = max(15, int(bpm or 120))
        self.current_beat = float(target_beat)
        self.update()

    def show_paused(self, bpm: int, beat: float) -> None:
        self.set_position(beat, bpm, snap=True)

    def stop(self) -> None:
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        ex = float(event.position().x())
        clicked_beat = self.current_beat + (ex - self.playhead_x) / self.px_per_beat
        self.seekBeat.emit(max(0.0, clicked_beat))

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

        left_beat = elapsed - ((ph_x - 56.0) / ppb) - 16.0
        right_beat = elapsed + ((w - ph_x) / ppb) + 2.0
        i_start = max(0, bisect.bisect_left(self._item_offsets, left_beat) - 2)
        i_end = min(len(self._items), bisect.bisect_right(self._item_offsets, right_beat) + 1)
        visible_items = self._items[i_start:i_end]

        any_active = any(item[0] <= elapsed < (item[0] + item[2]) and item[1] for item in visible_items)
        p.fillRect(
            QRectF(ph_x - 22.0, rh + 1.0, 44.0, h - rh - 2.0),
            self._c_ph_glow_act if any_active else self._c_ph_glow_idle,
        )

        bar_len = self.beats_per_bar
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
                p.drawText(QRectF(bx + 8.0, 2.0, 86.0, rh - 2.0), Qt.AlignVCenter | Qt.AlignLeft, f"Такт {bar_idx + 1}")
            for step in range(1, int(round(bar_len))):
                sx = bx + step * ppb
                if 54.0 <= sx <= w - 4.0:
                    p.setPen(self._c_border)
                    p.drawLine(QPointF(sx, rh + 1.0), QPointF(sx, h - 2.0))
            beat += bar_len
            bar_idx += 1

        string_ys = [self._string_y(i) for i in range(6)]
        p.setFont(self._font_string)
        for i in range(6):
            y = string_ys[i]
            p.setPen(self._pen_str_thin if i < 3 else self._pen_str_thick)
            p.drawLine(QPointF(54.0, y), QPointF(w - 2.0, y))
            p.setPen(self._qcolors[i])
            p.drawText(QRectF(8.0, y - 12.0, 42.0, 24.0), Qt.AlignVCenter | Qt.AlignLeft, OPEN_NAMES[i])

        p.setFont(self._font_tab)
        for item in visible_items:
            offset, pos, dur = item[0], item[1], item[2]
            if not pos:
                continue
            x = ph_x + (offset - elapsed) * ppb
            tail_end = x + max(0.0, dur * ppb - 10.0)
            active = offset <= elapsed < (offset + dur)
            played = x < ph_x - 12.0

            if tail_end > max(54.0, x + 8.0) and x <= w + 28.0:
                x0 = max(54.0, x)
                x1 = min(w - 2.0, tail_end)
                if x1 > x0:
                    for st, _fr in pos:
                        if 1 <= st <= 6:
                            y = string_ys[st - 1]
                            t_col = self._tail_active[st - 1] if active else (self._tail_played if played else self._tail_future[st - 1])
                            p.fillRect(QRectF(x0, y - 4.0, x1 - x0, 8.0), t_col)

            if not (50.0 <= x <= w + 28.0):
                continue

            for st, fr in pos:
                if not (1 <= st <= 6):
                    continue
                y = string_ys[st - 1]
                bw = 38.0 if fr >= 10 else 31.0
                rect = QRectF(x - bw * 0.5, y - 19.0, bw, 38.0)
                if active:
                    p.fillRect(rect, self._c_act_fill)
                    p.setPen(self._pen_act_border)
                    p.drawRect(rect)
                    p.setPen(self._c_act_text)
                elif played:
                    p.fillRect(rect, self._c_played_fill)
                    p.setPen(self._c_played_border)
                    p.drawRect(rect)
                    p.setPen(self._c_played_text)
                else:
                    p.fillRect(rect, self._qcolors[st - 1])
                    p.setPen(self._c_fut_border)
                    p.drawRect(rect)
                    p.setPen(self._c_fut_text)
                p.drawText(rect, Qt.AlignCenter, str(fr))

        p.fillRect(QRectF(ph_x - 1.5, 1.0, 3.0, h - 2.0), self._c_act_fill if any_active else self._qcolors[0])
        p.end()