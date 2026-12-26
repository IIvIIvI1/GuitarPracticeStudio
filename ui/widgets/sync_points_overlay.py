"""C2: визуальный редактор опорных точек синхронизации табулатуры и MP3.

Виджет-оверлей кладётся поверх MinimapWidget (setGeometry(self.rect())) и
показывается только в режиме редактирования синхронизации.

Две линии — Tab (y = LINE_TAB_Y) и MP3 (y = LINE_MP3_Y). У каждой опорной
точки два якоря (кружка), связанных штриховой линией:
  * верхний (Tab) — тянется по горизонтали, меняет tab_sample;
  * нижний (MP3) — тянется по горизонтали, меняет mp3_sample.
Оба перемещения clamp'ятся по соседям, поэтому монотонность SyncMap
сохраняется автоматически.

Взаимодействие:
  * ЛКМ по пустому месту — добавить точку (mp3_sample = tab_to_mp3(tab), на
    пустой карте это identity);
  * перетаскивание якоря — сдвиг точки (монотонность через clamp);
  * ПКМ по точке — удалить;
  * двойной клик — сбросить карту (clear).
Сигнал sync_map_changed(SyncMap) эмитится при добавлении/удалении/сбросе и
ОДИН раз на отпускание кнопки после перетаскивания (чтобы не запускать
фоновый ресемплинг на каждый пиксель).

60 FPS-дисциплина: QPen/QBrush/QColor создаются один раз в __init__,
геометрия (PointVisual + x-координаты MP3-якорей) пересчитывается только в
_rebuild_visuals() (resize/set_sync_map/set_song_duration/правка карты),
в paintEvent — только чтение кэша и отрисовка (0 аллокаций Qt-объектов).
Цвета — из палитры проекта: normal #10b981, hover #34d399, dragging #fbbf24.

C3.4: подпись точки «Такт N (мм:сс.д) ↔ MP3 мм:сс.д» при наведении и
перетаскивании (сетка тактов из minimap), якоря можно посадить на центры
дорожек пиков (set_anchor_ys), сигнал point_released(int) — для мгновенной
проверки стыка на слух из MainWindow.
"""

from __future__ import annotations

import bisect
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from core.sync_map import SyncMap, SyncPoint
from ui.i18n import tr

# Геометрия (согласована с ui/widgets/minimap_widget.py: CARD_PAD = 6)
PAD_X = 6.0
POINT_RADIUS = 6
LINE_TAB_Y = 24
LINE_MP3_Y = 36
HIT_TOLERANCE = 10

ANCHOR_TAB = "tab"
ANCHOR_MP3 = "mp3"


def format_mmss_d(sample: int, sample_rate: int = 48000) -> str:
    """C3.4: сэмплы -> «мм:сс.д» (десятые доли секунды), например 01:23.4."""
    try:
        sr = max(1, int(sample_rate or 48000))
        value = max(0, int(sample or 0))
    except (TypeError, ValueError):
        return "00:00.0"
    tenths_total = int(round(float(value) * 10.0 / float(sr)))
    tenths = tenths_total % 10
    total_sec = tenths_total // 10
    minutes = total_sec // 60
    seconds = total_sec % 60
    return f"{minutes:02d}:{seconds:02d}.{tenths}"


def measure_number_at(measure_starts, measure_numbers, sample) -> int | None:
    """C3.4: номер такта (1-based) для позиции sample или None.

    measure_starts — отсортированные начала тактов в сэмплах;
    measure_numbers — параллельные номера (пусто -> 1..N).
    """
    if not measure_starts:
        return None
    try:
        value = int(sample)
    except (TypeError, ValueError):
        return None
    idx = bisect.bisect_right(measure_starts, value) - 1
    if idx < 0:
        return None
    if measure_numbers and idx < len(measure_numbers):
        try:
            return int(measure_numbers[idx])
        except (TypeError, ValueError):
            return None
    return int(idx) + 1


@dataclass
class PointVisual:
    """Кэш отрисовки одной опорной точки (пересчитывается вне paintEvent)."""

    index: int
    tab_sample: int
    mp3_sample: int
    x: int
    y_tab: int
    y_mp3: int
    hit_rect: QRect
    visible: bool = True  # C3.1: попадает ли точка в видимое окно зума


