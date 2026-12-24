from PySide6.QtCore import Qt, QPointF, QRectF, Signal
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtWidgets import QWidget


class MinimapWidget(QWidget):
    """Сквозная карта всей композиции с тепловой подсветкой ошибок и выделением петли A-B."""

    seekSegment = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(34)
        self.setCursor(Qt.PointingHandCursor)

        self._segments = []
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts = {}

    def set_song_data(self, segments):
        self._segments = list(segments or [])
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts.clear()
        self.update()

    def set_state(self, current_idx, loop_start=0, loop_end=None):
        self._current_idx = max(0, int(current_idx))
        self._loop_start = max(0, int(loop_start))
        self._loop_end = loop_end
        self.update()

    def mark_error(self, seg_idx):
        self._error_counts[seg_idx] = self._error_counts.get(seg_idx, 0) + 1
        self.update()

    def clear_errors(self):
        self._error_counts.clear()
        self.update()

    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton or not self._segments:
            return
        w = max(1.0, float(self.width()) - 12.0)
        ratio = max(0.0, min(0.9999, (float(event.position().x()) - 6.0) / w))
        idx = int(ratio * len(self._segments))
        self.seekSegment.emit(idx)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        w = float(self.width())
        h = float(self.height())

        # Тёплая карточка
        p.setPen(QPen(QColor("#241e1a"), 1.0))
        p.setBrush(QColor("#151210"))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8, 8)

        total = len(self._segments)
        if total == 0:
            p.end()
            return

        inner_x = 6.0
        inner_w = max(10.0, w - 12.0)

        # Петля A - B: изумрудная полупрозрачная зона
        if self._loop_end is not None and self._loop_end > self._loop_start:
            lx0 = inner_x + (self._loop_start / float(total)) * inner_w
            lx1 = inner_x + (min(total, self._loop_end) / float(total)) * inner_w
            p.setPen(QPen(QColor("#10b981"), 1.0))
            p.setBrush(QColor(16, 185, 129, 36))
            p.drawRoundedRect(QRectF(lx0, 3.0, max(4.0, lx1 - lx0), h - 6.0), 4, 4)

        # Столбики плотности нот и тепловая карта ошибок
        step = max(1, total // int(max(40, inner_w // 3)))
        for i in range(0, total, step):
            chunk = self._segments[i : i + step]
            notes_cnt = sum(len(s.get("pos") or []) for s in chunk)
            if notes_cnt == 0:
                continue

            errs = sum(self._error_counts.get(k, 0) for k in range(i, min(total, i + step)))
            bx = inner_x + (i / float(total)) * inner_w
            bw = max(2.0, (step / float(total)) * inner_w - 0.6)
            bh = min(h - 10.0, 5.0 + (notes_cnt / float(step)) * 4.5)
            by = (h - bh) * 0.5

            if errs > 0:
                col = QColor("#ef4444" if errs >= 2 else "#f59e0b")
            elif i <= self._current_idx:
                col = QColor("#3b9b7e")
            else:
                col = QColor("#3b312b")

            p.setPen(Qt.NoPen)
            p.setBrush(col)
            p.drawRoundedRect(QRectF(bx, by, bw, bh), 1.5, 1.5)

        # Вертикальный бегунок текущей позиции
        cx = inner_x + (min(total - 1, self._current_idx) / float(total)) * inner_w
        p.setPen(QPen(QColor("#10b981"), 2.2))
        p.drawLine(QPointF(cx, 2.0), QPointF(cx, h - 2.0))
        p.end()