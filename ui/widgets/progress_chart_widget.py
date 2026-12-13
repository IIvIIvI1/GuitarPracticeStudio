from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import QPainter, QColor, QPen, QFont, QPainterPath
from PySide6.QtWidgets import QWidget

class ProgressChartWidget(QWidget):
    """Векторный график прогресса: рост скорости BPM (голубая линия) и точности % (зелёная линия)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(86)
        self._records = []

    def set_records(self, records):
        self._records = list(records or [])[-16:]
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())

        p.setPen(QPen(QColor("#1e293b"), 1.0))
        p.setBrush(QColor("#0f172a"))
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 8, 8)

        if len(self._records) < 2:
            p.setFont(QFont("Segoe UI", 9))
            p.setPen(QColor("#64748b"))
            p.drawText(
                self.rect(), Qt.AlignCenter,
                "Сыграйте 2+ сессии с включённым микрофоном, чтобы увидеть график роста BPM и точности"
            )
            return

        pad_l, pad_r, pad_t, pad_b = 36.0, 16.0, 18.0, 18.0
        gw = max(20.0, w - pad_l - pad_r)
        gh = max(16.0, h - pad_t - pad_b)

        bpms = [r.get("bpm", 100) for r in self._records]
        accs = [r.get("accuracy", 0) for r in self._records]
        min_b, max_b = min(bpms) - 5, max(bpms) + 5
        span_b = max(10.0, float(max_b - min_b))

        # Горизонтальные линии сетки
        p.setPen(QPen(QColor("#1e293b"), 1.0))
        p.drawLine(QPointF(pad_l, pad_t), QPointF(w - pad_r, pad_t))
        p.drawLine(QPointF(pad_l, pad_t + gh * 0.5), QPointF(w - pad_r, pad_t + gh * 0.5))
        p.drawLine(QPointF(pad_l, h - pad_b), QPointF(w - pad_r, h - pad_b))

        n = len(self._records)
        pts_bpm = []
        pts_acc = []
        for i, rec in enumerate(self._records):
            x = pad_l + (i / float(max(1, n - 1))) * gw
            yb = pad_t + gh * (1.0 - (rec.get("bpm", 100) - min_b) / span_b)
            ya = pad_t + gh * (1.0 - max(0, min(100, rec.get("accuracy", 0))) / 100.0)
            pts_bpm.append(QPointF(x, yb))
            pts_acc.append(QPointF(x, ya))

        # Линия точности % (зелёная)
        path_a = QPainterPath(pts_acc[0])
        for pt in pts_acc[1:]:
            path_a.lineTo(pt)
        p.setPen(QPen(QColor("#10b981"), 1.8))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path_a)

        # Линия BPM (голубая)
        path_b = QPainterPath(pts_bpm[0])
        for pt in pts_bpm[1:]:
            path_b.lineTo(pt)
        p.setPen(QPen(QColor("#38bdf8"), 2.2))
        p.drawPath(path_b)

        for pt in pts_bpm:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#38bdf8"))
            p.drawEllipse(pt, 3.2, 3.2)

        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        p.setPen(QColor("#38bdf8"))
        p.drawText(QRectF(8, 2, 160, 14), Qt.AlignLeft, f"● BPM ({bpms[-1]})")
        p.setPen(QColor("#10b981"))
        p.drawText(QRectF(95, 2, 160, 14), Qt.AlignLeft, f"● Точность ({accs[-1]}%)")
