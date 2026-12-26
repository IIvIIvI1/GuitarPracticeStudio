"""C3.1: компактная панель горизонтального зума мини-карты (1x / 2x / 4x).

Показывается рядом с MinimapWidget только в режиме редактирования опорных
точек синхронизации. Кнопки — checkable (Qt.NoFocus), двойной клик по панели
возвращает масштаб 1x (линейка зума). Сигнал zoom_changed(int) связывает
MainWindow с MinimapWidget.set_zoom.

Все подписи — только через ключи ui/i18n.py (sync_zoom_label, sync_zoom_hint).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget

from ui.i18n import tr

ZOOM_LEVELS = (1, 2, 4)


class MinimapZoomBar(QWidget):
    """Вертикальная линейка масштаба «1x / 2x / 4x» рядом с мини-картой."""

    zoom_changed = Signal(int)

    ZOOM_LEVELS = ZOOM_LEVELS

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lang = "ru"
        self._zoom = 1
        self.setFixedWidth(52)
        self.setCursor(Qt.PointingHandCursor)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)

        self.lbl_title = QLabel("")
        self.lbl_title.setProperty("class", "Muted")
        self.lbl_title.setAlignment(Qt.AlignCenter)
        root.addWidget(self.lbl_title)

        self._buttons: dict[int, QPushButton] = {}
        for level in ZOOM_LEVELS:
            btn = QPushButton(f"{level}x")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.NoFocus)
            btn.setFixedHeight(24)
            btn.clicked.connect(lambda _checked=False, lv=level: self._on_click(lv))
            root.addWidget(btn)
            self._buttons[level] = btn
        root.addStretch(1)

        self.set_zoom(1)
        self.set_language("ru")

    # --- Локализация ---

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        val = tr(self._lang, key)
        if not val or val == key or val.startswith(key):
            return ru_fb if self._lang == "ru" else en_fb
        return val

    def set_language(self, lang: str) -> None:
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.lbl_title.setText(self._tr("sync_zoom_label", "Зум", "Zoom"))
        tip = self._tr(
            "sync_zoom_hint",
            "Масштаб: 1x / 2x / 4x · колесо — прокрутка · 2×ЛКМ — 1x",
            "Zoom: 1x / 2x / 4x · wheel — scroll · double-click — 1x",
        )
        self.setToolTip(tip)
        for btn in self._buttons.values():
            btn.setToolTip(tip)

    # --- Значение ---

    def zoom(self) -> int:
        return int(self._zoom)

    def set_zoom(self, level: int) -> None:
        """Программная установка кнопок без эмита zoom_changed."""
        try:
            lvl = int(level)
        except (TypeError, ValueError):
            lvl = 1
        if lvl not in ZOOM_LEVELS:
            lvl = min(ZOOM_LEVELS, key=lambda z: abs(z - lvl))
        self._zoom = lvl
        for lv, btn in self._buttons.items():
            btn.blockSignals(True)
            try:
                btn.setChecked(lv == lvl)
            finally:
                btn.blockSignals(False)

    def _on_click(self, level: int) -> None:
        if level == self._zoom:
            # Повторный клик по активной кнопке — оставляем её нажатой, сигнал не шлём.
            self.set_zoom(level)
            return
        self.set_zoom(level)
        self.zoom_changed.emit(int(level))

    def mouseDoubleClickEvent(self, event):
        """Двойной клик по линейке зума — возврат в 1x."""
        if event.button() == Qt.LeftButton:
            self.set_zoom(1)
            self.zoom_changed.emit(1)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)
