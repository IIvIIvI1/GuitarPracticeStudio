import time
from PySide6.QtCore import Qt, QTimer, QPointF, QRectF, Signal
from PySide6.QtGui import (
    QPainter, QColor, QPen, QBrush, QLinearGradient,
    QRadialGradient, QPolygonF, QFont
)
from PySide6.QtWidgets import QWidget

STRING_COLORS = [
    "#38bdf8",  # 1-я (E) — небесно-голубой
    "#34d399",  # 2-я (B) — мягкий изумруд
    "#a78bfa",  # 3-я (G) — лавандовый
    "#f472b6",  # 4-я (D) — кораллово-розовый
    "#fbbf24",  # 5-я (A) — тёплый янтарь
    "#fb7185",  # 6-я (E) — мягкий рубин
]

NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
STD_OPEN_MIDI = {1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40}
OPEN_LABELS = ["1 E", "2 B", "3 G", "4 D", "5 A", "6 E"]
LABEL_FRETS = (3, 5, 7, 9, 12, 15, 17, 19, 21, 24)


class FretboardWidget(QWidget):
    """Векторный гитарный гриф с аппаратным сглаживанием, градиентами и 60 FPS анимацией."""

    noteClicked = Signal(int, int)

    STRINGS = 6
    VISIBLE_FRETS = 15
    RADIUS = 11.5

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(130)
        self.setCursor(Qt.PointingHandCursor)

        self.top_pad = 26.0
        self.bot_pad = 16.0
        self.left_pad = 48.0

        self.start_fret = 0.0
        self.view_pos = 0.0
        self.marker_scale = 1.0

        self._cur_pts = []
        self._cur_pts = []
        self._prev_pts = []
        self._scale_box = []
        self._prev_pts = []
        self._cur_tech = {}
        self._chord_name = ""
        self._next_chord = ""
        self._flash_pt = None
        self._flash_until = 0.0

        self._anim_from_view = 0.0
        self._anim_to_view = 0.0
        self._anim_from_scale = 1.0
        self._anim_to_scale = 1.0
        self._anim_t0 = 0.0
        self._anim_dur = 0.18

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._on_anim_tick)

    def reset_view(self):
        self._cur_pts = []
        self._prev_pts = []
        self._scale_box = []
        self.start_fret = 0.0
        self.view_pos = 0.0
        self._chord_name = ""
        self._next_chord = ""
        self._cur_tech = {}
        self.update()

    def set_scale_overlay(self, box_points):
        """Устанавливает фоновый блок гаммы/пентатоники: список (струна, лад, is_root)."""
        self._scale_box = list(box_points or [])
        self.update()

    def _neck_bounds(self, x):
        w = max(100.0, float(self.width()))
        h = max(100.0, float(self.height()))
        t = max(0.0, min(1.0, (x - self.left_pad) / max(1.0, w - self.left_pad)))
        taper = (1.0 - t) * 5.0
        return self.top_pad + taper, (h - self.bot_pad) - taper

    def _string_y(self, s, x=None):
        mid_x = float(self.width()) * 0.5 if x is None else x
        yt, yb = self._neck_bounds(mid_x)
        span = max(12.0, yb - yt)
        return yt + (s - 1) * span / (self.STRINGS - 1)

    def _fret_x(self, f):
        w = max(120.0, float(self.width()))
        a = self.view_pos
        span = 2 ** (-a / 12.0) - 2 ** (-(a + self.VISIBLE_FRETS) / 12.0)
        scale = (w - self.left_pad - 14.0) / span
        return self.left_pad + scale * ((1.0 - 2 ** (-f / 12.0)) - (1.0 - 2 ** (-a / 12.0)))

    def _note_label(self, st, fr):
        midi = STD_OPEN_MIDI.get(st, 64) + fr
        return NOTE_NAMES[midi % 12]

    def _suggest_finger(self, fr, min_active_fret):
        if fr <= 0:
            return ""
        base = max(1, min_active_fret)
        diff = fr - base
        if diff <= 0:
            return "1"
        if diff == 1:
            return "2"
        if diff == 2:
            return "3"
        return "4"
    def mousePressEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        ex = float(event.position().x())
        ey = float(event.position().y())

        best_st = min(range(1, self.STRINGS + 1), key=lambda s: abs(self._string_y(s, ex) - ey))
        if abs(self._string_y(best_st, ex) - ey) > 18.0:
            return

        chosen_fret = None
        if self.view_pos <= 0.5 and ex <= self._fret_x(0) + 12.0:
            chosen_fret = 0
        else:
            a_int = max(0, int(self.view_pos))
            b_int = min(24, a_int + self.VISIBLE_FRETS + 1)
            for f in range(a_int, b_int):
                if self._fret_x(f) <= ex <= self._fret_x(f + 1):
                    chosen_fret = f + 1
                    break

        if chosen_fret is not None and 0 <= chosen_fret <= 24:
            self._flash_pt = (best_st, chosen_fret)
            self._flash_until = time.perf_counter() + 0.22
            if not self._timer.isActive():
                self._timer.start()
            self.update()
            self.noteClicked.emit(best_st, chosen_fret)

    def _on_anim_tick(self):
        now = time.perf_counter()
        anim_done = True
        if self._anim_t0 > 0.0:
            raw = min(1.0, (now - self._anim_t0) / self._anim_dur)
            ease = 1.0 - (1.0 - raw) ** 3
            self.view_pos = self._anim_from_view + (self._anim_to_view - self._anim_from_view) * ease
            self.marker_scale = self._anim_from_scale + (self._anim_to_scale - self._anim_from_scale) * ease
            if raw < 1.0:
                anim_done = False
            else:
                self.view_pos = self._anim_to_view
                self.marker_scale = self._anim_to_scale
                self._anim_t0 = 0.0

        if self._flash_pt is not None:
            if now >= self._flash_until:
                self._flash_pt = None
            else:
                anim_done = False

        if anim_done:
            self._timer.stop()
        self.update()

    def render(self, positions, preview=None, beat_ms=None, techs=None, chord="", next_chord=""):
        cur = positions or []
        prev = preview or []
        self._cur_tech = techs or {}
        self._chord_name = chord or ""
        self._next_chord = next_chord or ""

        frets = [fr for _, fr in cur + prev if fr > 0]
        margin = 2.0
        target = self.start_fret
        if frets:
            lo = min(frets) - margin
            hi = max(frets) - self.VISIBLE_FRETS + margin
            need = (lo < self.start_fret or max(frets) > self.start_fret + self.VISIBLE_FRETS - margin)
            if need:
                target = max(0.0, lo, hi)
                target = min(target, 24.0 - self.VISIBLE_FRETS)
        self.start_fret = float(target)
        self._cur_pts = cur
        self._prev_pts = prev

        view_moved = abs(target - self.view_pos) > 0.01
        self._anim_from_view = self.view_pos
        self._anim_to_view = float(target)
        self._anim_from_scale = 0.55 if view_moved else 0.72
        self._anim_to_scale = 1.0
        self._anim_dur = 0.24 if view_moved else 0.13
        self._anim_t0 = time.perf_counter()
        if not self._timer.isActive():
            self._timer.start()
        self.update()
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())
        p.fillRect(self.rect(), QColor("#090d16"))

        a = self.view_pos
        a_int = int(round(a))
        b_int = a_int + self.VISIBLE_FRETS
        x0 = self._fret_x(a)
        x1 = self._fret_x(a + self.VISIBLE_FRETS)
        yt0, yb0 = self._neck_bounds(x0)
        yt1, yb1 = self._neck_bounds(x1)

        # Подложка-карточка грифа
        p.setPen(QPen(QColor("#1f2937"), 1.0))
        p.setBrush(QColor("#111827"))
        p.drawRoundedRect(QRectF(2, self.top_pad - 5, w - 4, h - self.top_pad - self.bot_pad + 11), 10, 10)

        # Окантовка цвета слоновой кости
        bind_poly = QPolygonF([
            QPointF(x0, yt0 - 3), QPointF(x1, yt1 - 3),
            QPointF(x1, yb1 + 3), QPointF(x0, yb0 + 3)
        ])
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#ede5d8"))
        p.drawPolygon(bind_poly)

        # Палисандровая накладка с вертикальным градиентом объёма
        wood_grad = QLinearGradient(0, yt0, 0, yb0)
        wood_grad.setColorAt(0.0, QColor("#24140e"))
        wood_grad.setColorAt(0.5, QColor("#362016"))
        wood_grad.setColorAt(1.0, QColor("#21120c"))
        neck_poly = QPolygonF([
            QPointF(x0, yt0), QPointF(x1, yt1),
            QPointF(x1, yb1), QPointF(x0, yb0)
        ])
        p.setBrush(QBrush(wood_grad))
        p.drawPolygon(neck_poly)

        # Перламутровые точки ладов и подписи номеров снизу
        p.setFont(QFont("Segoe UI", 9, QFont.Bold))
        for f in LABEL_FRETS:
            if a < f <= a + self.VISIBLE_FRETS:
                fx = self._fret_x(f - 0.5)
                yt, yb = self._neck_bounds(fx)
                ym = (yt + yb) * 0.5
                dots = [ym - (yb - yt) * 0.24, ym + (yb - yt) * 0.24] if f in (12, 24) else [ym]
                for yd in dots:
                    pearl_g = QRadialGradient(fx - 1.5, yd - 1.5, 6.5)
                    pearl_g.setColorAt(0.0, QColor("#ffffff"))
                    pearl_g.setColorAt(0.75, QColor("#cbd5e1"))
                    pearl_g.setColorAt(1.0, QColor("#64748b"))
                    p.setPen(Qt.NoPen)
                    p.setBrush(QBrush(pearl_g))
                    p.drawEllipse(QPointF(fx, yd), 5.2, 5.2)

                p.setPen(QColor("#94a3b8"))
                p.drawText(QRectF(fx - 16, h - 21, 32, 18), Qt.AlignCenter, str(f))

        # Металлические порожки с тенью
        for f in range(max(0, a_int - 1), b_int + 2):
            fx = self._fret_x(f)
            if fx < x0 or fx > x1:
                continue
            yt, yb = self._neck_bounds(fx)
            p.setPen(QPen(QColor(15, 8, 5, 190), 2.5))
            p.drawLine(QPointF(fx + 1.5, yt), QPointF(fx + 1.5, yb))
            p.setPen(QPen(QColor("#cbd5e1"), 2.0))
            p.drawLine(QPointF(fx, yt), QPointF(fx, yb))

        # Костяной верхний порожек
        if a < 0.5:
            nx = self._fret_x(0)
            yt, yb = self._neck_bounds(nx)
            p.setPen(QPen(QColor("#94a3b8"), 1.0))
            p.setBrush(QColor("#faf6f0"))
            p.drawRoundedRect(QRectF(nx - 4.5, yt - 2, 6.5, yb - yt + 4), 2, 2)

        # Струны и цветные метки открытых струн слева
        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        for s in range(1, self.STRINGS + 1):
            y0_s = self._string_y(s, x0)
            y1_s = self._string_y(s, x1)
            lw = 1.1 + (s - 1) * 0.35
            scol = QColor("#c8a96e" if s >= 4 else "#e2e8f0")

            p.setPen(QPen(QColor(10, 5, 3, 180), lw + 0.8))
            p.drawLine(QPointF(x0, y0_s + 2.0), QPointF(x1, y1_s + 2.0))
            p.setPen(QPen(scol, lw))
            p.drawLine(QPointF(x0, y0_s), QPointF(x1, y1_s))

            p.setPen(QColor(STRING_COLORS[s - 1]))
            p.drawText(QRectF(6, y0_s - 9, 36, 18), Qt.AlignVCenter | Qt.AlignLeft, OPEN_LABELS[s - 1])

        # Верхняя информационная строка: Аккорд + Ноты
        cur_txt = self._chord_name if self._chord_name else "—"
        p.setPen(QPen(QColor("#38bdf8"), 1.2))
        p.setBrush(QColor("#111827"))
        box_w = max(136.0, len(cur_txt) * 13.0 + 76.0)
        p.drawRoundedRect(QRectF(48, 4, box_w, 26), 7, 7)

        p.setFont(QFont("Segoe UI", 8, QFont.Bold))
        p.setPen(QColor("#64748b"))
        p.drawText(QRectF(56, 4, 54, 26), Qt.AlignVCenter | Qt.AlignLeft, "АККОРД")

        p.setFont(QFont("Segoe UI", 12, QFont.Bold))
        p.setPen(QColor("#38bdf8"))
        p.drawText(QRectF(112, 4, box_w - 68, 26), Qt.AlignVCenter | Qt.AlignLeft, cur_txt)

        if self._next_chord and self._next_chord != self._chord_name:
            p.setFont(QFont("Segoe UI", 10, QFont.Bold))
            p.setPen(QColor("#94a3b8"))
            p.drawText(QRectF(48 + box_w + 12, 4, 200, 26), Qt.AlignVCenter | Qt.AlignLeft, f"далее → {self._next_chord}")

        if self._cur_pts:
            names = []
            for st, fr in sorted(self._cur_pts, key=lambda pt: -pt[0]):
                nm = self._note_label(st, fr)
                if nm not in names:
                    names.append(nm)
            p.setFont(QFont("Segoe UI", 9, QFont.Bold))
            p.setPen(QColor("#cbd5e1"))
            p.drawText(
                QRectF(w - 320, 4, 296, 26),
                Qt.AlignVCenter | Qt.AlignRight,
                "Ноты: " + " · ".join(names),
            )
        
        # Фоновый контур всего блока гаммы / пентатоники (если включено упражнение)
        active_set = {(st, fr) for st, fr in self._cur_pts}
        for st, fr, is_root in self._scale_box:
            if not (1 <= st <= 6) or (st, fr) in active_set:
                continue
            if fr > 0:
                if fr - 1 < self.view_pos or fr > self.view_pos + self.VISIBLE_FRETS:
                    continue
                mx = self._fret_x(fr - 0.5)
            else:
                if self.view_pos > 0.5:
                    continue
                mx = self._fret_x(0) + 8.0
            my = self._string_y(st, mx)
            r_box = 8.5
            sc = QColor(STRING_COLORS[st - 1])
            fill_box = QColor(sc.red(), sc.green(), sc.blue(), 42)
            pen_box = QPen(QColor("#fbbf24") if is_root else QColor(sc.red(), sc.green(), sc.blue(), 135), 1.6 if is_root else 1.1)
            p.setPen(pen_box)
            p.setBrush(fill_box)
            p.drawEllipse(QPointF(mx, my), r_box, r_box)
            p.setFont(QFont("Segoe UI", 7, QFont.Bold))
            p.setPen(QColor("#fbbf24") if is_root else QColor("#94a3b8"))
            p.drawText(QRectF(mx - r_box, my - r_box, r_box * 2, r_box * 2), Qt.AlignCenter, str(fr))

        # Следующие позиции (Preview)
        for st, fr in self._prev_pts:
            if not (1 <= st <= 6):
                continue
            if fr > 0:
                if fr - 1 < self.view_pos or fr > self.view_pos + self.VISIBLE_FRETS:
                    continue
                mx = self._fret_x(fr - 0.5)
            else:
                if self.view_pos > 0.5:
                    continue
                mx = self._fret_x(0) + 8.0
            my = self._string_y(st, mx)
            r = 7.5 * self.marker_scale
            p.setPen(QPen(QColor(STRING_COLORS[st - 1]), 1.2))
            p.setBrush(QColor(30, 41, 59, 210))
            p.drawEllipse(QPointF(mx, my), r, r)
            p.setFont(QFont("Segoe UI", 7, QFont.Bold))
            p.setPen(QColor("#94a3b8"))
            p.drawText(QRectF(mx - r, my - r, r * 2, r * 2), Qt.AlignCenter, str(fr))

        # Активные ноты с радиальным свечением и подсказкой пальца
        active_frets = [fr for _, fr in self._cur_pts if fr > 0]
        min_fr = min(active_frets) if active_frets else 1

        for st, fr in self._cur_pts:
            if not (1 <= st <= 6):
                continue
            if fr > 0:
                if fr - 1 < self.view_pos or fr > self.view_pos + self.VISIBLE_FRETS:
                    continue
                mx = self._fret_x(fr - 0.5)
            else:
                if self.view_pos > 0.5:
                    continue
                mx = self._fret_x(0) + 8.0

            my = self._string_y(st, mx)
            str_gap = abs(self._string_y(2, mx) - self._string_y(1, mx))
            adaptive_r = min(self.RADIUS, max(8.0, str_gap * 0.45))
            r = (adaptive_r if fr > 0 else min(8.5, adaptive_r)) * self.marker_scale
            base_col = QColor(STRING_COLORS[st - 1])
            tech = self._cur_tech.get(f"{st}:{fr}", "")

            # Мягкий радиальный ореол
            halo = QRadialGradient(mx, my, r * 1.85)
            c_in = QColor(base_col)
            c_in.setAlpha(110)
            c_out = QColor(base_col)
            c_out.setAlpha(0)
            halo.setColorAt(0.0, c_in)
            halo.setColorAt(1.0, c_out)
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(halo))
            p.drawEllipse(QPointF(mx, my), r * 1.85, r * 1.85)

            # Основная кнопка ноты
            fill_c = QColor("#64748b") if tech == "dead" else base_col
            out_c = QColor("#f97316") if tech == "bend" else QColor("#ffffff")
            p.setPen(QPen(out_c, 1.8))
            p.setBrush(fill_c)
            p.drawEllipse(QPointF(mx, my), r, r)

            label = "×" if tech == "dead" else str(fr)
            p.setFont(QFont("Segoe UI", 9, QFont.Bold))
            p.setPen(QColor("#090d16"))
            p.drawText(QRectF(mx - r, my - r, r * 2, r * 2), Qt.AlignCenter, label)

            # Маленький бейдж рекомендуемого пальца (1-4)
            finger = self._suggest_finger(fr, min_fr)
            if finger and tech != "dead":
                p.setFont(QFont("Segoe UI", 7, QFont.Bold))
                p.setPen(QColor("#cbd5e1"))
                p.drawText(QRectF(mx + r - 2, my - r - 6, 12, 12), Qt.AlignCenter, finger)

        # Вспышка при клике мышью
        if self._flash_pt:
            st, fr = self._flash_pt
            fx = self._fret_x(fr - 0.5) if fr > 0 else self._fret_x(0) + 8.0
            fy = self._string_y(st, fx)
            p.setPen(QPen(QColor("#ffffff"), 2.2))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(fx, fy), 14.0, 14.0)
            p.end()
