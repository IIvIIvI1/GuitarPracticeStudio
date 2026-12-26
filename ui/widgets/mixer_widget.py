from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.models import Track
from ui.widgets.mp3_controls_widget import Mp3ControlsWidget
from ui.widgets.pitch_control_widget import PitchControlWidget


class MixerWidget(QScrollArea):
    """Компактный микшер дорожек с мгновенным Mute / Solo / Громкостью."""

    channelChanged = Signal(int, float, bool, bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        # C3.4.1: 84 px — с горизонтальным скроллбаром (8 px QSS) остаётся 76 px,
        # чего хватает на 2-строчную карточку MP3 (≈ 54 px + поля) без обрезки
        self.setFixedHeight(84)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        self._container = QWidget()
        self._layout = QHBoxLayout(self._container)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)
        self._layout.addStretch(1)
        self.setWidget(self._container)

        self._solo_idx: int | None = None
        self._solo_btns: dict[int, QPushButton] = {}
        self._track_cards: list[QFrame] = []

        # C1: карточка MP3/оригинал живёт слева и НЕ пересоздаётся в set_tracks()
        self._mp3_card = QFrame()
        self._mp3_card.setProperty("class", "DockCard")
        # C3.4.1: широкая карточка 400 px — 2 компактные строки без переносов
        self._mp3_card.setFixedWidth(400)
        ml = QVBoxLayout(self._mp3_card)
        ml.setContentsMargins(8, 5, 8, 5)
        ml.setSpacing(2)
        self.mp3_panel = Mp3ControlsWidget(self._mp3_card)
        ml.addWidget(self.mp3_panel)
        self._layout.insertWidget(0, self._mp3_card)

        # C3: карточка транспонирования ±6 полутонов (тоже не пересоздаётся в set_tracks)
        self._pitch_card = QFrame()
        self._pitch_card.setProperty("class", "DockCard")
        self._pitch_card.setFixedWidth(190)
        pl = QVBoxLayout(self._pitch_card)
        pl.setContentsMargins(8, 5, 8, 5)
        pl.setSpacing(2)
        self.pitch_panel = PitchControlWidget(self._pitch_card)
        pl.addWidget(self.pitch_panel)
        self._layout.insertWidget(0, self._pitch_card)

    def set_tracks(self, tracks: list[Track]) -> None:
        # Удаляем только карточки дорожек (карточка MP3 остаётся на месте)
        for card in self._track_cards:
            self._layout.removeWidget(card)
            card.deleteLater()
        self._track_cards.clear()
        self._solo_idx = None
        self._solo_btns.clear()

        for tr in tracks:
            card = QFrame()
            card.setProperty("class", "DockCard")
            card.setFixedWidth(185)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(8, 5, 8, 5)
            cl.setSpacing(4)

            top = QHBoxLayout()
            top.setSpacing(4)
            name = tr.name if len(tr.name) <= 14 else (tr.name[:12] + "…")
            lbl = QLabel(f"{tr.index + 1}. {name}")
            lbl.setStyleSheet("font-size: 12px; font-weight: bold;")
            top.addWidget(lbl, 1)

            btn_m = QPushButton("M")
            btn_m.setCheckable(True)
            btn_m.setChecked(tr.is_muted)
            btn_m.setFixedSize(24, 22)
            btn_m.setFocusPolicy(Qt.NoFocus)
            btn_m.setToolTip("Mute")
            btn_m.setStyleSheet(
                "QPushButton { padding: 0px; min-height: 0px; }"
                "QPushButton:checked { background-color: #b91c1c; border-color: #dc2626; }"
            )

            btn_s = QPushButton("S")
            btn_s.setCheckable(True)
            btn_s.setFixedSize(24, 22)
            btn_s.setFocusPolicy(Qt.NoFocus)
            btn_s.setToolTip("Solo")
            btn_s.setStyleSheet(
                "QPushButton { padding: 0px; min-height: 0px; }"
                "QPushButton:checked { background-color: #b45309; border-color: #f59e0b; }"
            )
            self._solo_btns[tr.index] = btn_s

            top.addWidget(btn_m)
            top.addWidget(btn_s)
            cl.addLayout(top)

            sld = QSlider(Qt.Horizontal)
            sld.setRange(0, 120)
            sld.setValue(int(round(tr.volume * 100)))
            sld.setFocusPolicy(Qt.NoFocus)
            cl.addWidget(sld)

            idx = tr.index
            btn_m.toggled.connect(lambda _c, i=idx, s=sld, m=btn_m, sb=btn_s: self._emit(i, s, m, sb))
            btn_s.toggled.connect(lambda c, i=idx, s=sld, m=btn_m, sb=btn_s: self._on_solo(c, i, s, m, sb))
            sld.valueChanged.connect(lambda _v, i=idx, s=sld, m=btn_m, sb=btn_s: self._emit(i, s, m, sb))

            self._layout.insertWidget(self._layout.count() - 1, card)
            self._track_cards.append(card)

    def _on_solo(self, checked: bool, idx: int, sld: QSlider, btn_m: QPushButton, btn_s: QPushButton) -> None:
        if checked:
            for other_i, other_btn in self._solo_btns.items():
                if other_i != idx and other_btn.isChecked():
                    other_btn.blockSignals(True)
                    other_btn.setChecked(False)
                    other_btn.blockSignals(False)
        self._emit(idx, sld, btn_m, btn_s)

    def _emit(self, idx: int, sld: QSlider, btn_m: QPushButton, btn_s: QPushButton) -> None:
        self.channelChanged.emit(idx, sld.value() / 100.0, btn_m.isChecked(), btn_s.isChecked())