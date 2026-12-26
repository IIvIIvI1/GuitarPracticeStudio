import time
from PySide6.QtCore import Qt, QPointF, QRect, QRectF, Signal
from PySide6.QtGui import (
    QPainter, QColor, QPen, QBrush, QLinearGradient,
    QRadialGradient, QPolygonF, QFont
)
from PySide6.QtWidgets import QWidget

from ui.i18n import tr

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
    animationRequested = Signal()

    STRINGS = 6
    VISIBLE_FRETS = 15
    RADIUS = 11.5
    AFTERGLOW_MS = 170
    AFTERGLOW_STEPS = 12

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(130)
        self.setCursor(Qt.PointingHandCursor)

        # Строй трека: по умолчанию стандартный гитарный E-A-D-G-B-E (6 струн).
        # Реальный строй/число струн выставляет set_tuning() (бас 4/5, 7-струнка …).
        self.STRINGS = 6
        self._open_midi = [STD_OPEN_MIDI[i] for i in range(1, 7)]
        self._open_labels = list(OPEN_LABELS)
        # C3.2: каподастр (лад, на котором стоит каподастр; 0 = без каподастра)
        self._capo = 0
        self._lang = "ru"

        self.top_pad = 26.0
        self.bot_pad = 16.0
        self.left_pad = 48.0

        self.start_fret = 0.0
        self.view_pos = 0.0
        self.marker_scale = 1.0

        self._cur_pts = []
        self._prev_pts = []
        self._scale_box = []
        self._cur_tech = {}
        self._chord_name = ""
        self._next_chord = ""
        self._flash_pt = None
        self._flash_until = 0.0

        # Afterglow (B5.2): только что отзвучавшие ноты гаснут AFTERGLOW_MS
        self._afterglow = []
        self._afterglow_t0 = 0.0

        self._anim_from_view = 0.0
        self._anim_to_view = 0.0
        self._anim_from_scale = 1.0
        self._anim_to_scale = 1.0
        self._anim_t0 = 0.0
        self._anim_dur = 0.18

        # Счётчики времени кадра (B5.2): кадров / сумма мс / максимум мс
        self._pm_n = 0
        self._pm_sum = 0.0
        self._pm_max = 0.0

        # Своего таймера у виджета нет: кадры приходят от MainWindow._ui_timer (60 Гц)
        self._build_caches()

    def set_tuning(self, tuning=None, labels=None) -> None:
        """Строй трека: список MIDI открытых струн от 1-й (верхней) к нижней.

        Поддерживает 4/5/6/7 струн. Пустой или некорректный список → стандартный
        гитарный строй E-A-D-G-B-E (6 струн). Подписи струн строятся из MIDI,
        если готовый список labels не передан.
        """
        vals: list[int] = []
        for v in (tuning or ()):
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            if 12 <= iv <= 96:
                vals.append(iv)
        if not vals:
            vals = [STD_OPEN_MIDI[i] for i in range(1, 7)]
        vals = vals[:7]

        new_labels: list[str] = []
        for i, midi in enumerate(vals):
            if labels is not None and i < len(labels):
                new_labels.append(str(labels[i]))
            else:
                new_labels.append(f"{i + 1} {NOTE_NAMES[midi % 12]}")

        if len(vals) == self.STRINGS and vals == self._open_midi and new_labels == self._open_labels:
            return
        self._open_midi = vals
        self._open_labels = new_labels
        self.STRINGS = len(vals)
        self.reset_view()

    def set_capo(self, capo) -> None:
        """C3.2: лад каподастра (0..24, 0 = без каподастра)."""
        try:
            val = int(capo or 0)
        except (TypeError, ValueError):
            val = 0
        val = max(0, min(24, val))
        if val == self._capo:
            return
        self._capo = val
        self.update()

    def set_language(self, lang) -> None:
        """C3.2: язык подписи каподастра («Капо N» / «Capo N»)."""
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.update()

    def _capo_label(self) -> str:
        if self._capo <= 0:
            return ""
        tpl = tr(self._lang, "capo_badge")
        if not tpl or tpl == "capo_badge" or "capo_badge" in tpl:
            tpl = "Capo {0}" if self._lang == "en" else "Капо {0}"
        try:
            return tpl.format(self._capo)
        except Exception:
            return str(self._capo)

    def reset_view(self):
        self._cur_pts = []
        self._prev_pts = []
        self._scale_box = []
        self.start_fret = 0.0
        self.view_pos = 0.0
        self._chord_name = ""
        self._next_chord = ""
        self._cur_tech = {}
        self._afterglow = []
        self._afterglow_t0 = 0.0
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rebuild_wood_cache()

    def _build_caches(self):
        """Кэш шрифтов, цветов и градиентов — создаётся один раз (B5.2)."""
        self._font_fret = QFont("Segoe UI", 9, QFont.Bold)
        self._font_open = QFont("Segoe UI", 8, QFont.Bold)
        self._font_chord_lbl = QFont("Segoe UI", 8, QFont.Bold)
        self._font_chord = QFont("Segoe UI", 12, QFont.Bold)
        self._font_next = QFont("Segoe UI", 10, QFont.Bold)
        self._font_small = QFont("Segoe UI", 7, QFont.Bold)

        self._qcols = [QColor(c) for c in STRING_COLORS]
        self._c_bg = QColor("#090d16")
        self._c_bone = QColor("#ede5d8")
        self._c_fret_txt = QColor("#94a3b8")
        self._c_steel = QColor("#c8a96e")
        self._c_nickel = QColor("#e2e8f0")
        # C3.2: в покое струны — спокойный графитовый цвет (цвет STRING_COLORS — только при звучании)
        self._c_string_idle = QColor(58, 51, 44, 110)
        self._pen_capo = QPen(QColor("#10b981"), 1.4)
        self._c_capo_fill = QColor(16, 185, 129, 70)
        self._c_capo_text = QColor("#10b981")
        self._font_capo = QFont("Segoe UI", 8, QFont.Bold)
        self._c_card_fill = QColor("#111827")
        self._c_light = QColor("#cbd5e1")
        self._c_muted = QColor("#64748b")
        self._c_chord = QColor("#38bdf8")
        self._c_amber = QColor("#fbbf24")
        self._c_dead = QColor("#64748b")
        self._c_nut = QColor("#faf6f0")
        self._c_preview_fill = QColor(30, 41, 59, 210)

        # Готовые перья paintEvent (ни одного QPen в кадре)
        self._pen_card_border = QPen(QColor("#1f2937"), 1.0)
        self._pen_fret_shadow = QPen(QColor(15, 8, 5, 190), 2.5)
        self._pen_fret_metal = QPen(QColor("#cbd5e1"), 2.0)
        self._pen_nut = QPen(QColor("#94a3b8"), 1.0)
        self._pen_chord_box = QPen(QColor("#38bdf8"), 1.2)
        self._pen_note_normal = QPen(QColor("#ffffff"), 1.8)
        self._pen_note_bend = QPen(QColor("#f97316"), 1.8)
        self._pen_flash = QPen(QColor("#ffffff"), 2.2)
        self._pen_scale_root = QPen(QColor("#fbbf24"), 1.6)
        self._scale_pens = []
        self._preview_pens = []
        self._scale_fills = []
        for c in self._qcols:
            self._scale_pens.append(QPen(QColor(c.red(), c.green(), c.blue(), 135), 1.1))
            # C3.2: будущие позиции — нейтральная графитовая рамка (без цвета струны)
            self._preview_pens.append(QPen(self._c_string_idle, 1.2))
            self._scale_fills.append(QColor(c.red(), c.green(), c.blue(), 42))

        # LUT затухания: 12 ступеней альфы на каждую струну (ноль аллокаций в кадре)
        self._afterglow_cols = []
        self._string_glow_cols = []
        for c in self._qcols:
            ag = []
            sg = []
            for i in range(self.AFTERGLOW_STEPS):
                k = 1.0 - i / float(self.AFTERGLOW_STEPS)
                a1 = QColor(c)
                a1.setAlpha(int(170 * k * k))
                ag.append(a1)
                a2 = QColor(c)
                a2.setAlpha(int(96 * k * k))
                sg.append(a2)
            self._afterglow_cols.append(ag)
            self._string_glow_cols.append(sg)

        # Переиспользуемые перья: цвет и толщина меняются через setColor/setWidthF
        self._glow_pen = QPen(QColor("#ffffff"), 3.0)
        self._glow_pen.setCapStyle(Qt.RoundCap)
        self._ag_pen = QPen(QColor("#ffffff"), 2.0)
        self._ag_pen.setCapStyle(Qt.RoundCap)
        self._shadow_pen = QPen(QColor(10, 5, 3, 180), 2.0)
        self._string_pen = QPen(QColor("#e2e8f0"), 1.5)

        # Кэшированные градиенты-ореолы: локальный радиус 1.0 → масштаб кистью в кадре
        self._halo_brushes = []
        for c in self._qcols:
            c_in = QColor(c)
            c_in.setAlpha(110)
            c_out = QColor(c)
            c_out.setAlpha(0)
            hg = QRadialGradient(0.0, 0.0, 1.0)
            hg.setColorAt(0.0, c_in)
            hg.setColorAt(1.0, c_out)
            self._halo_brushes.append(QBrush(hg))

        pearl = QRadialGradient(-1.5, -1.5, 6.5)
        pearl.setColorAt(0.0, QColor("#ffffff"))
        pearl.setColorAt(0.75, QColor("#cbd5e1"))
        pearl.setColorAt(1.0, QColor("#64748b"))
        self._pearl_brush = QBrush(pearl)

        self._rebuild_wood_cache()

    def _rebuild_wood_cache(self):
        """Градиент накладки: x0 = left_pad → taper = 5.0, координаты постоянны."""
        yt = self.top_pad + 5.0
        yb = max(yt + 12.0, float(self.height()) - self.bot_pad - 5.0)
        g = QLinearGradient(0.0, yt, 0.0, yb)
        g.setColorAt(0.0, QColor("#24140e"))
        g.setColorAt(0.5, QColor("#362016"))
        g.setColorAt(1.0, QColor("#21120c"))
        self._wood_grad = g
        self._wood_brush = QBrush(g)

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
        return yt + (s - 1) * span / max(1, self.STRINGS - 1)

    def _fret_x(self, f):
        w = max(120.0, float(self.width()))
        a = self.view_pos
        span = 2 ** (-a / 12.0) - 2 ** (-(a + self.VISIBLE_FRETS) / 12.0)
        scale = (w - self.left_pad - 14.0) / span
        return self.left_pad + scale * ((1.0 - 2 ** (-f / 12.0)) - (1.0 - 2 ** (-a / 12.0)))

    def _note_label(self, st, fr):
        idx = int(st) - 1
        base = self._open_midi[idx] if 0 <= idx < len(self._open_midi) else 64
        # C3.2: с каподастром нота звучит выше на capo полутонов
        return NOTE_NAMES[(base + self._capo + int(fr)) % 12]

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
            self.animationRequested.emit()
            self.update()
            self.noteClicked.emit(best_st, chosen_fret)

    def has_active_animation(self) -> bool:
        """Нужны ли виджету кадры 60 Гц (опрос без побочных эффектов)."""
        return self._anim_t0 > 0.0 or self._flash_pt is not None or bool(self._afterglow)

    def advance_frame(self, now: float) -> None:
        """Один кадр от общего тикера 60 Гц (вызывает MainWindow._ui_timer)."""
        full_repaint = False
        if self._anim_t0 > 0.0:
            full_repaint = True
            raw = min(1.0, max(0.0, (now - self._anim_t0) / self._anim_dur))
            ease = 1.0 - (1.0 - raw) ** 3
            self.view_pos = self._anim_from_view + (self._anim_to_view - self._anim_from_view) * ease
            self.marker_scale = self._anim_from_scale + (self._anim_to_scale - self._anim_from_scale) * ease
            if raw >= 1.0:
                self.view_pos = self._anim_to_view
                self.marker_scale = self._anim_to_scale
                self._anim_t0 = 0.0

        if self._flash_pt is not None and now >= self._flash_until:
            self._flash_pt = None

        if self._afterglow and (now - self._afterglow_t0) >= (self.AFTERGLOW_MS / 1000.0):
            self._afterglow = []
            self._afterglow_t0 = 0.0

        if full_repaint:
            self.update()
        else:
            self.update(self._fade_dirty_rect())

    def force_repaint(self) -> None:
        """Принудительный repaint после возврата окна из свёрнутого/скрытого состояния."""
        self.repaint()

    def take_paint_stats(self):
        """Отдаёт (кадров, сумма мс, максимум мс) времени paintEvent и обнуляет счётчики."""
        stats = (self._pm_n, self._pm_sum, self._pm_max)
        self._pm_n = 0
        self._pm_sum = 0.0
        self._pm_max = 0.0
        return stats

    def _afterglow_progress(self, now: float) -> float:
        if not self._afterglow:
            return 1.0
        return max(0.0, min(1.0, (now - self._afterglow_t0) / (self.AFTERGLOW_MS / 1000.0)))

    def _string_glow_steps(self, now: float):
        """Ступень свечения струны: -1 — нет, 0 — активная, >0 — затухание afterglow."""
        steps = [-1] * self.STRINGS
        for st, _fr in self._cur_pts:
            if 1 <= st <= self.STRINGS:
                steps[st - 1] = 0
        if self._afterglow:
            prog = self._afterglow_progress(now)
            if prog < 1.0:
                idx = min(self.AFTERGLOW_STEPS - 1, int(prog * self.AFTERGLOW_STEPS))
                for st, _fr in self._afterglow:
                    if 1 <= st <= self.STRINGS and steps[st - 1] < 0:
                        steps[st - 1] = idx
        return steps

    def _fade_dirty_rect(self):
        """Dirty rect вокруг затухающих маркеров и полосы подсвеченных струн."""
        w = float(self.width())
        h = float(self.height())
        left = w
        right = 0.0
        top = h
        bottom = 0.0

        pts = list(self._afterglow)
        if self._flash_pt is not None:
            pts.append(self._flash_pt)
        for st, fr in pts:
            if not (1 <= st <= self.STRINGS):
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
            r = self.RADIUS * 2.6
            left = min(left, mx - r)
            right = max(right, mx + r)
            top = min(top, my - r)
            bottom = max(bottom, my + r)

        if self._afterglow or self._cur_pts:
            yt, yb = self._neck_bounds(self.left_pad)
            left = min(left, 0.0)
            right = max(right, w)
            top = min(top, yt - 12.0)
            bottom = max(bottom, yb + 12.0)

        if right <= left or bottom <= top:
            return QRect(0, 0, int(w), int(h))

        pad = 4.0
        x0 = max(0, int(left - pad))
        y0 = max(0, int(top - pad))
        x1 = min(int(w), int(right + pad) + 1)
        y1 = min(int(h), int(bottom + pad) + 1)
        return QRect(x0, y0, max(1, x1 - x0), max(1, y1 - y0))

    def render(self, positions, preview=None, beat_ms=None, techs=None, chord="", next_chord=""):
        cur = positions or []
        prev = preview or []
        now = time.perf_counter()

        # Afterglow (B5.2): ноты, которые только что звучали и сменились, гаснут 170 мс
        new_set = set(cur)
        faded = [(st, fr) for st, fr in self._cur_pts if (st, fr) not in new_set and 1 <= st <= self.STRINGS]
        if faded:
            self._afterglow = faded[: self.STRINGS]
            self._afterglow_t0 = now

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
        self._anim_t0 = now
        self.animationRequested.emit()
        self.update()

    def paintEvent(self, event):
        t_paint0 = time.perf_counter()
        now = t_paint0
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        w = float(self.width())
        h = float(self.height())
        p.fillRect(self.rect(), self._c_bg)

        a = self.view_pos
        a_int = int(round(a))
        b_int = a_int + self.VISIBLE_FRETS
        x0 = self._fret_x(a)
        x1 = self._fret_x(a + self.VISIBLE_FRETS)
        yt0, yb0 = self._neck_bounds(x0)
        yt1, yb1 = self._neck_bounds(x1)

        # Подложка-карточка грифа
        p.setPen(self._pen_card_border)
        p.setBrush(self._c_card_fill)
        p.drawRoundedRect(QRectF(2, self.top_pad - 5, w - 4, h - self.top_pad - self.bot_pad + 11), 10, 10)

        # Окантовка цвета слоновой кости
        bind_poly = QPolygonF([
            QPointF(x0, yt0 - 3), QPointF(x1, yt1 - 3),
            QPointF(x1, yb1 + 3), QPointF(x0, yb0 + 3)
        ])
        p.setPen(Qt.NoPen)
        p.setBrush(self._c_bone)
        p.drawPolygon(bind_poly)

        # Палисандровая накладка: кэшированный градиент (собран в __init__/resizeEvent)
        neck_poly = QPolygonF([
            QPointF(x0, yt0), QPointF(x1, yt1),
            QPointF(x1, yb1), QPointF(x0, yb0)
        ])
        p.setBrush(self._wood_brush)
        p.drawPolygon(neck_poly)

        # Перламутровые точки ладов и подписи номеров снизу
        p.setFont(self._font_fret)
        for f in LABEL_FRETS:
            if a < f <= a + self.VISIBLE_FRETS:
                fx = self._fret_x(f - 0.5)
                yt, yb = self._neck_bounds(fx)
                ym = (yt + yb) * 0.5
                dots = [ym - (yb - yt) * 0.24, ym + (yb - yt) * 0.24] if f in (12, 24) else [ym]
                for yd in dots:
                    p.save()
                    p.translate(fx, yd)
                    p.setPen(Qt.NoPen)
                    p.setBrush(self._pearl_brush)
                    p.drawEllipse(QPointF(0.0, 0.0), 5.2, 5.2)
                    p.restore()

                p.setPen(self._c_fret_txt)
                p.drawText(QRectF(fx - 16, h - 21, 32, 18), Qt.AlignCenter, str(f))

        # Металлические порожки с тенью
        for f in range(max(0, a_int - 1), b_int + 2):
            fx = self._fret_x(f)
            if fx < x0 or fx > x1:
                continue
            yt, yb = self._neck_bounds(fx)
            p.setPen(self._pen_fret_shadow)
            p.drawLine(QPointF(fx + 1.5, yt), QPointF(fx + 1.5, yb))
            p.setPen(self._pen_fret_metal)
            p.drawLine(QPointF(fx, yt), QPointF(fx, yb))

        # Костяной верхний порожек
        if a < 0.5:
            nx = self._fret_x(0)
            yt, yb = self._neck_bounds(nx)
            p.setPen(self._pen_nut)
            p.setBrush(self._c_nut)
            p.drawRoundedRect(QRectF(nx - 4.5, yt - 2, 6.5, yb - yt + 4), 2, 2)

        # Струны и цветные метки открытых струн слева
        p.setFont(self._font_open)
        glow_steps = self._string_glow_steps(now)
        for s in range(1, self.STRINGS + 1):
            y0_s = self._string_y(s, x0)
            y1_s = self._string_y(s, x1)
            lw = 1.1 + (s - 1) * 0.35
            # C3.2: спокойные графитовые струны; цвет STRING_COLORS загорается при звучании
            scol = self._c_string_idle

            # Подсветка активной струны (B5.2): мягкое свечение под нитью, без градиентов
            step = glow_steps[s - 1]
            if step >= 0:
                glow_col = self._string_glow_cols[(s - 1) % len(self._string_glow_cols)][step]
                for extra in (6.0, 3.0):
                    self._glow_pen.setColor(glow_col)
                    self._glow_pen.setWidthF(lw + extra)
                    p.setPen(self._glow_pen)
                    p.drawLine(QPointF(x0, y0_s), QPointF(x1, y1_s))

            self._shadow_pen.setWidthF(lw + 0.8)
            p.setPen(self._shadow_pen)
            p.drawLine(QPointF(x0, y0_s + 2.0), QPointF(x1, y1_s + 2.0))
            self._string_pen.setColor(scol)
            self._string_pen.setWidthF(lw)
            p.setPen(self._string_pen)
            p.drawLine(QPointF(x0, y0_s), QPointF(x1, y1_s))

            p.setPen(self._qcols[(s - 1) % len(self._qcols)])
            p.drawText(QRectF(6, y0_s - 9, 36, 18), Qt.AlignVCenter | Qt.AlignLeft, self._open_labels[s - 1])

        # C3.2: аккуратная отметка порожка каподастра на соответствующем ладу
        if self._capo > 0:
            fx_c = self._fret_x(self._capo - 0.5)
            if x0 <= fx_c <= x1:
                yt_c, yb_c = self._neck_bounds(fx_c)
                p.setPen(self._pen_capo)
                p.setBrush(self._c_capo_fill)
                p.drawRoundedRect(QRectF(fx_c - 3.0, yt_c - 3.0, 6.0, yb_c - yt_c + 6.0), 3, 3)
                capo_txt = self._capo_label()
                if capo_txt:
                    p.setFont(self._font_capo)
                    p.setPen(self._c_capo_text)
                    p.drawText(QRectF(fx_c - 40.0, yb_c + 2.0, 80.0, 16.0), Qt.AlignCenter, capo_txt)
                    p.setFont(self._font_open)

        # Верхняя информационная строка: Аккорд + Ноты
        cur_txt = self._chord_name if self._chord_name else "—"
        p.setPen(self._pen_chord_box)
        p.setBrush(self._c_card_fill)
        box_w = max(136.0, len(cur_txt) * 13.0 + 76.0)
        p.drawRoundedRect(QRectF(48, 4, box_w, 26), 7, 7)

        p.setFont(self._font_chord_lbl)
        p.setPen(self._c_muted)
        p.drawText(QRectF(56, 4, 54, 26), Qt.AlignVCenter | Qt.AlignLeft, "АККОРД")

        p.setFont(self._font_chord)
        p.setPen(self._c_chord)
        p.drawText(QRectF(112, 4, box_w - 68, 26), Qt.AlignVCenter | Qt.AlignLeft, cur_txt)

        if self._next_chord and self._next_chord != self._chord_name:
            p.setFont(self._font_next)
            p.setPen(self._c_fret_txt)
            p.drawText(QRectF(48 + box_w + 12, 4, 200, 26), Qt.AlignVCenter | Qt.AlignLeft, f"далее → {self._next_chord}")

        if self._cur_pts:
            names = []
            for st, fr in sorted(self._cur_pts, key=lambda pt: -pt[0]):
                nm = self._note_label(st, fr)
                if nm not in names:
                    names.append(nm)
            p.setFont(self._font_fret)
            p.setPen(self._c_light)
            p.drawText(
                QRectF(w - 320, 4, 296, 26),
                Qt.AlignVCenter | Qt.AlignRight,
                "Ноты: " + " · ".join(names),
            )
        
        # Фоновый контур всего блока гаммы / пентатоники (если включено упражнение)
        active_set = {(st, fr) for st, fr in self._cur_pts}
        for st, fr, is_root in self._scale_box:
            if not (1 <= st <= self.STRINGS) or (st, fr) in active_set:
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
            p.setPen(self._pen_scale_root if is_root else self._scale_pens[(st - 1) % len(self._scale_pens)])
            p.setBrush(self._scale_fills[(st - 1) % len(self._scale_fills)])
            p.drawEllipse(QPointF(mx, my), r_box, r_box)
            p.setFont(self._font_small)
            p.setPen(self._c_amber if is_root else self._c_fret_txt)
            p.drawText(QRectF(mx - r_box, my - r_box, r_box * 2, r_box * 2), Qt.AlignCenter, str(fr))

        # Следующие позиции (Preview)
        for st, fr in self._prev_pts:
            if not (1 <= st <= self.STRINGS):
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
            p.setPen(self._preview_pens[(st - 1) % len(self._preview_pens)])
            p.setBrush(self._c_preview_fill)
            p.drawEllipse(QPointF(mx, my), r, r)
            p.setFont(self._font_small)
            p.setPen(self._c_muted)
            p.drawText(QRectF(mx - r, my - r, r * 2, r * 2), Qt.AlignCenter, str(fr))

        # Активные ноты с радиальным свечением и подсказкой пальца
        active_frets = [fr for _, fr in self._cur_pts if fr > 0]
        min_fr = min(active_frets) if active_frets else 1

        for st, fr in self._cur_pts:
            if not (1 <= st <= self.STRINGS):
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
            str_gap = (
                abs(self._string_y(2, mx) - self._string_y(1, mx))
                if self.STRINGS > 1
                else 24.0
            )
            adaptive_r = min(self.RADIUS, max(8.0, str_gap * 0.45))
            r = (adaptive_r if fr > 0 else min(8.5, adaptive_r)) * self.marker_scale
            base_col = self._qcols[(st - 1) % len(self._qcols)]
            tech = self._cur_tech.get(f"{st}:{fr}", "")

            # Мягкий радиальный ореол: кэшированный градиент (локальный радиус 1.0)
            p.save()
            p.translate(mx, my)
            p.scale(r * 1.85, r * 1.85)
            p.setPen(Qt.NoPen)
            p.setBrush(self._halo_brushes[(st - 1) % len(self._halo_brushes)])
            p.drawEllipse(QPointF(0.0, 0.0), 1.0, 1.0)
            p.restore()

            # Основная кнопка ноты
            p.setPen(self._pen_note_bend if tech == "bend" else self._pen_note_normal)
            p.setBrush(self._c_dead if tech == "dead" else base_col)
            p.drawEllipse(QPointF(mx, my), r, r)

            label = "×" if tech == "dead" else str(fr)
            p.setFont(self._font_fret)
            p.setPen(self._c_bg)
            p.drawText(QRectF(mx - r, my - r, r * 2, r * 2), Qt.AlignCenter, label)

            # Маленький бейдж рекомендуемого пальца (1-4)
            finger = self._suggest_finger(fr, min_fr)
            if finger and tech != "dead":
                p.setFont(self._font_small)
                p.setPen(self._c_light)
                p.drawText(QRectF(mx + r - 2, my - r - 6, 12, 12), Qt.AlignCenter, finger)

        # Afterglow (B5.2): затухающие кольца только что отзвучавших нот
        if self._afterglow:
            ag_prog = self._afterglow_progress(now)
            if ag_prog < 1.0:
                ag_step = min(self.AFTERGLOW_STEPS - 1, int(ag_prog * self.AFTERGLOW_STEPS))
                p.setBrush(Qt.NoBrush)
                for st, fr in self._afterglow:
                    if not (1 <= st <= self.STRINGS):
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
                    r_ag = self.RADIUS * (1.0 + 0.35 * ag_prog)
                    self._ag_pen.setColor(self._afterglow_cols[(st - 1) % len(self._afterglow_cols)][ag_step])
                    p.setPen(self._ag_pen)
                    p.drawEllipse(QPointF(mx, my), r_ag, r_ag)

        # Вспышка при клике мышью
        if self._flash_pt:
            st, fr = self._flash_pt
            fx = self._fret_x(fr - 0.5) if fr > 0 else self._fret_x(0) + 8.0
            fy = self._string_y(st, fx)
            p.setPen(self._pen_flash)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(fx, fy), 14.0, 14.0)
        p.end()

        # Замер времени кадра (B5.2): бюджет ≤ 16.6 мс
        ms = (time.perf_counter() - t_paint0) * 1000.0
        self._pm_n += 1
        self._pm_sum += ms
        if ms > self._pm_max:
            self._pm_max = ms