class SyncPointsOverlay(QWidget):
    """Оверлей редактора опорных точек синхронизации поверх мини-карты."""

    sync_map_changed = Signal(object)  # SyncMap
    point_hovered = Signal(int)        # индекс точки под курсором или -1
    point_released = Signal(int)       # C3.4: точка отпущена (индекс) — проверка стыка

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setCursor(Qt.PointingHandCursor)

        self._sync_map: SyncMap = SyncMap()
        self._tab_total: int = 0
        self._mp3_total: int = 0

        # C3.1: видимое окно (зум 1x/2x/4x) — 0 в span означает «весь диапазон»
        self._view_start: int = 0
        self._view_span: int = 0
        self._y_tab: int = LINE_TAB_Y
        self._y_mp3: int = LINE_MP3_Y
        # C3.4: якоря на дорожках пиков (0 -> расчёт по высоте) и сетка тактов
        self._anchor_tab_y: int = 0
        self._anchor_mp3_y: int = 0
        self._measure_starts: list[int] = []
        self._measure_numbers: list[int] = []
        self._sample_rate: int = 48000
        self._lang: str = "ru"

        # Кэш геометрии (только чтение в paintEvent)
        self._visuals: list[PointVisual] = []
        self._mp3_xs: list[int] = []
        self._line_x0: int = int(PAD_X)
        self._line_x1: int = int(PAD_X) + 1

        # Состояние взаимодействия
        self._hover_index: int = -1
        self._hover_anchor: str = ""
        self._drag_index: int = -1
        self._drag_anchor: str = ""
        self._dragging: bool = False
        self._drag_moved: bool = False

        self._build_caches()

    # --- Кэш перьев/кистей (один раз, в paintEvent ничего не создаём) ---

    def _build_caches(self) -> None:
        self._pen_line_tab = QPen(QColor(74, 63, 55, 190), 1.0)
        self._pen_line_mp3 = QPen(QColor(74, 63, 55, 190), 1.0)

        self._pen_link = QPen(QColor(16, 185, 129, 120), 1.0, Qt.DashLine)
        self._pen_link_drag = QPen(QColor(251, 191, 36, 210), 1.0, Qt.DashLine)

        self._pen_normal = QPen(QColor("#10b981"), 1.6)
        self._brush_normal = QBrush(QColor("#10b981"))
        self._pen_hover = QPen(QColor("#34d399"), 1.8)
        self._brush_hover = QBrush(QColor("#34d399"))
        self._pen_drag = QPen(QColor("#fbbf24"), 2.0)
        self._brush_drag = QBrush(QColor("#fbbf24"))
        self._brush_core = QBrush(QColor("#f5eee6"))

    # --- Публичное API ---

    @property
    def sync_map(self) -> SyncMap:
        return self._sync_map

    @property
    def visuals(self) -> list:
        """Кэш геометрии точек (только чтение; используется мышью и тестами)."""
        return self._visuals

    def set_sync_map(self, sync_map) -> None:
        """Устанавливает карту без эмита сигнала (копия — без общей мутации)."""
        if isinstance(sync_map, SyncMap):
            self._sync_map = SyncMap.from_dict(sync_map.to_dict())
        elif isinstance(sync_map, dict):
            self._sync_map = SyncMap.from_dict(sync_map)
        else:
            self._sync_map = SyncMap()
        self._reset_interaction()
        self._rebuild_visuals()
        self.update()

    def set_song_duration(self, total_samples: int, mp3_samples: int) -> None:
        """Длительности в сэмплах: табулатура и исходный (декодированный) MP3."""
        try:
            self._tab_total = max(0, int(total_samples or 0))
        except (TypeError, ValueError):
            self._tab_total = 0
        try:
            self._mp3_total = max(0, int(mp3_samples or 0))
        except (TypeError, ValueError):
            self._mp3_total = 0
        self._reset_interaction()
        self._rebuild_visuals()
        self.update()

    def set_view(self, view_start_sample: int, view_span_samples: int) -> None:
        """C3.1: видимое окно табулатуры (в сэмплах) — зум 1x/2x/4x и прокрутка.

        span <= 0 или span >= длительности -> весь диапазон (зум 1x, как раньше).
        Точки вне окна не рисуются и не участвуют в hit-test.
        """
        try:
            start = max(0, int(view_start_sample or 0))
        except (TypeError, ValueError):
            start = 0
        try:
            span = int(view_span_samples or 0)
        except (TypeError, ValueError):
            span = 0
        if self._tab_total > 0 and 0 < span < self._tab_total:
            start = max(0, min(start, self._tab_total - span))
            self._view_start = start
            self._view_span = span
        else:
            self._view_start = 0
            self._view_span = 0
        self._rebuild_visuals()
        self.update()

    # --- C3.4: якоря на дорожках пиков, сетка тактов, подпись точки ---

    def set_anchor_ys(self, y_tab: int, y_mp3: int) -> None:
        """C3.4: посадить якоря Tab/MP3 на центры дорожек пиков (0, 0 -> по высоте)."""
        try:
            yt = int(y_tab)
            ym = int(y_mp3)
        except (TypeError, ValueError):
            yt, ym = 0, 0
        if yt <= 0 or ym <= 0:
            yt, ym = 0, 0
        if yt == self._anchor_tab_y and ym == self._anchor_mp3_y:
            return
        self._anchor_tab_y = yt
        self._anchor_mp3_y = ym
        self._rebuild_visuals()
        self.update()

    def set_measure_grid(self, measure_starts, measure_numbers=None, sample_rate: int = 48000) -> None:
        """C3.4: начала тактов (сэмплы) и их номера для подписи «Такт N»."""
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
            self._sample_rate = max(1, int(sample_rate or 48000))
        except (TypeError, ValueError):
            self._sample_rate = 48000
        self._refresh_tooltip(self._hover_index)

    def set_language(self, lang) -> None:
        """C3.4: язык подписи точки (ru/en)."""
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self._refresh_tooltip(self._hover_index)

    def point_tooltip(self, index: int) -> str:
        """C3.4: подпись точки «Такт N (мм:сс.д) ↔ MP3 мм:сс.д» (ru/en)."""
        try:
            i = int(index)
        except (TypeError, ValueError):
            return ""
        points = self._sync_map.points
        if not (0 <= i < len(points)):
            return ""
        p = points[i]
        bar = measure_number_at(self._measure_starts, self._measure_numbers, p.tab_sample)
        bar_txt = str(bar) if bar is not None else "—"
        tab_txt = format_mmss_d(p.tab_sample, self._sample_rate)
        mp3_txt = format_mmss_d(p.mp3_sample, self._sample_rate)
        tpl = tr(self._lang, "sync_point_tooltip")
        if not tpl or tpl == "sync_point_tooltip" or tpl.startswith("sync_point_tooltip"):
            tpl = "Такт {0} ({1}) ↔ MP3 {2}" if self._lang == "ru" else "Bar {0} ({1}) ↔ MP3 {2}"
        try:
            return tpl.format(bar_txt, tab_txt, mp3_txt)
        except Exception:
            return f"{bar_txt} ({tab_txt}) ↔ MP3 {mp3_txt}"

    def _refresh_tooltip(self, index: int) -> None:
        if 0 <= int(index) < len(self._sync_map.points):
            self.setToolTip(self.point_tooltip(index))
        else:
            self.setToolTip("")

    def _view_bounds(self, total: int) -> tuple:
        """(start, span) видимого окна оси total; (0, 0) = весь диапазон."""
        if total <= 0 or self._view_span <= 0 or self._view_span >= total:
            return 0, 0
        start = max(0, min(self._view_start, total - self._view_span))
        return start, self._view_span

    def _mp3_view_bounds(self) -> tuple:
        """Окно MP3, соответствующее видимому окну Tab (через SyncMap)."""
        if self._mp3_total <= 0 or self._tab_total <= 0 or self._view_span <= 0:
            return 0, 0
        if self._view_span >= self._tab_total:
            return 0, 0
        start_t = max(0, min(self._view_start, self._tab_total - self._view_span))
        end_t = min(self._tab_total, start_t + self._view_span)
        m0 = int(round(self._sync_map.tab_to_mp3(start_t)))
        m1 = int(round(self._sync_map.tab_to_mp3(end_t)))
        m0 = max(0, min(m0, self._mp3_total - 1))
        m1 = max(m0 + 1, min(m1, self._mp3_total))
        if (m1 - m0) >= self._mp3_total:
            return 0, 0
        return m0, m1 - m0

    # --- Геометрия (пересчёт вне paintEvent) ---

    def _inner_w(self) -> float:
        return max(1.0, float(self.width()) - 2.0 * PAD_X)

    def _sample_to_x(
        self, sample: int, total: int, inner_w: float, view_start: int = 0, view_span: int = 0
    ) -> int:
        if total <= 0:
            return int(round(PAD_X))
        if view_span > 0:
            ratio = (float(sample) - float(view_start)) / float(view_span)
        else:
            ratio = float(sample) / float(total)
        ratio = max(0.0, min(1.0, ratio))
        return int(round(PAD_X + ratio * inner_w))

    def _x_to_sample(
        self, x: int, total: int, inner_w: float, view_start: int = 0, view_span: int = 0
    ) -> int:
        if total <= 0:
            return 0
        ratio = (float(x) - PAD_X) / max(1.0, inner_w)
        ratio = max(0.0, min(0.9999999, ratio))
        if view_span > 0:
            return max(0, min(total - 1, int(view_start + ratio * view_span)))
        return max(0, min(total - 1, int(ratio * total)))

    def _rebuild_visuals(self) -> None:
        inner_w = self._inner_w()
        self._line_x0 = int(round(PAD_X))
        self._line_x1 = int(round(PAD_X + inner_w))
        # C3.1: линии Tab/MP3 масштабируются по высоте (48 px -> 24/36, 96 px -> 48/72)
        # C3.4: в режиме синхронизации minimap задаёт центры дорожек пиков
        h = int(self.height() or 48)
        if self._anchor_tab_y > 0 and self._anchor_mp3_y > 0:
            self._y_tab = int(self._anchor_tab_y)
            self._y_mp3 = int(self._anchor_mp3_y)
        else:
            self._y_tab = max(LINE_TAB_Y, int(round(h * 0.5)))
            self._y_mp3 = max(LINE_MP3_Y, int(round(h * 0.75)))
        tab_start, tab_span = self._view_bounds(self._tab_total)
        mp3_start, mp3_span = self._mp3_view_bounds()
        visuals: list[PointVisual] = []
        mp3_xs: list[int] = []
        for i, p in enumerate(self._sync_map.points):
            x = self._sample_to_x(p.tab_sample, self._tab_total, inner_w, tab_start, tab_span)
            mx = self._sample_to_x(p.mp3_sample, self._mp3_total, inner_w, mp3_start, mp3_span)
            tab_visible = tab_span == 0 or (tab_start <= p.tab_sample < tab_start + tab_span)
            mp3_visible = mp3_span == 0 or (mp3_start <= p.mp3_sample < mp3_start + mp3_span)
            rect = QRect(
                x - POINT_RADIUS,
                self._y_tab - POINT_RADIUS,
                POINT_RADIUS * 2,
                POINT_RADIUS * 2,
            )
            visuals.append(
                PointVisual(
                    index=i,
                    tab_sample=p.tab_sample,
                    mp3_sample=p.mp3_sample,
                    x=x,
                    y_tab=self._y_tab,
                    y_mp3=self._y_mp3,
                    hit_rect=rect,
                    visible=bool(tab_visible and mp3_visible),
                )
            )
            mp3_xs.append(mx)
        self._visuals = visuals
        self._mp3_xs = mp3_xs
        n = len(visuals)
        if self._hover_index >= n:
            self._hover_index = -1
            self._hover_anchor = ""
        if self._drag_index >= n:
            self._drag_index = -1
            self._drag_anchor = ""
            self._dragging = False
            self._drag_moved = False

    def _reset_interaction(self) -> None:
        self._hover_index = -1
        self._hover_anchor = ""
        self._drag_index = -1
        self._drag_anchor = ""
        self._dragging = False
        self._drag_moved = False
        self.setToolTip("")

    # --- Hit-test ---

    def _hit_anchor(self, pos) -> tuple:
        """(индекс точки, якорь) под курсором; (-1, '') если ничего нет."""
        if not self._visuals:
            return -1, ""
        px = int(round(float(pos.x())))
        py = int(round(float(pos.y())))
        visuals = self._visuals
        mp3_xs = self._mp3_xs
        for i in range(len(visuals)):
            v = visuals[i]
            if not v.visible:
                continue  # C3.1: точки вне видимого окна зума не хит-тестятся
            if abs(py - v.y_tab) <= HIT_TOLERANCE and abs(px - v.x) <= HIT_TOLERANCE:
                return i, ANCHOR_TAB
            mx = mp3_xs[i] if i < len(mp3_xs) else v.x
            if abs(py - v.y_mp3) <= HIT_TOLERANCE and abs(px - mx) <= HIT_TOLERANCE:
                return i, ANCHOR_MP3
        return -1, ""

    def _hit_test(self, pos: QPoint) -> int:
        """Индекс опорной точки под курсором (с допуском HIT_TOLERANCE) или -1."""
        return self._hit_anchor(pos)[0]

    # --- Правка карты (монотонность через clamp) ---

    def _emit_map_changed(self) -> None:
        try:
            self.sync_map_changed.emit(self._sync_map)
        except Exception:
            pass

    def _add_point_at(self, x: int) -> bool:
        """Добавляет точку в позиции x (mp3 = tab_to_mp3(tab) — без излома кривой)."""
        if self._tab_total <= 0:
            return False
        inner_w = self._inner_w()
        tab_start, tab_span = self._view_bounds(self._tab_total)
        tab = self._x_to_sample(int(x), self._tab_total, inner_w, tab_start, tab_span)
        mp3 = int(self._sync_map.tab_to_mp3(tab))  # пустая карта -> identity
        if self._mp3_total > 0:
            mp3 = max(0, min(mp3, self._mp3_total - 1))
        if not self._sync_map.add_point(tab, mp3):
            return False
        self._rebuild_visuals()
        self._emit_map_changed()
        self.update()
        return True

    def _move_point(self, index: int, new_x: int) -> bool:
        """Тянет верхний (Tab) якорь: меняет tab_sample с clamp по соседям."""
        points = self._sync_map.points
        n = len(points)
        if not (0 <= index < n) or self._tab_total <= 0:
            return False
        inner_w = self._inner_w()
        tab_start, tab_span = self._view_bounds(self._tab_total)
        tab = self._x_to_sample(int(new_x), self._tab_total, inner_w, tab_start, tab_span)
        lo = points[index - 1].tab_sample + 1 if index > 0 else 0
        hi = points[index + 1].tab_sample - 1 if index + 1 < n else self._tab_total - 1
        if hi < lo:
            return False
        tab = max(lo, min(hi, tab))
        if tab == points[index].tab_sample:
            return False
        new_points = [SyncPoint(p.tab_sample, p.mp3_sample) for p in points]
        new_points[index] = SyncPoint(tab, points[index].mp3_sample)
        self._sync_map = SyncMap(points=new_points)
        self._rebuild_visuals()
        self.update()
        return True

    def _move_mp3_point(self, index: int, new_x: int) -> bool:
        """Тянет нижний (MP3) якорь: меняет mp3_sample с clamp по соседям."""
        points = self._sync_map.points
        n = len(points)
        if not (0 <= index < n) or self._mp3_total <= 0:
            return False
        inner_w = self._inner_w()
        mp3_start, mp3_span = self._mp3_view_bounds()
        mp3 = self._x_to_sample(int(new_x), self._mp3_total, inner_w, mp3_start, mp3_span)
        lo = points[index - 1].mp3_sample + 1 if index > 0 else 0
        hi = points[index + 1].mp3_sample - 1 if index + 1 < n else self._mp3_total - 1
        if hi < lo:
            return False
        mp3 = max(lo, min(hi, mp3))
        if mp3 == points[index].mp3_sample:
            return False
        new_points = [SyncPoint(p.tab_sample, p.mp3_sample) for p in points]
        new_points[index] = SyncPoint(points[index].tab_sample, mp3)
        self._sync_map = SyncMap(points=new_points)
        self._rebuild_visuals()
        self.update()
        return True

    def _remove_point(self, index: int) -> bool:
        if not self._sync_map.remove_point(int(index)):
            return False
        self._reset_interaction()
        self._rebuild_visuals()
        self._emit_map_changed()
        self.update()
        return True

    def _clear_all(self) -> None:
        self._sync_map.clear()
        self._reset_interaction()
        self._rebuild_visuals()
        self._emit_map_changed()
        self.update()

    # --- События мыши ---

    def _point(self, event) -> QPoint:
        pos = event.position()
        return QPoint(int(round(float(pos.x()))), int(round(float(pos.y()))))

    def mousePressEvent(self, event):
        if self._tab_total <= 0:
            return
        pt = self._point(event)
        if event.button() == Qt.RightButton:
            idx = self._hit_test(pt)
            if idx >= 0:
                self._remove_point(idx)
            return
        if event.button() != Qt.LeftButton:
            return

        idx, anchor = self._hit_anchor(pt)
        if idx >= 0:
            self._drag_index = idx
            self._drag_anchor = anchor
            self._dragging = True
            self._drag_moved = False
            self._hover_index = idx
            self._hover_anchor = anchor
            self._refresh_tooltip(idx)
            self.update()
            return

        # Клик по пустому месту — новая точка; её сразу можно тянуть.
        if self._add_point_at(pt.x()):
            self._drag_index = max(0, len(self._sync_map.points) - 1)
            self._drag_anchor = ANCHOR_TAB
            self._dragging = True
            self._drag_moved = False
            self._refresh_tooltip(self._drag_index)
            self.update()

    def mouseMoveEvent(self, event):
        if self._dragging and self._drag_index >= 0 and (event.buttons() & Qt.LeftButton):
            x = self._point(event).x()
            if self._drag_anchor == ANCHOR_MP3:
                if self._move_mp3_point(self._drag_index, x):
                    self._drag_moved = True
            else:
                if self._move_point(self._drag_index, x):
                    self._drag_moved = True
            # C3.4: подпись обновляется прямо во время перетаскивания
            self._refresh_tooltip(self._drag_index)
            return

        idx, anchor = self._hit_anchor(self._point(event))
        if idx != self._hover_index or anchor != self._hover_anchor:
            self._hover_index = idx
            self._hover_anchor = anchor
            self._refresh_tooltip(idx)
            try:
                self.point_hovered.emit(int(idx))
            except Exception:
                pass
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        if self._drag_index < 0:
            return
        index = int(self._drag_index)
        moved = self._drag_moved
        self._drag_index = -1
        self._drag_anchor = ""
        self._dragging = False
        self._drag_moved = False
        self._refresh_tooltip(index)
        self.update()
        if moved:
            self._emit_map_changed()
        # C3.4: точка отпущена — MainWindow может сразу проверить стык на слух
        try:
            self.point_released.emit(index)
        except Exception:
            pass

    def mouseDoubleClickEvent(self, event):
        if event.button() != Qt.LeftButton:
            return
        self._clear_all()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rebuild_visuals()

    # --- Отрисовка: только чтение кэша (ни QPen/QBrush/QColor/QRect в paintEvent) ---

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        # Две линии времени: Tab (сверху) и MP3 (снизу); C3.1 — y из кэша (масштаб по высоте)
        p.setPen(self._pen_line_tab)
        p.drawLine(self._line_x0, self._y_tab, self._line_x1, self._y_tab)
        p.setPen(self._pen_line_mp3)
        p.drawLine(self._line_x0, self._y_mp3, self._line_x1, self._y_mp3)

        visuals = self._visuals
        mp3_xs = self._mp3_xs
        hover_index = self._hover_index
        hover_anchor = self._hover_anchor
        drag_index = self._drag_index
        drag_anchor = self._drag_anchor
        r = POINT_RADIUS
        d = r * 2

        for i in range(len(visuals)):
            v = visuals[i]
            if not v.visible:
                continue  # C3.1: точки вне видимого окна зума не рисуются
            mx = mp3_xs[i] if i < len(mp3_xs) else v.x

            # Штриховая связь между якорями Tab и MP3
            p.setPen(self._pen_link_drag if i == drag_index else self._pen_link)
            p.drawLine(v.x, v.y_tab, mx, v.y_mp3)

            pen_tab = self._pen_normal
            brush_tab = self._brush_normal
            pen_mp3 = self._pen_normal
            brush_mp3 = self._brush_normal
            if i == drag_index:
                if drag_anchor == ANCHOR_MP3:
                    pen_mp3 = self._pen_drag
                    brush_mp3 = self._brush_drag
                else:
                    pen_tab = self._pen_drag
                    brush_tab = self._brush_drag
            elif i == hover_index:
                if hover_anchor == ANCHOR_MP3:
                    pen_mp3 = self._pen_hover
                    brush_mp3 = self._brush_hover
                else:
                    pen_tab = self._pen_hover
                    brush_tab = self._brush_hover

            p.setPen(pen_tab)
            p.setBrush(brush_tab)
            p.drawEllipse(v.x - r, v.y_tab - r, d, d)
            p.setPen(pen_mp3)
            p.setBrush(brush_mp3)
            p.drawEllipse(mx - r, v.y_mp3 - r, d, d)

            # Светлое ядро — читаемость на тёмном фоне
            p.setPen(Qt.NoPen)
            p.setBrush(self._brush_core)
            p.drawEllipse(v.x - 2, v.y_tab - 2, 4, 4)
            p.drawEllipse(mx - 2, v.y_mp3 - 2, 4, 4)

        p.end()
