"""C1/C3.4.1: компактные контролы привязки MP3/WAV, баланса и синхронизации.

Карточка микшера строго в 2 строки (sizeHint().height() ≈ 48–54 px), чтобы
совпадать по высоте с карточками треков и «Строя» и не перекрываться
горизонтальным скроллбаром QScrollArea микшера:
  * строка 1 — «Загрузить MP3…» + статус + корзина, под ней QProgressBar 4 px;
  * строка 2 — «Синт» / слайдер 84 px / «Ориг» + «Синхр.» + иконные кнопки
    «Авто-подгон» (target), «Сброс точек» (rotate-ccw), «Проверить стык» (play).

Все подписи и статусы берутся только из ui/i18n.py (ключи mp3_* / sync_*)
через tr(); цвета — из палитры STUDIO_QSS (#f5eee6 текст, #fca5a5 ошибка,
#10b981 акцент). Виджет не знает про Transport: он эмитит сигналы, а
MainWindow связывает их с Transport.attach_mp3 / detach_mp3 /
Mp3Mixer.set_*_gain / синхронизацией.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ui.i18n import tr
from ui.icons import icon

MP3_FILTER = "Аудио (*.mp3 *.wav *.flac *.ogg);;All files (*.*)"
DEFAULT_GAIN = 0.85

# C3.4.1: компактная вёрстка карточки MP3 (общий QSS даёт кнопкам 34 px)
COMPACT_BTN_QSS = "QPushButton { padding: 1px 6px; min-height: 0px; }"
ICON_BTN_QSS = "QPushButton { padding: 0px; min-height: 0px; }"
COMPACT_ROW_H = 24        # высота строки 1 (кнопка «Загрузить MP3…»)
ICON_BTN_W = 24           # иконные кнопки (как M/S в карточках треков)
ICON_BTN_H = 22
SLIDER_W = 84             # ширина слайдера баланса («Синт» ↔ «Ориг»)
PROGRESS_H = 4            # тонкая полоса загрузки

# Запасные тексты (если ключ i18n отсутствует) — только ru/en, без raw-ключей в UI.
_STATUS_FALLBACK = {
    "mp3_no_mp3": ("MP3 не привязан", "No MP3 attached"),
    "mp3_loading": ("Загрузка MP3…", "Loading MP3…"),
    "mp3_ready": ("MP3 готов", "MP3 ready"),
    "mp3_error": ("Ошибка MP3", "MP3 error"),
    "mp3_err_not_found": ("Файл MP3 не найден", "MP3 file not found"),
    "mp3_err_too_long": ("Файл длиннее 15 минут", "File is longer than 15 minutes"),
    "mp3_err_too_big": ("Файл слишком большой для памяти", "File is too large for memory"),
    "mp3_err_format": ("Формат не поддерживается", "Unsupported format"),
}


def _fmt_duration(seconds: float) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        total = 0
    return "{0}:{1:02d}".format(total // 60, total % 60)


class Mp3ControlsWidget(QWidget):
    """Строка «загрузить / статус / убрать» + прогресс + слайдер баланса."""

    mp3_load_requested = Signal(str)
    mp3_remove_requested = Signal()
    balance_changed = Signal(float, float)
    # C3.4: прямые действия синхронизации (без закапывания в подменю)
    sync_toggle_requested = Signal(bool)
    sync_auto_align_requested = Signal()
    sync_reset_requested = Signal()
    sync_check_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lang = "ru"
        self._status_key = "mp3_no_mp3"
        self._status_extra = ""
        self._error = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(2)

        # --- Строка 1: загрузка / статус / удаление + тонкий прогресс ---
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.btn_load = QPushButton()
        self.btn_load.setFocusPolicy(Qt.NoFocus)
        self.btn_load.setIcon(icon("upload", "#f5eee6", 14))
        self.btn_load.setStyleSheet(COMPACT_BTN_QSS)
        self.btn_load.setFixedHeight(COMPACT_ROW_H)
        self.btn_load.clicked.connect(self._on_pick_file)
        row1.addWidget(self.btn_load)

        self.lbl_status = QLabel("")
        self.lbl_status.setProperty("class", "Muted")
        self.lbl_status.setMinimumWidth(60)
        # C3.4.1: длинный текст ошибки не должен раздувать ширину карточки/микшера
        self.lbl_status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        row1.addWidget(self.lbl_status, 1)

        self.btn_remove = QPushButton()
        self.btn_remove.setFocusPolicy(Qt.NoFocus)
        self.btn_remove.setIcon(icon("trash", "#fca5a5", 14))
        self.btn_remove.setFixedSize(ICON_BTN_W, ICON_BTN_H)
        self.btn_remove.setStyleSheet(ICON_BTN_QSS)
        self.btn_remove.clicked.connect(lambda _=False: self.mp3_remove_requested.emit())
        row1.addWidget(self.btn_remove)
        root.addLayout(row1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(PROGRESS_H)
        self.progress.setVisible(False)
        root.addWidget(self.progress)

        # --- Строка 2: баланс «Синт ↔ Ориг» + компактная синхронизация ---
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        self.lbl_synth = QLabel()
        self.lbl_synth.setProperty("class", "Muted")
        row2.addWidget(self.lbl_synth)

        self.balance_slider = QSlider(Qt.Horizontal)
        self.balance_slider.setRange(0, 100)
        self.balance_slider.setValue(50)
        self.balance_slider.setFixedWidth(SLIDER_W)
        self.balance_slider.setFocusPolicy(Qt.NoFocus)
        self.balance_slider.valueChanged.connect(self._on_slider_changed)
        row2.addWidget(self.balance_slider)

        self.lbl_mp3 = QLabel()
        self.lbl_mp3.setProperty("class", "Muted")
        row2.addWidget(self.lbl_mp3)

        # C3.4: «Синхр.» + иконные кнопки (подробные подсказки — в tooltip)
        self.chk_sync = QCheckBox()
        self.chk_sync.setFocusPolicy(Qt.NoFocus)
        self.chk_sync.toggled.connect(self._on_sync_toggled)
        row2.addWidget(self.chk_sync)

        self.btn_auto_align = QPushButton()
        self.btn_auto_align.setFocusPolicy(Qt.NoFocus)
        self.btn_auto_align.setIcon(icon("target", "#10b981", 14))
        self.btn_auto_align.setFixedSize(ICON_BTN_W, ICON_BTN_H)
        self.btn_auto_align.setStyleSheet(ICON_BTN_QSS)
        self.btn_auto_align.clicked.connect(
            lambda _=False: self.sync_auto_align_requested.emit()
        )
        row2.addWidget(self.btn_auto_align)

        self.btn_reset_sync = QPushButton()
        self.btn_reset_sync.setFocusPolicy(Qt.NoFocus)
        self.btn_reset_sync.setIcon(icon("rotate-ccw", "#f5eee6", 14))
        self.btn_reset_sync.setFixedSize(ICON_BTN_W, ICON_BTN_H)
        self.btn_reset_sync.setStyleSheet(ICON_BTN_QSS)
        self.btn_reset_sync.clicked.connect(lambda _=False: self.sync_reset_requested.emit())
        row2.addWidget(self.btn_reset_sync)

        self.btn_check_junction = QPushButton()
        self.btn_check_junction.setFocusPolicy(Qt.NoFocus)
        self.btn_check_junction.setIcon(icon("play", "#10b981", 14))
        self.btn_check_junction.setFixedSize(ICON_BTN_W, ICON_BTN_H)
        self.btn_check_junction.setStyleSheet(ICON_BTN_QSS)
        self.btn_check_junction.clicked.connect(
            lambda _=False: self.sync_check_requested.emit()
        )
        row2.addWidget(self.btn_check_junction)
        row2.addStretch(1)
        root.addLayout(row2)

        self.set_language("ru")
        self.set_no_mp3()
        self.set_sync_available(False)

    # --- Локализация ---

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        val = tr(self._lang, key)
        if not val or val == key or val.startswith(key):
            return ru_fb if self._lang == "ru" else en_fb
        return val

    def set_language(self, lang: str) -> None:
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.btn_load.setText(self._tr("mp3_load_btn", "Загрузить MP3…", "Load MP3…"))
        self.btn_remove.setToolTip(self._tr("mp3_remove_btn", "Убрать MP3", "Remove MP3"))
        # C3.4.1: короткие подписи баланса («Синт» / «Ориг»), полные — в tooltip
        self.lbl_synth.setText(self._tr("mp3_synth_short", "Синт", "Synth"))
        self.lbl_mp3.setText(self._tr("mp3_orig_short", "Ориг", "Orig"))
        self.lbl_synth.setToolTip(self._tr("mp3_balance_synth", "Синтезатор", "Synth"))
        self.lbl_mp3.setToolTip(self._tr("mp3_balance_mp3", "Оригинал", "Original"))
        self.balance_slider.setToolTip(
            self._tr("mp3_menu_title", "MP3 / оригинал", "MP3 / original")
        )
        # C3.4.1: «Синхр.» + иконные кнопки с подробными tooltip
        self.chk_sync.setText(self._tr("mp3_sync_short", "Синхр.", "Sync"))
        self.chk_sync.setToolTip(
            self._tr(
                "sync_menu_toggle",
                "Редактировать точки синхронизации",
                "Edit sync points",
            )
        )
        auto_name = self._tr("mp3_auto_fit_btn", "Авто-подгон", "Auto-fit")
        auto_hint = self._tr(
            "sync_auto_offset_hint",
            "Найти сдвиг по пикам атак (±15 с)",
            "Align by attack peaks (±15 s)",
        )
        self.btn_auto_align.setText("")
        self.btn_auto_align.setToolTip(f"{auto_name}: {auto_hint}")
        reset_name = self._tr("mp3_sync_reset_btn", "Сброс точек", "Reset points")
        reset_hint = self._tr(
            "sync_menu_reset",
            "Сбросить точки синхронизации",
            "Reset sync points",
        )
        self.btn_reset_sync.setText("")
        self.btn_reset_sync.setToolTip(f"{reset_name}: {reset_hint}")
        check_name = self._tr("mp3_check_junction_btn", "Проверить стык", "Check junction")
        check_hint = self._tr(
            "mp3_check_junction_hint",
            "Запустить воспроизведение с опорной точки",
            "Play from the selected sync point",
        )
        self.btn_check_junction.setText("")
        self.btn_check_junction.setToolTip(f"{check_name}: {check_hint}")
        self._refresh_status()

    # --- C3.4: прямые кнопки синхронизации MP3 ---

    def is_sync_checked(self) -> bool:
        """True, если включён флажок «Синхронизация»."""
        return bool(self.chk_sync.isChecked())

    def set_sync_checked(self, checked: bool) -> None:
        """Программная установка флажка «Синхронизация» без эмита сигнала."""
        value = bool(checked)
        if bool(self.chk_sync.isChecked()) == value:
            return
        self.chk_sync.blockSignals(True)
        try:
            self.chk_sync.setChecked(value)
        finally:
            self.chk_sync.blockSignals(False)

    def set_sync_available(self, available: bool) -> None:
        """Кнопки действий синхронизации доступны только при привязанном MP3."""
        enabled = bool(available)
        self.btn_auto_align.setEnabled(enabled)
        self.btn_reset_sync.setEnabled(enabled)
        self.btn_check_junction.setEnabled(enabled)

    def _on_sync_toggled(self, checked: bool) -> None:
        self.sync_toggle_requested.emit(bool(checked))

    # --- Статус ---

    def _refresh_status(self) -> None:
        ru, en = _STATUS_FALLBACK.get(self._status_key, ("", ""))
        text = self._tr(self._status_key, ru, en)
        if self._status_extra:
            text = "{0} · {1}".format(text, self._status_extra)
        self.lbl_status.setText(text)
        self.lbl_status.setToolTip(text)
        self.lbl_status.setStyleSheet("color: #fca5a5;" if self._error else "")

    def set_loading(self, progress: float) -> None:
        try:
            pct = int(round(max(0.0, min(1.0, float(progress))) * 100))
        except (TypeError, ValueError):
            pct = 0
        self.progress.setVisible(True)
        self.progress.setValue(pct)
        self._status_key = "mp3_loading"
        self._status_extra = "{0}%".format(pct)
        self._error = False
        self._refresh_status()

    def set_ready(self, duration_sec: float) -> None:
        self.progress.setVisible(False)
        self._status_key = "mp3_ready"
        self._status_extra = _fmt_duration(duration_sec)
        self._error = False
        self._refresh_status()

    def set_error(self, message: str) -> None:
        self.progress.setVisible(False)
        msg = str(message or "").strip()
        if msg in _STATUS_FALLBACK:
            self._status_key = msg
            self._status_extra = ""
        else:
            self._status_key = "mp3_error"
            self._status_extra = msg
        self._error = True
        self._refresh_status()

    def set_no_mp3(self) -> None:
        self.progress.setVisible(False)
        self._status_key = "mp3_no_mp3"
        self._status_extra = ""
        self._error = False
        self._refresh_status()

    # --- Баланс ---

    def balance(self) -> tuple[float, float]:
        """(synth_gain, mp3_gain) по положению слайдера 0..100 (50 = равный баланс)."""
        t = self.balance_slider.value() / 100.0
        return DEFAULT_GAIN * (1.0 - t * 0.5), DEFAULT_GAIN * (0.5 + t * 0.5)

    def set_balance_value(self, value: int) -> None:
        """Программная установка слайдера без эмита balance_changed."""
        self.balance_slider.blockSignals(True)
        try:
            self.balance_slider.setValue(int(max(0, min(100, int(value)))))
        except (TypeError, ValueError):
            pass
        self.balance_slider.blockSignals(False)

    def _on_slider_changed(self, _value: int) -> None:
        synth_gain, mp3_gain = self.balance()
        self.balance_changed.emit(float(synth_gain), float(mp3_gain))

    # --- Выбор файла ---

    def _on_pick_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._tr("mp3_load_btn", "Загрузить MP3…", "Load MP3…"),
            "",
            MP3_FILTER,
        )
        if path:
            self.mp3_load_requested.emit(str(path))
