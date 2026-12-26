"""C3: компактный контрол транспонирования (-6..+6 полутонов) + сброс в 0.

Все подписи берутся только из ui/i18n.py (ключи pitch_*) через tr();
цвета — палитра STUDIO_QSS (текст #f5eee6, приглушённые подписи class="Muted").
Виджет не знает про Transport: он эмитит pitch_changed(int), а MainWindow
связывает сигнал с Transport.set_pitch.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSpinBox,
    QWidget,
)

from ui.i18n import tr
from ui.icons import icon

MIN_SEMITONES = -6
MAX_SEMITONES = 6


class PitchControlWidget(QWidget):
    """Строка «Строй [ -6 .. +6 ] [0]» для панели микшера."""

    pitch_changed = Signal(int)

    MIN_SEMITONES = MIN_SEMITONES
    MAX_SEMITONES = MAX_SEMITONES

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lang = "ru"

        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self.lbl_title = QLabel("")
        self.lbl_title.setProperty("class", "Muted")
        root.addWidget(self.lbl_title)

        self.spin = QSpinBox()
        self.spin.setRange(MIN_SEMITONES, MAX_SEMITONES)
        self.spin.setValue(0)
        self.spin.setFixedWidth(64)
        self.spin.setFocusPolicy(Qt.NoFocus)
        self.spin.setAlignment(Qt.AlignCenter)
        self.spin.valueChanged.connect(self._on_value_changed)
        root.addWidget(self.spin)

        self.btn_reset = QPushButton("0")
        self.btn_reset.setFocusPolicy(Qt.NoFocus)
        self.btn_reset.setFixedSize(24, 22)
        self.btn_reset.setIcon(icon("rotate-ccw", "#f5eee6", 13))
        self.btn_reset.clicked.connect(self._on_reset)
        root.addWidget(self.btn_reset)

        self.set_language("ru")

    # --- Локализация ---

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        val = tr(self._lang, key)
        if not val or val == key or val.startswith(key):
            return ru_fb if self._lang == "ru" else en_fb
        return val

    def set_language(self, lang: str) -> None:
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.lbl_title.setText(self._tr("pitch_label", "Строй", "Transpose"))
        self.spin.setSuffix(self._tr("pitch_suffix", " ст", " st"))
        tooltip = self._tr(
            "pitch_tooltip",
            "Транспонирование ±6 полутонов (только звук, табы не меняются)",
            "Transpose ±6 semitones (audio only, tabs stay unchanged)",
        )
        self.spin.setToolTip(tooltip)
        self.btn_reset.setToolTip(self._tr("pitch_reset_btn", "Сброс", "Reset"))

    # --- Значение ---

    def pitch(self) -> int:
        return int(self.spin.value())

    def set_pitch(self, semitones: int) -> None:
        """Программная установка без эмита pitch_changed (blockSignals)."""
        try:
            value = int(round(float(semitones)))
        except (TypeError, ValueError):
            value = 0
        value = max(MIN_SEMITONES, min(MAX_SEMITONES, value))
        self.spin.blockSignals(True)
        try:
            self.spin.setValue(value)
        finally:
            self.spin.blockSignals(False)

    def _on_value_changed(self, value: int) -> None:
        self.pitch_changed.emit(int(value))

    def _on_reset(self) -> None:
        # setValue(0) сам вызовет _on_value_changed -> pitch_changed(0)
        if self.spin.value() != 0:
            self.spin.setValue(0)
