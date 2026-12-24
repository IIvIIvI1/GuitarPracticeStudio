from __future__ import annotations

import sounddevice as sd
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from storage.app_storage import AppStorage
from ui.icons import icon


def list_audio_outputs() -> list[tuple[str, str, int]]:
    """Возвращает [(device_name, hostapi, default_sr)] с приоритетом Windows WASAPI."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    wasapi, others = [], []
    for dev in devices:
        if dev.get("max_output_channels", 0) < 2:
            continue
        api_idx = dev.get("hostapi")
        api_name = hostapis[api_idx]["name"] if api_idx is not None else ""
        if "WDM-KS" in api_name:
            continue
        item = (dev["name"], api_name, int(dev.get("default_samplerate", 48000)))
        if "WASAPI" in api_name:
            wasapi.append(item)
        else:
            others.append(item)
    return wasapi + others


class SettingsDialog(QDialog):
    """Окно настроек аудиовыхода и слота пользовательского банка .sf2."""

    def __init__(self, storage: AppStorage, current_cfg: dict, parent=None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.current_cfg = dict(current_cfg)
        self.selected_device: tuple[str, str, int] | None = None
        self.installed_bank_path: str | None = None

        self.setWindowTitle("Настройки звука и банка инструментов")
        self.setMinimumWidth(560)
        if parent is not None:
            self.setStyleSheet(parent.styleSheet())

        self._build_ui()

    @staticmethod
    def _repolish(widget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _section_header(self, icon_name: str, text: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icon(icon_name, "#10b981", 18).pixmap(18, 18))
        row.addWidget(ic)
        lbl = QLabel(text)
        lbl.setFont(QFont("Segoe UI", 11, QFont.Bold))
        row.addWidget(lbl, 1)
        return row

    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)

        # Секция 1: Аудиовыход
        card_audio = QFrame()
        card_audio.setProperty("class", "Card")
        al = QVBoxLayout(card_audio)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        al.addLayout(self._section_header("volume", "Аудиоустройство вывода (Windows WASAPI)"))

        self.out_combo = QComboBox()
        saved_name = self.current_cfg.get("device_name", "")
        saved_api = self.current_cfg.get("hostapi", "Windows WASAPI")
        sel_idx = 0

        for i, (d_name, api_name, sr) in enumerate(list_audio_outputs()):
            self.out_combo.addItem(f"{d_name}  [{api_name} · {sr} Гц]", (d_name, api_name, sr))
            if d_name == saved_name and api_name == saved_api:
                sel_idx = i
        if self.out_combo.count() > 0:
            self.out_combo.setCurrentIndex(sel_idx)
        al.addWidget(self.out_combo)

        bs = self.current_cfg.get("blocksize", 256)
        hint_a = QLabel(
            f"Размер буфера: {bs} сэмплов · Рекомендуется WASAPI для минимальной задержки без щелчков."
        )
        hint_a.setProperty("class", "Muted")
        hint_a.setWordWrap(True)
        al.addWidget(hint_a)
        lay.addWidget(card_audio)

        # Секция 2: свой банк .sf2
        card_bank = QFrame()
        card_bank.setProperty("class", "Card")
        bl = QVBoxLayout(card_bank)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(8)

        bl.addLayout(self._section_header("music", "Пользовательский SoundFont-банк (.sf2)"))

        has_sf2 = self.storage.get_active_user_bank() is not None
        status_txt = "Активен: storage/user_bank.sf2" if has_sf2 else "Не загружен (используется встроенный синтез)"
        self.bank_status_lbl = QLabel(status_txt)
        self.bank_status_lbl.setProperty("class", "Accent" if has_sf2 else "Muted")
        bl.addWidget(self.bank_status_lbl)

        warn_lbl = QLabel(
            "Этот банк добавлен вами, не входит в программу. Вы отвечаете за его лицензию "
            "и использование. Программа не проверяет и не ограничивает его содержимое. "
            "Коммерческое использование — только под вашу ответственность."
        )
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet(
            "color: #d8cfc4;"
            " background-color: #1f1915;"
            " border: 1px solid #2f261f;"
            " border-radius: 7px;"
            " padding: 10px;"
        )
        bl.addWidget(warn_lbl)

        btn_add_bank = QPushButton("Добавить свой банк (.sf2)…")
        btn_add_bank.setObjectName("BtnPrimary")
        btn_add_bank.clicked.connect(self._on_pick_bank)
        bl.addWidget(btn_add_bank, 0, Qt.AlignLeft)
        lay.addWidget(card_bank)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Применить")
        btn_ok.setObjectName("BtnPlay")
        btn_ok.clicked.connect(self._on_apply)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_ok)
        lay.addLayout(bottom)

    def _on_pick_bank(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл SoundFont (.sf2)", "", "SoundFont (*.sf2)")
        if not path:
            return
        try:
            installed = self.storage.install_user_bank(path)
        except Exception as exc:
            QMessageBox.warning(self, "SoundFont", str(exc))
            return
        self.installed_bank_path = installed
        self.bank_status_lbl.setText("Подключён на текущую сессию: storage/user_bank.sf2")
        self.bank_status_lbl.setProperty("class", "Accent")
        self._repolish(self.bank_status_lbl)

    def _on_apply(self) -> None:
        self.selected_device = self.out_combo.currentData()
        self.accept()