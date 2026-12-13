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
    QPushButton,
    QVBoxLayout,
)

from storage.app_storage import AppStorage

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
    """Окно настроек аудиовыхода (Р-5) и слота пользовательского банка .sf2 (Р-9)."""

    def __init__(self, storage: AppStorage, current_cfg: dict, parent=None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.current_cfg = dict(current_cfg)
        self.selected_device: tuple[str, str, int] | None = None
        self.installed_bank_path: str | None = None

        self.setWindowTitle("Настройки звука и банка инструментов")
        self.setMinimumWidth(520)
        if parent is not None:
            self.setStyleSheet(parent.styleSheet())

        self._build_ui()
    def _build_ui(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)

        # Секция 1: Аудиовыход (Р-5)
        card_audio = QFrame()
        card_audio.setProperty("class", "Card")
        al = QVBoxLayout(card_audio)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        hdr_a = QLabel("🔊 Аудиоустройство вывода (Windows WASAPI)")
        hdr_a.setFont(QFont("Segoe UI", 11, QFont.Bold))
        al.addWidget(hdr_a)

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
        hint_a = QLabel(f"Размер буфера: {bs} сэмплов · Рекомендуется WASAPI для минимальной задержки без щелчков.")
        hint_a.setProperty("class", "Muted")
        hint_a.setWordWrap(True)
        al.addWidget(hint_a)
        lay.addWidget(card_audio)

        # Секция 2: Свой банк .sf2 (Р-9)
        card_bank = QFrame()
        card_bank.setProperty("class", "Card")
        bl = QVBoxLayout(card_bank)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(8)

        hdr_b = QLabel("🎹 Пользовательский SoundFont-банк (.sf2)")
        hdr_b.setFont(QFont("Segoe UI", 11, QFont.Bold))
        bl.addWidget(hdr_b)

        has_sf2 = self.storage.get_active_user_bank() is not None
        status_txt = "Активен: storage/user_bank.sf2" if has_sf2 else "Не загружен (используется встроенный синтез)"
        self.bank_status_lbl = QLabel(status_txt)
        self.bank_status_lbl.setProperty("class", "Accent" if has_sf2 else "Muted")
        bl.addWidget(self.bank_status_lbl)

        # Обязательное предупреждение Р-9 идёт ДО кнопки "Добавить"
        warn_lbl = QLabel(
            "Этот банк добавлен вами, не входит в программу. Вы отвечаете за его лицензию "
            "и использование. Программа не проверяет и не ограничивает его содержимое. "
            "Коммерческое использование — только под вашу ответственность."
        )
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet("color: #cbd5e1; background-color: #0f172a; padding: 10px; border-radius: 7px;")
        bl.addWidget(warn_lbl)

        btn_add_bank = QPushButton("Добавить свой банк (.sf2)…")
        btn_add_bank.setObjectName("BtnPrimary")
        btn_add_bank.clicked.connect(self._on_pick_bank)
        bl.addWidget(btn_add_bank, 0, Qt.AlignLeft)
        lay.addWidget(card_bank)

        # Кнопки сохранения / закрытия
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
        installed = self.storage.install_user_bank(path)
        self.installed_bank_path = installed
        self.bank_status_lbl.setText("Подключён на текущую сессию: storage/user_bank.sf2")
        self.bank_status_lbl.setProperty("class", "Accent")

    def _on_apply(self) -> None:
        self.selected_device = self.out_combo.currentData()
        self.accept()
