from __future__ import annotations

import os
import time
from PySide6.QtCore import QEvent, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QActionGroup, QDesktopServices, QFont
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QSlider,
    QSplitter,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from core.audio_out import AudioOut
from core.builtin_demos import DEMO_CATALOG, create_builtin_demo_handle
from core.count_in import clamp_count_in_bars, pulse_glyph
from core.gp_importer import LazySongHandle, open_gp_file
from core.models import Exercise, LoopRegion
from core.peak_envelope import DEFAULT_HOP, tab_onsets_from_segments
from core.perf_meter import PerfMeter
from core.sync_map import SyncMap
from core.synth_engine import SynthEngine
from core.tab_edits import TabEdit, TabEditStore, compute_file_sha256
from core.transport import Transport
from storage.app_storage import AppStorage
from storage.exercise_store import ExerciseStore, compute_file_sha256 as _sha256_file
from ui.i18n import load_lang, save_lang, tr
from ui.icons import ensure_icon_files, icon
from ui.settings_dialog import SettingsDialog
from ui.song_adapter import sample_to_segment_and_beat, sections_to_minimap, track_to_view_segments
from ui.widgets.fretboard_widget import FretboardWidget
from ui.widgets.minimap_widget import MinimapWidget
from ui.widgets.minimap_zoom_bar import MinimapZoomBar
from ui.widgets.mixer_widget import MixerWidget
from ui.widgets.mp3_controls_widget import MP3_FILTER
from ui.widgets.scroll_track_widget import ScrollTrackWidget

SUPPORTED_FILTER = "Guitar Pro (*.gp3 *.gp4 *.gp5 *.gpx *.gp *.gtp);;All files (*.*)"
# C3.3: порог совпадения пиков, ниже которого показываем предупреждение
AUTO_OFFSET_LOW_SCORE = 0.30

STUDIO_QSS = """
/* ===== Тёплая тёмная база (вдохновлено палисандром и тёплым светом) ===== */
QMainWindow, QWidget#Root {
    background-color: #12100e;
    color: #f5eee6;
    font-family: 'Segoe UI', 'Inter', sans-serif;
    font-size: 13px;
}
QFrame.Card {
    background-color: #1a1613;
    border: 1px solid #2a231e;
    border-radius: 10px;
}
QFrame.DockCard {
    background-color: #151210;
    border: 1px solid #241e1a;
    border-radius: 8px;
}
QFrame.WarnBanner {
    background-color: #3a2010;
    border: 1px solid #b45309;
    border-radius: 8px;
}
/* C3.1: крупный баннер режима синхронизации над мини-картой */
QFrame.SyncBanner {
    background-color: #1a1613;
    border: 1px solid #10b981;
    border-radius: 8px;
}
QLabel.SyncBannerText {
    color: #f5eee6;
    font-size: 13px;
    font-weight: 600;
}
QLabel { color: #f5eee6; }
QLabel.Muted { color: #9c9186; font-size: 11px; }
QLabel.SectionHdr {
    color: #7a6f65;
    font-size: 10px;
    font-weight: bold;
    letter-spacing: 0.8px;
}
QLabel.Accent { color: #10b981; font-weight: 600; }

/* ===== Кнопки ===== */
QPushButton {
    background-color: #211c18;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 500;
    min-height: 20px;
}
QPushButton:hover {
    background-color: #2b241f;
    border-color: #463c34;
}
QPushButton:pressed {
    background-color: #191512;
}
QPushButton:disabled {
    color: #574e46;
    background-color: #171411;
    border-color: #241e1a;
}
QPushButton#BtnPrimary {
    background-color: #059669;
    border-color: #10b981;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#BtnPrimary:hover {
    background-color: #10b981;
}
QPushButton#BtnResume {
    background-color: #0d2a1c;
    border-color: #065f46;
    color: #a7f3d0;
    font-weight: 600;
}
QPushButton#BtnResume:hover {
    background-color: #14532d;
    border-color: #10b981;
}
QPushButton#BtnGuitarMode:checked {
    background-color: #4c1d95;
    border-color: #7c3aed;
    color: #ede9fe;
    font-weight: 600;
}
QPushButton#BtnPlay {
    background-color: #10b981;
    border-color: #059669;
    color: #041f14;
    font-size: 14px;
    font-weight: 700;
    padding: 8px 20px;
    border-radius: 8px;
}
QPushButton#BtnPlay:hover {
    background-color: #34d399;
}
QPushButton#BtnStop {
    background-color: #dc2626;
    border-color: #ef4444;
    color: #ffffff;
    font-size: 14px;
    font-weight: 700;
    padding: 8px 20px;
    border-radius: 8px;
}
QPushButton#BtnStop:hover {
    background-color: #ef4444;
}

/* Активная петля A/B */
QPushButton[loopActive="true"] {
    background-color: #064e3b;
    border-color: #10b981;
    color: #a7f3d0;
    font-weight: 700;
}

/* Компактная кнопка меню ⋯ */
QPushButton#BtnMenu {
    background-color: transparent;
    border: 1px solid transparent;
    padding: 5px 9px;
    font-size: 16px;
    font-weight: 700;
}
QPushButton#BtnMenu:hover {
    background-color: #2b241f;
    border-color: #3f352e;
}

/* ===== QComboBox ===== */
QComboBox {
    background-color: #151210;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 7px;
    padding: 5px 24px 5px 10px;
    min-height: 22px;
}
QComboBox:hover {
    border-color: #463c34;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox QAbstractItemView {
    background-color: #1a1613;
    color: #f5eee6;
    border: 1px solid #342c26;
    selection-background-color: #2b241f;
    selection-color: #ffffff;
    border-radius: 6px;
    padding: 4px;
}

/* ===== QMenu ===== */
QMenu {
    background-color: #1a1613;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 8px;
    padding: 6px;
}
QMenu::item {
    padding: 6px 20px 6px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #2b241f;
}
QMenu::separator {
    height: 1px;
    background-color: #2a231e;
    margin: 4px 8px;
}

/* ===== QSlider ===== */
QSlider::groove:horizontal {
    height: 4px;
    background-color: #2a231e;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background-color: #10b981;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    border: 1px solid #059669;
}
QSlider::handle:horizontal:hover {
    background-color: #34d399;
}
QSlider::sub-page:horizontal {
    background-color: #10b981;
    border-radius: 2px;
}

/* ===== QSplitter ===== */
QSplitter::handle {
    background-color: #241e1a;
    height: 3px;
}
QSplitter::handle:hover {
    background-color: #3b312b;
}

/* ===== QScrollBar ===== */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #3b312b;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #4e423a;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background: #3b312b;
    border-radius: 4px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover {
    background: #4e423a;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
}

/* ===== QToolTip ===== */
QToolTip {
    background-color: #241e1a;
    color: #f5eee6;
    border: 1px solid #3f352e;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 12px;
}

/* ===== Разделители и пилюля зума ===== */
QFrame.VSep {
    background-color: #2a231e;
    max-width: 1px;
    min-width: 1px;
    border: none;
}
QFrame#ZoomGroup {
    background-color: #151210;
    border: 1px solid #342c26;
    border-radius: 7px;
}
QFrame#ZoomGroup QPushButton {
    border: none;
    background: transparent;
    padding: 4px;
    min-height: 22px;
    min-width: 26px;
}
QFrame#ZoomGroup QPushButton:hover {
    background-color: #2b241f;
    border-radius: 5px;
}
QFrame#ZoomGroup QPushButton:pressed {
    background-color: #191512;
}

/* ===== Статус-бар ===== */
QStatusBar {
    background-color: #151210;
    color: #9c9186;
    border-top: 1px solid #241e1a;
    font-size: 11px;
}
QStatusBar::item {
    border: none;
}
"""


def reset_loop_bounds(measure_count: int) -> tuple[int, int]:
    """B5.2.1: безопасный диапазон петли A-B для новой песни.

    Индексы тактов считаются с нуля: для песни из N тактов это весь диапазон
    0 .. N-1 (в интерфейсе показывается как «Такты 1-N»).
    """
    total = max(1, int(measure_count or 0))
    return 0, total - 1


class MainWindow(QMainWindow):
    def __init__(self, storage: AppStorage) -> None:
        super().__init__()
        self.storage = storage
        self.ex_store = ExerciseStore(storage.storage_dir)
        self.tab_edit_store = TabEditStore(storage.storage_dir)
        self._current_tab_sha256: str = ""
        self.current_exercise: Exercise | None = None
        self.current_tab_path: str = ""
        self.listen_play_mode: bool = False
        self.guitar_mode: bool = False
        self._last_listen_play_pass: int = -1
        self.lang = load_lang(self.storage.storage_dir)
        self.sync_offset_ms: int = int(self.storage.load_sync_offset_ms())
        # C1: сдвиг привязки MP3/WAV (живёт в Mp3Binding → storage/tab_mp3.json)
        self.mp3_offset_ms: int = 0
        # C2: режим редактирования опорных точек синхронизации (сессионный флаг)
        self.sync_edit_mode: bool = False
        # C3.4: последняя отпущенная точка синхронизации (для «Проверить стык»)
        self._last_sync_point_index: int = -1
        # C3: транспонирование ±6 полутонов (только звук, Song и табы не меняются)
        self.pitch_semitones: int = 0

        ensure_icon_files()

        self.setWindowTitle("Guitar Practice Studio")
        self.resize(1440, 860)
        self.setMinimumSize(1120, 720)
        self.setStyleSheet(STUDIO_QSS)

        self.audio_cfg = self.storage.load_audio_settings()
        self.audio_out = AudioOut(
            device_name=self.audio_cfg["device_name"],
            blocksize=max(1024, int(self.audio_cfg["blocksize"])),
            hostapi=self.audio_cfg["hostapi"],
        )

        self.synth = SynthEngine(user_bank_path=self.storage.get_active_user_bank())
        self.song_handle: LazySongHandle | None = None
        self.transport: Transport | None = None

        self.active_track_idx: int = 0
        self.active_track_b_idx: int | None = None

        self.segments: list[dict] = []
        self.beat_offsets: list[float] = []
        self.sample_starts: list[int] = []
        self.total_beats: float = 0.0
        self.current_seg_idx: int = 0

        self.segments_b: list[dict] = []
        self.beat_offsets_b: list[float] = []
        self.sample_starts_b: list[int] = []
        self.current_seg_b_idx: int = 0

        self.song_bpm: int = 120
        self.reference_bpm: int = 120
        self.target_bpm: int = 120
        self.track_mix_mode: int = 0
        self.metro_mode_idx: int = 0
        self.metro_vol_val: int = 70
        self.preroll_enabled: bool = True
        self.zoom_pct: int = 100
        self.loop_active: bool = False
        self.loop_m_start: int = 0
        self.loop_m_end: int = 3
        self.lead_in_bars: int = 0

        # B5.4: отсчёт (Count-in) и умный разгон петли — дефолт 1 такт, клики, 1-й круг
        ci_cfg = self.storage.load_count_in_settings()
        self.count_in_bars: int = int(ci_cfg["count_in_bars"])
        self.count_in_mode: str = str(ci_cfg["count_in_mode"])
        self.count_in_loop_mode: str = str(ci_cfg["count_in_loop_mode"])
        self.lead_in_bars = self.count_in_bars  # legacy-зеркало для Exercise.lead_in_bars
        self.preroll_enabled = self.count_in_bars > 0 and self.count_in_loop_mode != "off"

        self._step_mode_active: bool = False
        self._pending_play: bool = False
        self._play_ui_active: bool = False
        self._step_loops_at_start: int = 0
        self._step_start_measure: int = 0
        self._pitch_hint_shown: bool = False

        # B5.5: режим фокуса (F11 / Esc) — нижний док скрыт, виджеты не уничтожаются
        self.focus_mode: bool = False

        self._scrub_dir: int = 0
        self._scrub_beat: float = 0.0
        self._scrub_last_t: float = 0.0
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setInterval(16)
        self._scrub_timer.timeout.connect(self._on_scrub_tick)

        # Единственный мастер-тикер 60 Гц (B5.2): кадры анимаций + транспортный UI
        self._ui_timer = QTimer(self)
        self._ui_timer.setTimerType(Qt.PreciseTimer)
        self._ui_timer.setInterval(16)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        # Замер FPS/CPU (B5.2): окна по 5 сек → storage/perf_log.jsonl
        self.perf = PerfMeter(os.path.join(self.storage.storage_dir, "perf_log.jsonl"))

        self._bg_status_text: str = ""

        self._build_ui()
        self._apply_language()

        # Миграция settings.json (B5.0): schema_version, диапазон sync_offset_ms
        success, warn_key = self.storage.migrate_settings()
        if not success or warn_key:
            fallbacks = {
                "warn.schema_newer": (
                    "Файл настроек создан более новой версией приложения. Настройки не изменены.",
                    "Settings file was created by a newer version of the app. Settings were not changed.",
                ),
                "warn.sync_offset_reset": (
                    "Калибровка задержки была вне диапазона и сброшена в 0.",
                    "Delay calibration was out of range and has been reset to 0.",
                ),
            }
            ru, en = fallbacks.get(warn_key, (warn_key, warn_key))
            self.warn_lbl.setText(self._safe_tr(warn_key, ru, en))
            self.warn_banner.setVisible(True)

        self._check_soundfont_status()
        self._load_builtin_demo("chromatic_1234")
        QApplication.instance().installEventFilter(self)

    # --- Вспомогательные методы для текста ---

    @staticmethod
    def _clean_btn_text(txt: str) -> str:
        for ch in (
            "🎸", "🎵", "📂", "🎯", "🎚", "🔍", "♥", "❤️", "📥", "📤",
            "➕", "🗑", "⏱", "💡", "✏️", "🔁", "🎼", "🎶", "⚙", "⋯",
        ):
            txt = txt.replace(ch, "")
        return " ".join(txt.split()).strip()

    def _safe_tr(self, key: str, fallback_ru: str, fallback_en: str) -> str:
        val = tr(self.lang, key)
        if not val or val == key or val.startswith(key):
            return fallback_ru if self.lang == "ru" else fallback_en
        return self._clean_btn_text(val)

    # --- Горячие клавиши ---

    def eventFilter(self, obj, event):
        if not self.isActiveWindow():
            return False
        etype = event.type()
        if etype == QEvent.KeyPress:
            key = event.key()
            # B5.5: F11 / Esc режима фокуса — раньше остальных горячих клавиш,
            # при открытом меню/диалоге клавишу не перехватываем
            if QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None:
                if self._handle_focus_hotkey(key, event.isAutoRepeat()):
                    return True
            if key == Qt.Key_Space and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._on_step_play()
                else:
                    self._on_toggle_play()
                return True
            if key in (Qt.Key_Left, Qt.Key_Right):
                if not event.isAutoRepeat():
                    self._start_scrub(-1 if key == Qt.Key_Left else 1)
                return True
            if key == Qt.Key_Up and not event.isAutoRepeat():
                self._step_measure(-1)
                return True
            if key == Qt.Key_Down and not event.isAutoRepeat():
                self._step_measure(1)
                return True
            if key == Qt.Key_A and not event.isAutoRepeat():
                self._on_set_loop_a()
                return True
            if key == Qt.Key_B and not event.isAutoRepeat():
                self._on_set_loop_b()
                return True
            if key == Qt.Key_M and not event.isAutoRepeat():
                self._on_mark_hard_spot()
                return True
            if key == Qt.Key_G and not event.isAutoRepeat():
                self.btn_guitar_mode.toggle()
                return True
            if key == Qt.Key_BracketLeft and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._change_sync_offset(-10)
                    return True
            if key == Qt.Key_BracketRight and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._change_sync_offset(10)
                    return True
            if key == Qt.Key_Escape and not event.isAutoRepeat():
                if self.transport and self.transport.is_playing:
                    self._stop_playback()
                elif self.scrolltrack.clear_selection():
                    self.pos_lbl.setText(self._safe_tr("ready_hint", "Готово", "Ready"))
                else:
                    self._on_clear_loop()
                return True
        elif etype == QEvent.KeyRelease and not event.isAutoRepeat():
            if event.key() in (Qt.Key_Left, Qt.Key_Right) and self._scrub_dir != 0:
                self._stop_scrub()
                return True
        return super().eventFilter(obj, event)

    # --- Сборка интерфейса ---

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(12, 8, 12, 8)
        main_lay.setSpacing(6)

        # ===== Статус-бар (постоянная сводка) =====
        self.status_info_lbl = QLabel("")
        self.status_info_lbl.setProperty("class", "Muted")
        self.statusBar().addPermanentWidget(self.status_info_lbl)

        # ===== Шапка (разгруженная: 4 группы + меню ⋯) =====
        header = QFrame()
        header.setProperty("class", "Card")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(8)

        def _vsep() -> QFrame:
            sep = QFrame()
            sep.setProperty("class", "VSep")
            sep.setFixedWidth(1)
            sep.setFixedHeight(22)
            return sep

        # --- Группа 1: бренд ---
        brand_icon = QLabel()
        brand_icon.setPixmap(icon("guitar", "#10b981", 18).pixmap(18, 18))
        hl.addWidget(brand_icon)

        brand = QLabel("GPS STUDIO")
        brand.setProperty("class", "Accent")
        brand.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(brand)

        hl.addWidget(_vsep())

        # --- Группа 2: файл ---
        self.btn_resume = QPushButton()
        self.btn_resume.setObjectName("BtnResume")
        self.btn_resume.setFocusPolicy(Qt.NoFocus)
        self.btn_resume.setVisible(False)
        self.btn_resume.clicked.connect(self._on_resume_latest)
        hl.addWidget(self.btn_resume)

        self.btn_open_menu = QPushButton()
        self.btn_open_menu.setObjectName("BtnPrimary")
        self.btn_open_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_open_menu.clicked.connect(self._on_show_open_menu)
        hl.addWidget(self.btn_open_menu)

        self.btn_demos = QPushButton()
        self.btn_demos.setFocusPolicy(Qt.NoFocus)
        self.btn_demos.clicked.connect(self._on_show_demos_menu)
        hl.addWidget(self.btn_demos)

        hl.addWidget(_vsep())

        # --- Группа 3: название (растягивается) ---
        self.title_lbl = QLabel()
        self.title_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(self.title_lbl, 1)

        hl.addWidget(_vsep())

        # --- Группа 4: партии ---
        self.lbl_track = QLabel()
        hl.addWidget(self.lbl_track)
        self.track_combo = QComboBox()
        self.track_combo.setMinimumWidth(145)
        self.track_combo.setFocusPolicy(Qt.NoFocus)
        self.track_combo.currentIndexChanged.connect(self._on_track_changed)
        hl.addWidget(self.track_combo)

        self.lbl_track_b = QLabel()
        hl.addWidget(self.lbl_track_b)
        self.track_b_combo = QComboBox()
        self.track_b_combo.setMinimumWidth(130)
        self.track_b_combo.setFocusPolicy(Qt.NoFocus)
        self.track_b_combo.currentIndexChanged.connect(self._on_track_b_changed)
        hl.addWidget(self.track_b_combo)

        hl.addWidget(_vsep())

        # --- Группа 5: зум (пилюля) ---
        zoom_group = QFrame()
        zoom_group.setObjectName("ZoomGroup")
        zgl = QHBoxLayout(zoom_group)
        zgl.setContentsMargins(3, 3, 3, 3)
        zgl.setSpacing(2)

        self.btn_zoom_out = QPushButton()
        self.btn_zoom_out.setFocusPolicy(Qt.NoFocus)
        self.btn_zoom_out.setIcon(icon("zoom-out", "#f5eee6", 16))
        self.btn_zoom_out.setIconSize(QSize(16, 16))
        self.btn_zoom_out.clicked.connect(lambda: self._change_zoom(-15))
        zgl.addWidget(self.btn_zoom_out)

        self.btn_zoom_in = QPushButton()
        self.btn_zoom_in.setFocusPolicy(Qt.NoFocus)
        self.btn_zoom_in.setIcon(icon("zoom-in", "#f5eee6", 16))
        self.btn_zoom_in.setIconSize(QSize(16, 16))
        self.btn_zoom_in.clicked.connect(lambda: self._change_zoom(15))
        zgl.addWidget(self.btn_zoom_in)

        self.btn_auto_zoom = QPushButton()
        self.btn_auto_zoom.setFocusPolicy(Qt.NoFocus)
        self.btn_auto_zoom.setIcon(icon("auto-zoom", "#f5eee6", 16))
        self.btn_auto_zoom.setIconSize(QSize(16, 16))
        self.btn_auto_zoom.clicked.connect(self._on_auto_zoom)
        zgl.addWidget(self.btn_auto_zoom)

        hl.addWidget(zoom_group)

        hl.addStretch(1)

        # Скрытый переключатель «За гитарой» (для горячей клавиши G и синхронизации)
        self.btn_guitar_mode = QPushButton()
        self.btn_guitar_mode.setObjectName("BtnGuitarMode")
        self.btn_guitar_mode.setCheckable(True)
        self.btn_guitar_mode.setVisible(False)
        self.btn_guitar_mode.toggled.connect(self._on_toggle_guitar_mode)

        # Кнопка меню ⋯
        self.btn_main_menu = QPushButton("⋯")
        self.btn_main_menu.setObjectName("BtnMenu")
        self.btn_main_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_main_menu.clicked.connect(self._on_show_main_menu)
        hl.addWidget(self.btn_main_menu)

        main_lay.addWidget(header)
        # ===== Баннер предупреждений =====
        self.warn_banner = QFrame()
        self.warn_banner.setProperty("class", "WarnBanner")
        self.warn_banner.setVisible(False)
        wl = QHBoxLayout(self.warn_banner)
        wl.setContentsMargins(10, 4, 10, 4)
        self.warn_lbl = QLabel("")
        self.warn_lbl.setWordWrap(True)
        wl.addWidget(self.warn_lbl, 1)
        btn_hide_warn = QPushButton("OK")
        btn_hide_warn.setFocusPolicy(Qt.NoFocus)
        btn_hide_warn.clicked.connect(lambda: self.warn_banner.setVisible(False))
        wl.addWidget(btn_hide_warn)
        main_lay.addWidget(self.warn_banner)        

        # ===== HUD для режима «За гитарой» =====
        self.guitar_hud = QFrame()
        self.guitar_hud.setProperty("class", "DockCard")
        self.guitar_hud.setVisible(False)
        ghl = QHBoxLayout(self.guitar_hud)
        ghl.setContentsMargins(12, 5, 12, 5)
        self.hud_tempo_lbl = QLabel()
        self.hud_tempo_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        self.hud_tempo_lbl.setProperty("class", "Accent")
        ghl.addWidget(self.hud_tempo_lbl)
        ghl.addStretch(1)
        self.hud_hint_lbl = QLabel()
        self.hud_hint_lbl.setProperty("class", "Muted")
        ghl.addWidget(self.hud_hint_lbl)
        main_lay.addWidget(self.guitar_hud)

        # ===== C3.1: крупный баннер-подсказка режима синхронизации =====
        self.sync_banner = QFrame()
        self.sync_banner.setProperty("class", "SyncBanner")
        self.sync_banner.setVisible(False)
        sbl = QHBoxLayout(self.sync_banner)
        sbl.setContentsMargins(12, 6, 12, 6)
        self.sync_banner_lbl = QLabel("")
        self.sync_banner_lbl.setProperty("class", "SyncBannerText")
        self.sync_banner_lbl.setWordWrap(True)
        sbl.addWidget(self.sync_banner_lbl, 1)
        main_lay.addWidget(self.sync_banner)

        # ===== Мини-карта + панель зума 1x/2x/4x (C3.1) =====
        self.minimap = MinimapWidget()
        self.minimap.seekSegment.connect(self._jump_to_segment)
        self.minimap.seekSection.connect(self._jump_to_segment)
        self.minimap.loopRangeSelected.connect(self._on_minimap_loop_range)
        self.minimap.sync_map_changed.connect(self._on_minimap_sync_map_changed)
        self.minimap.zoom_changed.connect(self._on_minimap_zoom_changed)
        self.minimap.view_changed.connect(self._on_minimap_view_changed)
        # C3.4: отпустили точку синхронизации — можно сразу проверить стык
        self.minimap.sync_overlay.point_released.connect(self._on_sync_point_released)

        self.minimap_zoom = MinimapZoomBar()
        self.minimap_zoom.setMinimumHeight(96)
        self.minimap_zoom.setVisible(False)
        self.minimap_zoom.zoom_changed.connect(self._on_zoom_bar_changed)

        minimap_row = QHBoxLayout()
        minimap_row.setContentsMargins(0, 0, 0, 0)
        minimap_row.setSpacing(6)
        minimap_row.addWidget(self.minimap, 1)
        minimap_row.addWidget(self.minimap_zoom)
        main_lay.addLayout(minimap_row)

        self.minimap_scroll = QScrollBar(Qt.Horizontal)
        self.minimap_scroll.setFocusPolicy(Qt.NoFocus)
        self.minimap_scroll.setVisible(False)
        self.minimap_scroll.valueChanged.connect(self._on_minimap_scrollbar_moved)
        main_lay.addWidget(self.minimap_scroll)

        # ===== Дорожки табов (A и B) =====
        self.track_splitter = QSplitter(Qt.Vertical)
        self.track_splitter.setChildrenCollapsible(False)

        self.scrolltrack = ScrollTrackWidget()
        self.scrolltrack.set_tab_mode(True)
        self.scrolltrack.seekBeat.connect(self._on_scrolltrack_seek)
        self.scrolltrack.noteClicked.connect(self._on_scrolltrack_note_clicked)
        self.scrolltrack.noteContextMenuRequested.connect(self._on_scrolltrack_note_context_menu)
        self.track_splitter.addWidget(self.scrolltrack)

        self.scrolltrack_b = ScrollTrackWidget()
        self.scrolltrack_b.set_tab_mode(True)
        self.scrolltrack_b.setMinimumHeight(200)
        self.scrolltrack_b.setVisible(False)
        self.scrolltrack_b.seekBeat.connect(self._on_scrolltrack_b_seek)
        self.scrolltrack_b.noteContextMenuRequested.connect(self._on_scrolltrack_b_note_context_menu)
        self.track_splitter.addWidget(self.scrolltrack_b)

        self.track_splitter.setStretchFactor(0, 3)
        self.track_splitter.setStretchFactor(1, 2)
        main_lay.addWidget(self.track_splitter, 1)

        # ===== Гриф =====
        self.fretboard = FretboardWidget()
        self.fretboard.noteClicked.connect(self._on_fret_preview_click)
        self.fretboard.animationRequested.connect(self._ensure_anim_ticker)
        main_lay.addWidget(self.fretboard)

        # ===== Микшер (скрыт) =====
        self.mixer_panel = MixerWidget()
        self.mixer_panel.setVisible(False)
        self.mixer_panel.channelChanged.connect(self._on_mixer_channel_changed)
        # C1: привязка MP3/WAV и баланс «Синтезатор ↔ Оригинал»
        self.mixer_panel.mp3_panel.mp3_load_requested.connect(self._on_mp3_load_requested)
        self.mixer_panel.mp3_panel.mp3_remove_requested.connect(self._on_mp3_remove_requested)
        self.mixer_panel.mp3_panel.balance_changed.connect(self._on_mp3_balance_changed)
        # C3.4: прямые кнопки синхронизации в панели MP3
        self.mixer_panel.mp3_panel.sync_toggle_requested.connect(self._on_sync_toggle_ui)
        self.mixer_panel.mp3_panel.sync_auto_align_requested.connect(
            lambda: self._on_auto_align_mp3()
        )
        self.mixer_panel.mp3_panel.sync_reset_requested.connect(
            lambda: self._on_reset_sync_points()
        )
        self.mixer_panel.mp3_panel.sync_check_requested.connect(
            lambda: self._on_check_sync_junction()
        )
        # C3: транспонирование ±6 полутонов
        self.mixer_panel.pitch_panel.pitch_changed.connect(self._on_pitch_changed)
        main_lay.addWidget(self.mixer_panel)

        # ===== Нижний транспортный док (3 карточки) =====
        dock = QFrame()
        dock.setProperty("class", "Card")
        self.bottom_dock = dock  # B5.5: hide()/show() без пересоздания layout
        dl = QHBoxLayout(dock)
        dl.setContentsMargins(10, 6, 10, 6)
        dl.setSpacing(10)

        # --- Карточка 1: Навигация и старт ---
        c_nav = QFrame()
        c_nav.setProperty("class", "DockCard")
        nl = QVBoxLayout(c_nav)
        nl.setContentsMargins(8, 6, 8, 6)
        nl.setSpacing(4)
        self.hdr_nav = QLabel()
        self.hdr_nav.setProperty("class", "SectionHdr")
        nl.addWidget(self.hdr_nav)

        n_row = QHBoxLayout()
        n_row.setSpacing(5)
        self.btn_b0 = QPushButton()
        self.btn_b0.setFocusPolicy(Qt.NoFocus)
        self.btn_b0.setIcon(icon("skip-back", "#f5eee6", 16))
        self.btn_b0.setIconSize(QSize(16, 16))
        self.btn_b0.clicked.connect(lambda: self._jump_to_segment(0))
        n_row.addWidget(self.btn_b0)

        self.btn_bar_prev = QPushButton()
        self.btn_bar_prev.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_prev.setIcon(icon("chevron-left", "#f5eee6", 16))
        self.btn_bar_prev.setIconSize(QSize(16, 16))
        self.btn_bar_prev.clicked.connect(lambda: self._step_measure(-1))
        n_row.addWidget(self.btn_bar_prev)

        self.btn_play = QPushButton()
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.clicked.connect(self._on_toggle_play)
        n_row.addWidget(self.btn_play)

        self.btn_bar_next = QPushButton()
        self.btn_bar_next.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_next.setIcon(icon("chevron-right", "#f5eee6", 16))
        self.btn_bar_next.setIconSize(QSize(16, 16))
        self.btn_bar_next.clicked.connect(lambda: self._step_measure(1))
        n_row.addWidget(self.btn_bar_next)
        nl.addLayout(n_row)

        self.pos_lbl = QLabel()
        self.pos_lbl.setProperty("class", "Muted")
        nl.addWidget(self.pos_lbl)
        dl.addWidget(c_nav)

        # --- Карточка 2: Петля A–B и тренировка ---
        c_loop = QFrame()
        c_loop.setProperty("class", "DockCard")
        ll = QVBoxLayout(c_loop)
        ll.setContentsMargins(8, 6, 8, 6)
        ll.setSpacing(4)
        self.hdr_loop = QLabel()
        self.hdr_loop.setProperty("class", "SectionHdr")
        ll.addWidget(self.hdr_loop)
        l_row = QHBoxLayout()
        l_row.setSpacing(5)

        self.btn_loop_a = QPushButton("[ A")
        self.btn_loop_a.setFocusPolicy(Qt.NoFocus)
        self.btn_loop_a.clicked.connect(self._on_set_loop_a)
        l_row.addWidget(self.btn_loop_a)

        self.btn_loop_b = QPushButton("B ]")
        self.btn_loop_b.setFocusPolicy(Qt.NoFocus)
        self.btn_loop_b.clicked.connect(self._on_set_loop_b)
        l_row.addWidget(self.btn_loop_b)

        self.btn_whole = QPushButton()
        self.btn_whole.setFocusPolicy(Qt.NoFocus)
        self.btn_whole.clicked.connect(self._on_clear_loop)
        l_row.addWidget(self.btn_whole)

        self.btn_clean_pass = QPushButton()
        self.btn_clean_pass.setObjectName("BtnResume")
        self.btn_clean_pass.setFocusPolicy(Qt.NoFocus)
        self.btn_clean_pass.clicked.connect(self._on_clean_pass)
        l_row.addWidget(self.btn_clean_pass)

        self.btn_practice_menu = QPushButton()
        self.btn_practice_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_practice_menu.clicked.connect(self._on_show_practice_menu)
        l_row.addWidget(self.btn_practice_menu)
        ll.addLayout(l_row)

        self.loop_status_lbl = QLabel()
        self.loop_status_lbl.setProperty("class", "Accent")
        ll.addWidget(self.loop_status_lbl)
        dl.addWidget(c_loop)

        # --- Карточка 3: Темп и баланс ---
        c_tempo = QFrame()
        c_tempo.setProperty("class", "DockCard")
        tl = QVBoxLayout(c_tempo)
        tl.setContentsMargins(8, 6, 8, 6)
        tl.setSpacing(4)
        self.hdr_tempo = QLabel()
        self.hdr_tempo.setProperty("class", "SectionHdr")
        tl.addWidget(self.hdr_tempo)

        t_row = QHBoxLayout()
        t_row.setSpacing(5)
        for lbl, delta in (("-5", -5), ("+5", 5)):
            b = QPushButton(lbl)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, d=delta: self._change_bpm(d))
            t_row.addWidget(b)

        self.speed_lbl = QLabel("120 / 120 BPM (100%)")
        self.speed_lbl.setProperty("class", "Accent")
        self.speed_lbl.setAlignment(Qt.AlignCenter)
        self.speed_lbl.setMinimumWidth(165)
        t_row.addWidget(self.speed_lbl)

        self.btn_half = QPushButton("½")
        self.btn_half.setFocusPolicy(Qt.NoFocus)
        self.btn_half.clicked.connect(lambda: self._set_bpm(max(20, self.reference_bpm // 2)))
        t_row.addWidget(self.btn_half)

        self.btn_orig = QPushButton()
        self.btn_orig.setFocusPolicy(Qt.NoFocus)
        self.btn_orig.clicked.connect(lambda: self._set_bpm(self.reference_bpm))
        t_row.addWidget(self.btn_orig)

        self.btn_audio_menu = QPushButton()
        self.btn_audio_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_audio_menu.clicked.connect(self._on_show_audio_menu)
        t_row.addWidget(self.btn_audio_menu)
        tl.addLayout(t_row)

        dl.addWidget(c_tempo, 1)
        main_lay.addWidget(dock)

        # Ссылка для совместимости со старыми вызовами (если где-то ещё используется)
        self.mix_summary_lbl = self.status_info_lbl

    # --- Иконки и текст кнопок ---

    def _set_play_button_visual(self, playing: bool) -> None:
        if playing:
            self.btn_play.setObjectName("BtnStop")
            self.btn_play.setText(self._safe_tr("btn_stop", "Стоп", "Stop"))
            self.btn_play.setIcon(icon("square", "#ffffff", 16))
        else:
            self.btn_play.setObjectName("BtnPlay")
            self.btn_play.setText(self._safe_tr("btn_play", "Старт", "Play"))
            self.btn_play.setIcon(icon("play", "#041f14", 16))
        self.btn_play.setIconSize(QSize(16, 16))
        self.btn_play.setStyle(self.btn_play.style())

    def _update_guitar_hud_idle(self) -> None:
        if not self.guitar_mode:
            return
        if self.transport and self.transport.is_playing:
            return
        cur_m = 1
        if self.segments:
            cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) + 1
        if self.lang == "ru":
            self.hud_tempo_lbl.setText(f"{self.target_bpm} BPM · Такт {cur_m}")
        else:
            self.hud_tempo_lbl.setText(f"{self.target_bpm} BPM · Bar {cur_m}")

    def _on_toggle_language(self) -> None:
        self.lang = "en" if self.lang == "ru" else "ru"
        save_lang(self.storage.storage_dir, self.lang)
        self._apply_language()

    def _apply_language(self) -> None:
        L = self.lang

        # Открыть / Демо
        self.btn_open_menu.setText(self._safe_tr("open_tab", "Открыть таб…", "Open tab…"))
        self.btn_open_menu.setIcon(icon("folder-open", "#ffffff", 16))
        self.btn_open_menu.setIconSize(QSize(16, 16))

        self.btn_demos.setText(self._safe_tr("demos", "Демо", "Demos"))
        self.btn_demos.setIcon(icon("music", "#f5eee6", 16))
        self.btn_demos.setIconSize(QSize(16, 16))

        self.lbl_track.setText(self._safe_tr("track_lbl", "Партия:", "Track:"))
        self.lbl_track_b.setText("Партия Б:" if L == "ru" else "Track B:")

        # Меню ⋯
        self.btn_main_menu.setToolTip("Меню настроек и режимов" if L == "ru" else "Settings & modes menu")

        # Навигация
        self.hdr_nav.setText(self._safe_tr("sec_nav", "НАВИГАЦИЯ И СТАРТ", "NAVIGATION & START"))
        self.btn_bar_prev.setText(self._safe_tr("btn_bar_prev", "Такт", "Bar"))
        self.btn_bar_next.setText(self._safe_tr("btn_bar_next", "Такт", "Bar"))
        self._set_play_button_visual(bool(self.transport and self.transport.is_playing))

        # Петля
        self.hdr_loop.setText(self._safe_tr("sec_loop", "ПЕТЛЯ A – B И ТРЕНИРОВКА", "LOOP A–B & PRACTICE"))
        self.btn_whole.setText(self._safe_tr("btn_whole", "Весь трек", "Whole track"))

        streak = getattr(self.transport, "clean_passes_streak", 0) if self.transport else 0
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} ({streak}/2)")
        self.btn_clean_pass.setIcon(icon("check-circle", "#a7f3d0", 15))
        self.btn_clean_pass.setIconSize(QSize(15, 15))

        practice_txt = tr(L, "practice_menu")
        if not practice_txt or practice_txt == "practice_menu" or "practice_menu" in practice_txt:
            practice_txt = "Тренировка ▾" if L == "ru" else "Practice ▾"
        self.btn_practice_menu.setText(self._clean_btn_text(practice_txt))
        self.btn_practice_menu.setIcon(icon("target", "#f5eee6", 15))
        self.btn_practice_menu.setIconSize(QSize(15, 15))

        # Темп
        self.hdr_tempo.setText(self._safe_tr("sec_tempo", "ТЕМП И БАЛАНС", "TEMPO & BALANCE"))
        self.btn_orig.setText(self._safe_tr("btn_orig", "Ориг.", "Orig."))
        self.btn_orig.setIcon(icon("rotate-ccw", "#f5eee6", 15))
        self.btn_orig.setIconSize(QSize(15, 15))

        audio_txt = tr(L, "audio_menu")
        if not audio_txt or audio_txt == "audio_menu" or "audio_menu" in audio_txt:
            audio_txt = "Звук и метроном ▾" if L == "ru" else "Mix & Metro ▾"
        self.btn_audio_menu.setText(self._clean_btn_text(audio_txt))
        self.btn_audio_menu.setIcon(icon("sliders", "#f5eee6", 15))
        self.btn_audio_menu.setIconSize(QSize(15, 15))

        self.pos_lbl.setText(self._safe_tr("ready_hint", "Готово", "Ready"))
        self._refresh_resume_button()
        self.minimap.set_language(self.lang)
        self.minimap_zoom.set_language(self.lang)
        self.fretboard.set_language(self.lang)
        self.mixer_panel.mp3_panel.set_language(self.lang)
        self.mixer_panel.pitch_panel.set_language(self.lang)
        self._sync_minimap_loop_visuals()
        self._update_mix_summary()
        self._update_speed_label()
        self._update_speed_tooltip()
        self._update_guitar_hud_idle()

        self.btn_zoom_out.setToolTip("Уменьшить масштаб" if L == "ru" else "Zoom out")
        self.btn_zoom_in.setToolTip("Увеличить масштаб" if L == "ru" else "Zoom in")
        self.btn_auto_zoom.setToolTip(
            "Авто-масштаб (впереди 3 такта)" if L == "ru" else "Auto zoom (3 bars ahead)"
        )

        if self.guitar_mode:
            if self.current_exercise and self.current_exercise.note:
                self.hud_hint_lbl.setText(f"Note: {self.current_exercise.note}")
            else:
                self.hud_hint_lbl.setText(
                    "Esc — пауза · Space — старт/стоп · M — метка"
                    if L == "ru"
                    else "Esc — pause · Space — play/stop · M — mark"
                )

    def _count_in_suffix(self) -> str:
        """B5.4/B5.5: единая подпись отсчёта «· Отсчёт: N такт(а)» для статус-бара и статуса петли."""
        if self.count_in_bars <= 0 or self.count_in_loop_mode == "off":
            return ""
        ci_fb = {
            0: ("Отсчёт: Выкл", "Count-in: Off"),
            1: ("Отсчёт: 1 такт", "Count-in: 1 bar"),
            2: ("Отсчёт: 2 такта", "Count-in: 2 bars"),
            4: ("Отсчёт: 4 такта", "Count-in: 4 bars"),
        }
        ci_ru, ci_en = ci_fb.get(self.count_in_bars, ("Отсчёт", "Count-in"))
        return f" · {self._safe_tr(f'count_in_bars_{self.count_in_bars}', ci_ru, ci_en)}"

    def _update_mix_summary(self) -> None:
        L = self.lang
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        lp_txt = f" · {self._safe_tr('chk_lp', 'Listen→Play', 'Listen→Play')}" if self.listen_play_mode else ""
        if self.sync_offset_ms != 0:
            if L == "ru":
                sync_txt = f" · сдвиг {self.sync_offset_ms:+d} мс"
            else:
                sync_txt = f" · sync {self.sync_offset_ms:+d} ms"
        else:
            sync_txt = ""
        # C3.3: сдвиг привязки MP3 виден в статус-баре (в т.ч. после авто-оценки)
        mp3_txt = ""
        if int(getattr(self, "mp3_offset_ms", 0) or 0) != 0:
            mp3_tpl = self._safe_tr(
                "sync_auto_offset_result", "Сдвиг MP3: {0:+d} мс", "MP3 offset: {0:+d} ms"
            )
            try:
                mp3_txt = " · " + mp3_tpl.format(int(self.mp3_offset_ms))
            except Exception:
                mp3_txt = ""
        mix_fb = ("Партия слышна", "Гид", "Минус")
        met_fb = ("Метро: Все доли", "Метро: 1-я доля", "Метро: Выкл")
        idx_mix = self.track_mix_mode % 3
        idx_met = self.metro_mode_idx % 3
        mix_txt = self._safe_tr(mix_keys[idx_mix], mix_fb[idx_mix], mix_fb[idx_mix])
        met_txt = self._safe_tr(metro_keys[idx_met], met_fb[idx_met], met_fb[idx_met])
        ci_txt = self._count_in_suffix()
        # C3: подпись текущего строя (только если транспонирование включено)
        pitch_txt = ""
        if int(getattr(self, "pitch_semitones", 0) or 0) != 0:
            tpl = self._safe_tr("pitch_status", "Строй: {0:+d}", "Transpose: {0:+d}")
            try:
                pitch_txt = " · " + tpl.format(int(self.pitch_semitones))
            except Exception:
                pitch_txt = " · {0:+d}".format(int(self.pitch_semitones))
        focus_txt = ""
        if self.focus_mode:
            focus_txt = f" · {self._safe_tr('focus_hint', 'Фокус: F11/Esc — вернуть карточки', 'Focus: F11/Esc to restore panels')}"
        # C2/C3.1: в статус-баре только счётчик точек (подсказка — в крупном баннере)
        sync_edit_txt = ""
        if getattr(self, "sync_edit_mode", False):
            try:
                n = len(self.minimap.sync_overlay.sync_map.points)
            except Exception:
                n = 0
            cnt_tpl = self._safe_tr(
                "sync_points_count", "Точек синхронизации: {0}", "Sync points: {0}"
            )
            try:
                cnt = cnt_tpl.format(n)
            except Exception:
                cnt = str(n)
            sync_edit_txt = f" · {cnt}"
        banner_sync = getattr(self, "_sync_sync_banner", None)
        if callable(banner_sync):
            banner_sync()
        self.status_info_lbl.setText(
            f"{mix_txt} · {met_txt}{ci_txt}{lp_txt}{sync_txt}{mp3_txt}{pitch_txt}{focus_txt}{sync_edit_txt}"
        )

    # --- Главное меню ⋯ ---

    def _on_show_main_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)

        a_guitar = menu.addAction(
            icon("guitar", "#ede9fe" if self.guitar_mode else "#f5eee6", 16),
            self._safe_tr("guitar_mode", "За гитарой (G)", "Guitar Mode (G)"),
        )
        a_guitar.setCheckable(True)
        a_guitar.setChecked(self.guitar_mode)
        a_guitar.triggered.connect(lambda checked: self.btn_guitar_mode.setChecked(checked))

        a_focus = menu.addAction(
            icon("maximize", "#10b981" if self.focus_mode else "#f5eee6", 16),
            self._safe_tr("focus_mode", "Режим фокуса (F11)", "Focus Mode (F11)"),
        )
        a_focus.setCheckable(True)
        a_focus.setChecked(self.focus_mode)
        a_focus.triggered.connect(self._set_focus_mode)

        menu.addSeparator()

        a_mixer = menu.addAction(
            icon("sliders", "#f5eee6", 16),
            self._safe_tr("btn_mixer", "Микшер", "Mixer"),
        )
        a_mixer.setCheckable(True)
        a_mixer.setChecked(self.mixer_panel.isVisible())
        a_mixer.toggled.connect(self.mixer_panel.setVisible)

        a_settings = menu.addAction(
            icon("settings", "#f5eee6", 16),
            "Звук и SoundFont…" if L == "ru" else "Audio & SoundFont…",
        )
        a_settings.triggered.connect(self._on_open_settings)

        a_lang = menu.addAction(
            icon("languages", "#f5eee6", 16),
            f"Язык: {'RU → EN' if L == 'ru' else 'EN → RU'}" if L == "ru" else f"Language: {'EN → RU' if L == 'en' else 'RU → EN'}",
        )
        a_lang.triggered.connect(self._on_toggle_language)

        menu.addSeparator()

        a_donate = menu.addAction(
            icon("heart", "#fb7185", 16),
            self._safe_tr("donate", "Поддержать проект", "Support project"),
        )
        a_donate.triggered.connect(self._on_open_donate_dialog)

        menu.exec(self.btn_main_menu.mapToGlobal(self.btn_main_menu.rect().bottomLeft()))

    # --- Меню ---

    def _on_show_open_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_tab = menu.addAction(icon("folder-open", "#f5eee6", 16), self._safe_tr("open_tab", "Открыть таб…", "Open tab…"))
        a_tab.triggered.connect(self._on_open_tab)
        a_gsp = menu.addAction(icon("download", "#f5eee6", 16), "Открыть .gsp…" if L == "ru" else "Open .gsp…")
        a_gsp.triggered.connect(self._on_import_gsp)
        items = self.ex_store.list_exercises()
        if items:
            menu.addSeparator()
            ex_fb = "Упражнения" if L == "ru" else "Exercises"
            sub = menu.addMenu(icon("music", "#f5eee6", 16), f"{self._safe_tr('ex_list', ex_fb, ex_fb)} ({len(items)})")
            for ex in items:
                act = sub.addAction(f"{ex.title} · {ex.local_bpm}/{ex.song_bpm} BPM")
                act.triggered.connect(lambda _=False, target=ex: self._load_exercise_entity(target))
            if self.current_exercise is not None:
                sub.addSeparator()
                del_act = sub.addAction(
                    icon("trash", "#fca5a5", 16),
                    f"Удалить «{self.current_exercise.title}»"
                    if L == "ru"
                    else f"Delete «{self.current_exercise.title}»",
                )
                del_act.triggered.connect(self._on_delete_current_exercise)
        menu.exec(self.btn_open_menu.mapToGlobal(self.btn_open_menu.rect().bottomLeft()))

    def _on_show_practice_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_retry = menu.addAction(icon("rotate-ccw", "#f5eee6", 16), self._safe_tr("btn_retry", "Заново", "Retry"))
        a_retry.triggered.connect(self._on_retry_pass)
        a_mark = menu.addAction(icon("flag", "#fbbf24", 16), self._safe_tr("btn_mark", "Сложное место", "Mark hard spot"))
        a_mark.triggered.connect(self._on_mark_hard_spot)
        menu.addSeparator()
        a_save = menu.addAction(icon("download", "#f5eee6", 16), self._safe_tr("btn_save", "Сохранить", "Save"))
        a_save.triggered.connect(self._on_save_exercise)
        if self.current_exercise is not None:
            a_new = menu.addAction(
                icon("plus", "#f5eee6", 16),
                "Сохранить как новое…" if L == "ru" else "Save as new…",
            )
            a_new.triggered.connect(self._on_save_as_new_exercise)
        a_exp = menu.addAction(
            icon("upload", "#f5eee6", 16),
            "Экспорт .gsp" if L == "ru" else "Export .gsp",
        )
        a_exp.triggered.connect(self._on_export_gsp)
        menu.exec(self.btn_practice_menu.mapToGlobal(self.btn_practice_menu.rect().bottomLeft()))

    def _on_show_audio_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        mix_fb = ("Партия слышна", "Гид", "Минус")
        idx_mix = self.track_mix_mode % 3
        a_mix = menu.addAction(
            icon("volume", "#f5eee6", 16),
            self._safe_tr(mix_keys[idx_mix], mix_fb[idx_mix], mix_fb[idx_mix]),
        )
        a_mix.triggered.connect(self._on_cycle_mix_mode)

        a_lp = menu.addAction(self._safe_tr("chk_lp", "Режим «Послушать → Сыграть»", "Listen → Play mode"))
        a_lp.setCheckable(True)
        a_lp.setChecked(self.listen_play_mode)
        a_lp.toggled.connect(self._on_listen_play_toggled)

        mixer_fb = "Микшер" if L == "ru" else "Mixer"
        a_mixer = menu.addAction(icon("sliders", "#f5eee6", 16), self._safe_tr("btn_mixer", mixer_fb, mixer_fb))
        a_mixer.setCheckable(True)
        a_mixer.setChecked(self.mixer_panel.isVisible())
        a_mixer.toggled.connect(self.mixer_panel.setVisible)

        menu.addSeparator()
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        met_fb = ("Метр: Все доли", "Метр: 1-я доля", "Метр: Выкл")
        idx_met = self.metro_mode_idx % 3
        a_metro = menu.addAction(
            icon("timer", "#f5eee6", 16),
            self._safe_tr(metro_keys[idx_met], met_fb[idx_met], met_fb[idx_met]),
        )
        a_metro.triggered.connect(self._on_cycle_metro_mode)

        # B5.4: «Отсчёт и разгон» — длина 0/1/2/4 такта, клики или музыкальный разгон, повтор петли
        ci_menu = menu.addMenu(
            icon("timer", "#f5eee6", 16),
            self._safe_tr("count_in_menu", "Отсчёт и разгон", "Count-in & pre-roll"),
        )
        bars_group = QActionGroup(ci_menu)
        bars_group.setExclusive(True)
        for key, ru_fb, en_fb, bars_val in (
            ("count_in_bars_0", "Отсчёт: Выкл", "Count-in: Off", 0),
            ("count_in_bars_1", "Отсчёт: 1 такт", "Count-in: 1 bar", 1),
            ("count_in_bars_2", "Отсчёт: 2 такта", "Count-in: 2 bars", 2),
            ("count_in_bars_4", "Отсчёт: 4 такта", "Count-in: 4 bars", 4),
        ):
            act = ci_menu.addAction(self._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(self.count_in_bars == bars_val)
            bars_group.addAction(act)
            act.triggered.connect(lambda _=False, b=bars_val: self._on_count_in_bars_selected(b))
        ci_menu.addSeparator()
        mode_group = QActionGroup(ci_menu)
        mode_group.setExclusive(True)
        for key, ru_fb, en_fb, mode_val in (
            (
                "count_in_mode_clicks",
                "Режим: клики метронома",
                "Mode: metronome clicks",
                "clicks",
            ),
            (
                "count_in_mode_preroll",
                "Режим: музыкальный разгон (такт A − 1)",
                "Mode: musical pre-roll (bar A − 1)",
                "preroll",
            ),
        ):
            act = ci_menu.addAction(self._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(self.count_in_mode == mode_val)
            mode_group.addAction(act)
            act.triggered.connect(lambda _=False, m=mode_val: self._on_count_in_mode_selected(m))
        ci_menu.addSeparator()
        loop_group = QActionGroup(ci_menu)
        loop_group.setExclusive(True)
        for key, ru_fb, en_fb, loop_val in (
            ("count_in_loop_first", "Разгон только на 1-м круге", "Pre-roll on 1st pass only", "first"),
            ("count_in_loop_every", "Разгон на каждом круге", "Pre-roll on every pass", "every"),
            ("count_in_loop_off", "Без отсчёта", "No count-in", "off"),
        ):
            act = ci_menu.addAction(self._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(self.count_in_loop_mode == loop_val)
            loop_group.addAction(act)
            act.triggered.connect(lambda _=False, lm=loop_val: self._on_count_in_loop_selected(lm))

        wa = QWidgetAction(menu)
        w_box = QWidget()
        wl = QHBoxLayout(w_box)
        wl.setContentsMargins(14, 4, 14, 4)
        vol_icon = QLabel()
        vol_icon.setPixmap(icon("volume", "#f5eee6", 15).pixmap(15, 15))
        wl.addWidget(vol_icon)
        wl.addWidget(QLabel("Metro:" if L == "en" else "Метр:"))
        sld = QSlider(Qt.Horizontal)
        sld.setRange(0, 130)
        sld.setValue(self.metro_vol_val)
        sld.setFixedWidth(110)
        sld.valueChanged.connect(self._on_metro_vol_changed)
        wl.addWidget(sld)
        wa.setDefaultWidget(w_box)
        menu.addAction(wa)

        hint_act = menu.addAction(
            icon("lightbulb", "#fbbf24", 15),
            "Петля ≤20 сек → тон сохраняется"
            if L == "ru"
            else "Loop ≤20s → pitch preserved",
        )
        hint_act.setEnabled(False)

        menu.addSeparator()

        wa_sync = QWidgetAction(menu)
        s_box = QWidget()
        sl = QHBoxLayout(s_box)
        sl.setContentsMargins(14, 4, 14, 4)
        sl.setSpacing(6)

        timer_icon = QLabel()
        timer_icon.setPixmap(icon("timer", "#f5eee6", 15).pixmap(15, 15))
        sl.addWidget(timer_icon)

        lbl_sync = QLabel()
        lbl_sync.setToolTip(
            "Если курсор отстаёт от звука — увеличивайте.\nЕсли опережает — уменьшайте.\n"
            "Shift+[ — минус 10 мс, Shift+] — плюс 10 мс"
            if L == "ru"
            else "If the cursor lags behind sound, increase.\nIf it leads, decrease.\n"
                 "Shift+[ — minus 10 ms, Shift+] — plus 10 ms"
        )
        sl.addWidget(lbl_sync)

        def _refresh_sync_label() -> None:
            if L == "ru":
                lbl_sync.setText(f"Курсор: {self.sync_offset_ms:+d} мс")
            else:
                lbl_sync.setText(f"Cursor: {self.sync_offset_ms:+d} ms")

        _refresh_sync_label()

        for delta, text in ((-50, "-50"), (-10, "-10"), (0, "0"), (10, "+10"), (50, "+50")):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            if delta == 0:
                b.clicked.connect(lambda _=False: (self._set_sync_offset(0), _refresh_sync_label()))
            else:
                b.clicked.connect(lambda _=False, d=delta: (self._change_sync_offset(d), _refresh_sync_label()))
            sl.addWidget(b)

        wa_sync.setDefaultWidget(s_box)
        menu.addAction(wa_sync)

        # C1: привязка MP3/WAV — привязать / отвязать / сдвиг ±10 мс
        mp3_menu = menu.addMenu(
            icon("music", "#f5eee6", 16),
            self._safe_tr("mp3_menu_title", "MP3 / оригинал", "MP3 / original"),
        )
        a_attach = mp3_menu.addAction(
            icon("upload", "#f5eee6", 16),
            self._safe_tr("mp3_menu_attach", "Привязать MP3…", "Attach MP3…"),
        )
        a_attach.triggered.connect(self._on_mp3_attach_dialog)
        a_detach = mp3_menu.addAction(
            icon("trash", "#fca5a5", 16),
            self._safe_tr("mp3_menu_detach", "Отвязать MP3", "Detach MP3"),
        )
        a_detach.triggered.connect(self._on_mp3_detach)
        mp3_menu.addSeparator()

        wa_mp3 = QWidgetAction(mp3_menu)
        m_box = QWidget()
        mbl = QHBoxLayout(m_box)
        mbl.setContentsMargins(14, 4, 14, 4)
        mbl.setSpacing(6)
        lbl_mp3 = QLabel()
        mbl.addWidget(lbl_mp3)

        def _refresh_mp3_label() -> None:
            base = self._safe_tr("mp3_offset_lbl", "Сдвиг MP3", "MP3 offset")
            if L == "ru":
                lbl_mp3.setText(f"{base}: {self.mp3_offset_ms:+d} мс")
            else:
                lbl_mp3.setText(f"{base}: {self.mp3_offset_ms:+d} ms")

        _refresh_mp3_label()
        for delta, text in ((-10, "-10"), (10, "+10")):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(
                lambda _=False, d=delta: (self._change_mp3_offset(d), _refresh_mp3_label())
            )
            mbl.addWidget(b)
        wa_mp3.setDefaultWidget(m_box)
        mp3_menu.addAction(wa_mp3)

        # C2: редактор опорных точек синхронизации
        mp3_menu.addSeparator()
        a_sync_edit = mp3_menu.addAction(
            icon("sliders", "#10b981" if self.sync_edit_mode else "#f5eee6", 16),
            self._safe_tr(
                "sync_menu_toggle",
                "Редактировать точки синхронизации",
                "Edit sync points",
            ),
        )
        a_sync_edit.setCheckable(True)
        a_sync_edit.setChecked(bool(self.sync_edit_mode))
        a_sync_edit.triggered.connect(self._on_toggle_sync_edit_mode)
        a_sync_reset = mp3_menu.addAction(
            icon("rotate-ccw", "#f5eee6", 16),
            self._safe_tr(
                "sync_menu_reset",
                "Сбросить точки синхронизации",
                "Reset sync points",
            ),
        )
        a_sync_reset.triggered.connect(lambda _=False: self._on_reset_sync_points())
        # C3.3: авто-оценка начального сдвига mp3_offset_ms по пикам атак
        a_auto_offset = mp3_menu.addAction(
            icon("target", "#10b981", 16),
            self._safe_tr(
                "sync_auto_offset", "Авто-оценка сдвига MP3", "Auto-estimate MP3 offset"
            ),
        )
        a_auto_offset.setToolTip(
            self._safe_tr(
                "sync_auto_offset_hint",
                "Найти сдвиг по пикам атак (±15 с)",
                "Align by attack peaks (±15 s)",
            )
        )
        a_auto_offset.triggered.connect(lambda _=False: self._on_auto_align_mp3())

        menu.exec(self.btn_audio_menu.mapToGlobal(self.btn_audio_menu.rect().bottomLeft()))

    # --- B5.4: отсчёт (Count-in) и умный разгон петли ---

    def _save_count_in_settings(self) -> None:
        try:
            self.storage.save_count_in_settings(
                self.count_in_bars, self.count_in_mode, self.count_in_loop_mode
            )
        except OSError:
            pass

    def _on_count_in_bars_selected(self, bars: int) -> None:
        self.count_in_bars = clamp_count_in_bars(bars)
        self.lead_in_bars = self.count_in_bars
        self.preroll_enabled = self.count_in_bars > 0 and self.count_in_loop_mode != "off"
        self._save_count_in_settings()
        self._apply_transport_settings()
        self._update_mix_summary()

    def _on_count_in_mode_selected(self, mode: str) -> None:
        self.count_in_mode = "preroll" if mode == "preroll" else "clicks"
        self._save_count_in_settings()
        self._apply_transport_settings()
        self._update_mix_summary()

    def _on_count_in_loop_selected(self, loop_mode: str) -> None:
        self.count_in_loop_mode = loop_mode if loop_mode in ("first", "every", "off") else "first"
        self.preroll_enabled = self.count_in_bars > 0 and self.count_in_loop_mode != "off"
        self._save_count_in_settings()
        self._apply_transport_settings()
        self._update_mix_summary()

    def _on_preroll_toggled(self, checked: bool) -> None:
        """Legacy-обёртка: вкл/выкл отсчёта переключателем (0 тактов / «Без отсчёта»)."""
        self._on_count_in_loop_selected("first" if checked else "off")

    def _on_toggle_guitar_mode(self, active: bool) -> None:
        self.guitar_mode = bool(active)
        self.minimap.setVisible(not active)
        if active:
            # C3.1: вместе с мини-картой скрываем панель зума и скроллбар
            if getattr(self, "minimap_zoom", None) is not None:
                self.minimap_zoom.setVisible(False)
            if getattr(self, "minimap_scroll", None) is not None:
                self.minimap_scroll.setVisible(False)
        else:
            self._sync_minimap_zoom_controls()
        self.guitar_hud.setVisible(active)
        if active:
            self.mixer_panel.setVisible(False)
            self.scrolltrack.set_auto_zoom_seconds(7.0)
            self.scrolltrack_b.setVisible(False)
            self.scrolltrack.setMinimumHeight(340)
            if self.current_exercise and self.current_exercise.note:
                self.hud_hint_lbl.setText(f"Note: {self.current_exercise.note}")
            else:
                self.hud_hint_lbl.setText(
                    "Esc — пауза · Space — старт/стоп · M — метка"
                    if self.lang == "ru"
                    else "Esc — pause · Space — play/stop · M — mark"
                )
            self._update_guitar_hud_idle()
        else:
            self.scrolltrack.set_auto_zoom_seconds(5.0)
            self.scrolltrack_b.setVisible(self.active_track_b_idx is not None)
            if self.active_track_b_idx is not None:
                self.scrolltrack.setMinimumHeight(210)
                self.scrolltrack_b.setMinimumHeight(210)
            else:
                self.scrolltrack.setMinimumHeight(340)
        self._render_at_segment(self.current_seg_idx, preview_sound=False)

    # --- Синхронизация курсора ---

    def _set_sync_offset(self, ms: int) -> None:
        self.sync_offset_ms = max(-300, min(300, int(ms)))
        if self.transport is not None:
            self.transport.set_sync_offset_ms(self.sync_offset_ms)
        self.storage.save_sync_offset_ms(self.sync_offset_ms)
        if self.lang == "ru":
            self.pos_lbl.setText(f"Синхронизация курсора: {self.sync_offset_ms:+d} мс")
        else:
            self.pos_lbl.setText(f"Cursor sync: {self.sync_offset_ms:+d} ms")
        self._update_mix_summary()

    def _change_sync_offset(self, delta: int) -> None:
        self._set_sync_offset(self.sync_offset_ms + int(delta))

    # --- C1: привязка MP3/WAV и баланс громкости ---

    def _wire_transport_mp3(self) -> None:
        """Подключает сигналы MP3 нового Transport и синхронизирует панель/баланс."""
        panel = self.mixer_panel.mp3_panel
        panel.set_no_mp3()
        t = self.transport
        if t is None:
            return
        try:
            t.mp3_ready.connect(self._on_mp3_ready_ui)
            t.mp3_progress.connect(self._on_mp3_progress_ui)
            t.mp3_error.connect(self._on_mp3_error_ui)
            t.peaks_ready.connect(self._on_peaks_ready_ui)
        except Exception:
            pass
        # Текущий баланс слайдера переносим на новый микшер
        try:
            synth_gain, mp3_gain = panel.balance()
            t.mp3_mixer.set_synth_gain(synth_gain)
            t.mp3_mixer.set_mp3_gain(mp3_gain)
        except Exception:
            pass
        # C1: предупреждение хранилища привязок (read_only / версия новее целевой)
        if getattr(t, "mp3_store_read_only", False):
            self.warn_lbl.setText(
                self._safe_tr(
                    "mp3_store_ro_warn",
                    "Файл привязок MP3 создан более новой версией приложения — привязки не сохраняются.",
                    "The MP3 bindings file was created by a newer app version — bindings will not be saved.",
                )
            )
            self.warn_banner.setVisible(True)
        elif getattr(t, "mp3_store_warning", ""):
            self.warn_lbl.setText(str(t.mp3_store_warning))
            self.warn_banner.setVisible(True)
        # C2: редактор опорных точек — стартовая карта и длительности
        self._sync_sync_overlay_from_transport()

    def _on_mp3_load_requested(self, path: str) -> None:
        if self.transport is None or not path:
            return
        self.mixer_panel.mp3_panel.set_loading(0.0)
        try:
            ok = bool(self.transport.attach_mp3(path, self.mp3_offset_ms))
        except Exception:
            ok = False
        if not ok:
            self.mixer_panel.mp3_panel.set_error("")

    def _on_mp3_remove_requested(self) -> None:
        self._on_mp3_detach()

    def _on_mp3_attach_dialog(self) -> None:
        if self.transport is None:
            return
        start_dir = os.path.dirname(self.current_tab_path) if self.current_tab_path else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._safe_tr("mp3_menu_attach", "Привязать MP3…", "Attach MP3…"),
            start_dir,
            MP3_FILTER,
        )
        if path:
            self._on_mp3_load_requested(path)

    def _on_mp3_detach(self) -> None:
        if self.transport is not None:
            try:
                self.transport.detach_mp3()
            except Exception:
                pass
        self.mixer_panel.mp3_panel.set_no_mp3()
        # C3.4: без MP3 кнопки синхронизации недоступны
        self.mixer_panel.mp3_panel.set_sync_available(False)
        self._last_sync_point_index = -1
        # C2: без MP3 редактор точек синхронизации неактуален
        self._set_sync_edit_mode(False)
        self.minimap.set_sync_map(SyncMap())
        self.minimap.set_durations(self._tab_total_samples(), 0)
        self.minimap.set_peak_envelopes(None, None, 0)
        self._update_mix_summary()

    def _on_mp3_balance_changed(self, synth_gain: float, mp3_gain: float) -> None:
        if self.transport is None:
            return
        try:
            self.transport.mp3_mixer.set_synth_gain(synth_gain)
            self.transport.mp3_mixer.set_mp3_gain(mp3_gain)
        except Exception:
            pass

    def _on_mp3_progress_ui(self, fraction: float) -> None:
        self.mixer_panel.mp3_panel.set_loading(fraction)

    def _on_mp3_ready_ui(self, duration_sec: float) -> None:
        self.mixer_panel.mp3_panel.set_ready(duration_sec)
        # C3.4: MP3 готов — кнопки синхронизации доступны
        self.mixer_panel.mp3_panel.set_sync_available(True)
        if self.transport is not None:
            try:
                self.mp3_offset_ms = int(self.transport.mp3_offset_ms)
            except Exception:
                pass
            self._sync_sync_overlay_from_transport()

    def _on_mp3_error_ui(self, payload: str) -> None:
        self.mixer_panel.mp3_panel.set_error(payload)
        self.mixer_panel.mp3_panel.set_sync_available(False)

    def _set_mp3_offset(self, ms: int) -> None:
        self.mp3_offset_ms = int(ms)
        if self.transport is not None:
            try:
                self.transport.set_mp3_offset(self.mp3_offset_ms)
            except Exception:
                pass
        if self.lang == "ru":
            self.pos_lbl.setText(f"Сдвиг MP3: {self.mp3_offset_ms:+d} мс")
        else:
            self.pos_lbl.setText(f"MP3 offset: {self.mp3_offset_ms:+d} ms")
        self._sync_peaks_to_minimap()
        self._update_mix_summary()

    def _change_mp3_offset(self, delta: int) -> None:
        self._set_mp3_offset(self.mp3_offset_ms + int(delta))

    # --- C3: транспонирование ±6 полутонов (только звук) ---

    def _on_pitch_changed(self, semitones: int) -> None:
        """Спинбокс «Строй» изменился — применяем к Transport (Song не меняется)."""
        try:
            value = int(semitones)
        except (TypeError, ValueError):
            value = 0
        self.pitch_semitones = value
        if self.transport is not None:
            try:
                self.transport.set_pitch(value)
            except Exception:
                pass
        self._update_mix_summary()

    def _wire_transport_pitch(self) -> None:
        """Переносит текущий строй на новый Transport и синхронизирует виджет."""
        try:
            self.mixer_panel.pitch_panel.set_pitch(self.pitch_semitones)
        except Exception:
            pass
        t = self.transport
        if t is None:
            return
        try:
            t.set_pitch(self.pitch_semitones)
        except Exception:
            pass

    # --- C2: редактор опорных точек синхронизации ---

    def _tab_total_samples(self) -> int:
        """Длина песни в сэмплах (для редактора точек синхронизации)."""
        if self.song_handle is None:
            return 0
        try:
            return max(0, int(self.song_handle.get_song().total_samples()))
        except Exception:
            return 0

    def _sync_sync_overlay_from_transport(self) -> None:
        """Передаёт карту синхронизации и длительности в мини-карту."""
        t = self.transport
        mp3_len = 0
        if t is not None:
            try:
                self.minimap.set_sync_map(t.sync_map)
                mp3_len = int(t.mp3_duration_samples)
            except Exception:
                mp3_len = 0
        self.minimap.set_durations(self._tab_total_samples(), mp3_len)
        sync_peaks = getattr(self, "_sync_peaks_to_minimap", None)
        if callable(sync_peaks):
            sync_peaks()

    def _on_minimap_sync_map_changed(self, sync_map) -> None:
        """Пользователь подвинул точки на мини-карте — обновляем транспорт."""
        if self.transport is not None:
            try:
                self.transport.set_sync_map(sync_map)
            except Exception:
                pass
        self._update_mix_summary()

    def _on_toggle_sync_edit_mode(self, checked: bool) -> None:
        self._set_sync_edit_mode(bool(checked))

    def _set_sync_edit_mode(self, enabled: bool) -> None:
        """Включает/выключает режим редактирования точек синхронизации."""
        enabled = bool(enabled)
        if enabled:
            t = self.transport
            if t is None or not getattr(t, "mp3_available", False):
                self.sync_edit_mode = False
                self.minimap.set_sync_editing_enabled(False)
                self._sync_panel_sync_checkbox(False)
                self.warn_lbl.setText(
                    self._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
                )
                self.warn_banner.setVisible(True)
                self._sync_minimap_zoom_controls()
                self._update_mix_summary()
                return
        self.sync_edit_mode = enabled
        self._sync_panel_sync_checkbox(enabled)
        self.minimap.set_sync_editing_enabled(enabled)
        if enabled:
            self._sync_sync_overlay_from_transport()
            update_tab_env = getattr(self, "_update_tab_peak_envelope", None)
            if callable(update_tab_env):
                update_tab_env()
            sync_peaks = getattr(self, "_sync_peaks_to_minimap", None)
            if callable(sync_peaks):
                sync_peaks()
        self._sync_minimap_zoom_controls()
        self._update_mix_summary()

    def _sync_panel_sync_checkbox(self, checked: bool) -> None:
        """C3.4: держит чекбокс «Синхронизация» в панели MP3 в актуальном состоянии."""
        panel = getattr(getattr(self, "mixer_panel", None), "mp3_panel", None)
        if panel is None:
            return
        setter = getattr(panel, "set_sync_checked", None)
        if callable(setter):
            try:
                setter(bool(checked))
            except Exception:
                pass

    def _on_sync_toggle_ui(self, checked: bool) -> None:
        """C3.4: чекбокс «Синхронизация» в панели MP3."""
        self._set_sync_edit_mode(bool(checked))

    def _on_reset_sync_points(self) -> None:
        """Сброс всех опорных точек (карта снова identity)."""
        if self.transport is not None:
            try:
                self.transport.set_sync_map(SyncMap())
            except Exception:
                pass
        self.minimap.set_sync_map(SyncMap())
        self._last_sync_point_index = -1
        self._update_mix_summary()

    # --- C3.3: пики Tab/MP3 на мини-карте и авто-оценка сдвига MP3 ---

    def _sync_peaks_to_minimap(self) -> None:
        """C3.3: передаёт огибающие пиков Tab/MP3 и сдвиг MP3 в мини-карту."""
        minimap = getattr(self, "minimap", None)
        if minimap is None:
            return
        tab_env = None
        mp3_env = None
        offset_ms = int(getattr(self, "mp3_offset_ms", 0) or 0)
        t = self.transport
        if t is not None:
            try:
                tab_env = getattr(t, "tab_peak_envelope", None)
                mp3_env = getattr(t, "mp3_peak_envelope", None)
                offset_ms = int(getattr(t, "mp3_offset_ms", offset_ms))
            except Exception:
                pass
        try:
            minimap.set_peak_envelopes(tab_env, mp3_env, offset_ms)
        except Exception:
            pass

    def _update_tab_peak_envelope(self) -> None:
        """C3.3: огибающая атак активной дорожки -> Transport и мини-карта."""
        t = self.transport
        if t is None:
            return
        try:
            total = self._tab_total_samples()
            env = tab_onsets_from_segments(
                self.segments, self.sample_starts, total, hop=DEFAULT_HOP
            )
            t.set_tab_peak_envelope(env)
        except Exception:
            pass
        self._sync_peaks_to_minimap()

    def _on_peaks_ready_ui(self) -> None:
        """C3.3: фоновая огибающая MP3 готова — обновляем полосу пиков."""
        self._sync_peaks_to_minimap()

    def _on_auto_align_mp3(self) -> None:
        """C3.3: авто-оценка и применение mp3_offset_ms по пикам атак."""
        t = self.transport
        if t is None or not getattr(t, "mp3_available", False):
            self.warn_lbl.setText(
                self._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
            )
            self.warn_banner.setVisible(True)
            return
        if getattr(t, "mp3_peak_envelope", None) is None:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_pending",
                    "Пики MP3 ещё считаются — повторите через секунду",
                    "MP3 peaks are still being computed — try again in a second",
                )
            )
            self.warn_banner.setVisible(True)
            return
        try:
            offset = t.auto_align_mp3_offset()
        except Exception:
            offset = None
        if offset is None:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_hint",
                    "Найти сдвиг по пикам атак (±15 с)",
                    "Align by attack peaks (±15 s)",
                )
            )
            self.warn_banner.setVisible(True)
            return
        self.mp3_offset_ms = int(offset)
        score = float(getattr(t, "last_auto_offset_score", 0.0) or 0.0)
        tpl = self._safe_tr(
            "sync_auto_offset_result", "Сдвиг MP3: {0:+d} мс", "MP3 offset: {0:+d} ms"
        )
        try:
            self.pos_lbl.setText(tpl.format(int(offset)))
        except Exception:
            self.pos_lbl.setText(f"{int(offset):+d} ms")
        if score < AUTO_OFFSET_LOW_SCORE:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_low",
                    "Слабое совпадение пиков — проверьте сдвиг вручную",
                    "Weak peak match — verify offset manually",
                )
            )
            self.warn_banner.setVisible(True)
        else:
            self.warn_banner.setVisible(False)
        self._sync_peaks_to_minimap()
        self._update_mix_summary()

    # --- C3.4: мгновенная проверка стыка на слух ---

    def _sync_point_tooltip_text(self, index: int) -> str:
        """Подпись точки «Такт N (мм:сс.д) ↔ MP3 мм:сс.д» из overlay (без падений)."""
        try:
            return str(self.minimap.sync_overlay.point_tooltip(int(index)))
        except Exception:
            return ""

    def _on_sync_point_released(self, index: int) -> None:
        """C3.4: точку отпустили — подпись в pos_lbl; при игре сразу перескакиваем."""
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return
        try:
            points = list(self.minimap.sync_overlay.sync_map.points)
        except Exception:
            points = []
        if not (0 <= idx < len(points)):
            return
        self._last_sync_point_index = idx
        text = self._sync_point_tooltip_text(idx)
        if text:
            self.pos_lbl.setText(text)
        t = self.transport
        if t is not None and getattr(t, "is_playing", False):
            try:
                t.seek_to_sample(int(points[idx].tab_sample))
            except Exception:
                pass

    def _on_check_sync_junction(self) -> None:
        """C3.4: «Проверить стык» — запускаем/переводим игру на опорную точку."""
        t = self.transport
        if t is None or not getattr(t, "mp3_available", False):
            self.warn_lbl.setText(
                self._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
            )
            self.warn_banner.setVisible(True)
            return
        try:
            points = list(self.minimap.sync_overlay.sync_map.points)
        except Exception:
            points = []
        idx = int(getattr(self, "_last_sync_point_index", -1) or -1)
        if not (0 <= idx < len(points)):
            idx = 0 if points else -1
        sample = int(points[idx].tab_sample) if idx >= 0 else 0
        try:
            t.seek_to_sample(sample)
        except Exception:
            pass
        if not getattr(t, "is_playing", False):
            try:
                t.play()
            except Exception:
                pass
        if idx >= 0:
            text = self._sync_point_tooltip_text(idx)
            if text:
                self.pos_lbl.setText(text)
        self._update_mix_summary()

    # --- C3.1: крупный баннер-подсказка и зум мини-карты ---

    def _sync_sync_banner(self) -> None:
        """Баннер-подсказка виден только в режиме редактирования синхронизации."""
        banner = getattr(self, "sync_banner", None)
        if banner is None:
            return
        if not getattr(self, "sync_edit_mode", False):
            banner.setVisible(False)
            return
        prefix = self._safe_tr("sync_banner_prefix", "Синхронизация", "Sync")
        # C3.4: понятные пошаговые подсказки вместо компактной строки
        steps = self._safe_tr(
            "sync_steps",
            "1. Нажмите «Авто-подгон» или совместите 1-й такт с началом музыки. "
            "2. При расхождении темпа поставьте точку на такте и подтяните волну MP3",
            "1. Press “Auto-fit” or align bar 1 with the music start. "
            "2. If the tempo drifts, place a point on the bar and drag the MP3 wave",
        )
        lbl = getattr(self, "sync_banner_lbl", None)
        if lbl is not None:
            lbl.setText(f"{prefix}: {steps}")
        banner.setVisible(True)

    def _sync_minimap_zoom_controls(self) -> None:
        """Панель зума видна только в режиме синхронизации; скроллбар — при зуме > 1."""
        zoom_bar = getattr(self, "minimap_zoom", None)
        scroll = getattr(self, "minimap_scroll", None)
        minimap = getattr(self, "minimap", None)
        active = bool(getattr(self, "sync_edit_mode", False))
        level = int(minimap.zoom_level()) if minimap is not None else 1
        if zoom_bar is not None:
            zoom_bar.setVisible(active)
            if active:
                zoom_bar.set_zoom(level)
        if scroll is not None and minimap is not None:
            show_scroll = active and level > 1
            if show_scroll:
                total = int(getattr(minimap, "_tab_total", 0) or 0)
                span = int(minimap.view_span_samples() or 0)
                scroll.blockSignals(True)
                try:
                    scroll.setRange(0, max(0, total - span))
                    scroll.setPageStep(max(1, span))
                    scroll.setSingleStep(max(1, span // 20))
                    scroll.setValue(int(minimap.view_start_sample()))
                finally:
                    scroll.blockSignals(False)
            scroll.setVisible(show_scroll)

    def _on_minimap_zoom_changed(self, level: int) -> None:
        if getattr(self, "minimap_zoom", None) is not None:
            self.minimap_zoom.set_zoom(int(level))
        self._sync_minimap_zoom_controls()

    def _on_zoom_bar_changed(self, level: int) -> None:
        if getattr(self, "minimap", None) is not None:
            self.minimap.set_zoom(int(level))
        self._sync_minimap_zoom_controls()

    def _on_minimap_view_changed(self, sample: int) -> None:
        scroll = getattr(self, "minimap_scroll", None)
        if scroll is None:
            return
        scroll.blockSignals(True)
        try:
            scroll.setValue(int(sample))
        finally:
            scroll.blockSignals(False)

    def _on_minimap_scrollbar_moved(self, value: int) -> None:
        if getattr(self, "minimap", None) is not None:
            self.minimap.set_view_start_sample(int(value))

    # --- Упражнения ---

    def _refresh_resume_button(self) -> None:
        items = self.ex_store.list_exercises()
        if not items:
            self.btn_resume.setVisible(False)
            return
        latest = items[0]
        short_name = latest.title if len(latest.title) <= 16 else (latest.title[:14] + "…")
        prefix = self._safe_tr("resume_prefix", "Продолжить", "Resume")
        self.btn_resume.setText(f"{prefix}: {short_name} ({latest.local_bpm} BPM)")
        self.btn_resume.setIcon(icon("play", "#a7f3d0", 14))
        self.btn_resume.setIconSize(QSize(14, 14))
        self.btn_resume.setMaximumWidth(250)
        self.btn_resume.setVisible(True)

    def _on_resume_latest(self) -> None:
        latest = self.ex_store.get_latest_exercise()
        if latest is not None:
            self._load_exercise_entity(latest)

    def _on_save_as_new_exercise(self) -> None:
        self.current_exercise = None
        self._on_save_exercise()

    def _on_delete_current_exercise(self) -> None:
        if self.current_exercise is None:
            return
        self.ex_store.delete_exercise(self.current_exercise.id)
        self.current_exercise = None
        self._refresh_resume_button()

    def _build_current_exercise(self, title: str, note: str = "") -> Exercise:
        s_beat = self.beat_offsets[0] if self.beat_offsets else 0.0
        e_beat = self.total_beats
        if self.loop_active and self.segments:
            s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
            e_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end), len(self.segments) - 1)
            s_beat = self.beat_offsets[s_idx]
            last_seg = self.segments[e_idx]
            e_beat = self.beat_offsets[e_idx] + last_seg.get("step_beats", last_seg["duration"])
        modes = ("full", "guide", "minus")
        ex_id = self.current_exercise.id if self.current_exercise else ""
        return Exercise(
            id=ex_id,
            title=title,
            source_path=self.current_tab_path,
            source_sha256=_sha256_file(self.current_tab_path),
            track_index=self.active_track_idx,
            pass_index=0,
            loop_start_beat=s_beat,
            loop_end_beat=e_beat,
            local_bpm=self.target_bpm,
            song_bpm=self.song_bpm,
            lead_in_bars=self.lead_in_bars,
            part_mode=modes[self.track_mix_mode],
            note=note,
        )

    def _on_save_exercise(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        default_title = (
            self.current_exercise.title
            if self.current_exercise
            else f"{self.title_lbl.text()} · {self.loop_m_start + 1}–{self.loop_m_end + 1}"
        )
        title, ok = QInputDialog.getText(
            self,
            self._safe_tr("btn_save", "Сохранить", "Save"),
            "Название:" if self.lang == "ru" else "Title:",
            text=default_title,
        )
        if not ok or not title.strip():
            return
        old_note = self.current_exercise.note if self.current_exercise else ""
        note, _ = QInputDialog.getText(
            self,
            "Заметка" if self.lang == "ru" else "Note",
            "На что обратить внимание:" if self.lang == "ru" else "What to focus on:",
            text=old_note,
        )
        ex = self._build_current_exercise(title.strip(), note.strip())
        self.current_exercise = self.ex_store.save_exercise(ex)
        self._refresh_resume_button()

    def _on_export_gsp(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        ex = self.current_exercise or self._build_current_exercise(self.title_lbl.text())
        path, _ = QFileDialog.getSaveFileName(self, "Export .gsp", f"{ex.title}.gsp", "Guitar Studio Exercise (*.gsp)")
        if path:
            self.ex_store.export_gsp(ex, path)

    def _on_import_gsp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open .gsp", "", "Guitar Studio Exercise (*.gsp)")
        if path:
            try:
                self._load_exercise_entity(self.ex_store.import_gsp(path))
            except Exception as exc:
                QMessageBox.critical(self, "Error", str(exc))

    def _load_exercise_entity(self, ex: Exercise) -> None:
        ok, reason = self.ex_store.verify_source(ex)
        src_path = ex.source_path
        if not ok:
            if QMessageBox.question(
                self,
                "Source check",
                f"{reason}\nLocate tab file manually?",
            ) != QMessageBox.Yes:
                return
            picked, _ = QFileDialog.getOpenFileName(self, "Select tab", "", SUPPORTED_FILTER)
            if not picked:
                return
            src_path = picked
        self._open_tab_path(src_path, keep_exercise=ex)

    # --- Открытие таба ---

    def _open_tab_path(self, path: str, keep_exercise: Exercise | None = None) -> None:
        if self.transport is not None:
            # Останавливаем и закрываем аудиопоток: старый Transport не должен публиковать
            # буферы старой песни в общий AudioOut после загрузки новой.
            self._stop_playback()
            # C1: освобождаем буферы (синтезатор + MP3) и mp3-поток ДО загрузки новой
            # песни — иначе пик RAM складывается из двух песен сразу.
            try:
                self.transport.release_buffers()
                self.transport.shutdown()
            except Exception:
                pass
        try:
            self.song_handle = open_gp_file(path, sample_rate=self.audio_out.sample_rate)
            self.current_tab_path = path
            self._current_tab_sha256 = compute_file_sha256(path)
            self.current_exercise = keep_exercise
            self._pending_play = False
            self._step_mode_active = False
            self._pitch_hint_shown = False
            self.transport = Transport(
                self.song_handle,
                self.audio_out,
                self.synth,
                song_ref=os.path.basename(path),
                storage_dir=self.storage.storage_dir,
                source_sha256=self._current_tab_sha256,
            )
            self.transport.set_sync_offset_ms(self.sync_offset_ms)
            song = self.song_handle.get_song()
            self._apply_tab_edits(song)
            if song.import_warnings:
                self.warn_lbl.setText("Внимание: " + " · ".join(song.import_warnings))
                self.warn_banner.setVisible(True)
            else:
                self.warn_banner.setVisible(False)
            self._wire_transport_mp3()
            self._wire_transport_pitch()
            self.mixer_panel.set_tracks(song.tracks)
            self.active_track_idx = keep_exercise.track_index if keep_exercise else 0
            self.current_seg_idx = 0
            # B5.2.1: новая песня — старая петля A-B больше не актуальна
            # (lead_in_bars сохраняется, Transport и виджеты синхронизируются ниже)
            self._reset_loop_for_new_song(song)
            self._bind_song_to_ui()

            if keep_exercise is not None and self.beat_offsets:
                s_idx = min(
                    range(len(self.beat_offsets)),
                    key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_start_beat),
                )
                e_idx = min(
                    range(len(self.beat_offsets)),
                    key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_end_beat),
                )
                self.loop_m_start = self.segments[s_idx].get("measure_idx", 0)
                self.loop_m_end = max(self.loop_m_start, self.segments[e_idx].get("measure_idx", 0))
                self.loop_active = True
                self.count_in_bars = clamp_count_in_bars(keep_exercise.lead_in_bars)
                self.lead_in_bars = self.count_in_bars
                self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
                self.target_bpm = max(20, min(260, int(keep_exercise.local_bpm)))
                self.track_mix_mode = {"full": 0, "guide": 1, "minus": 2}.get(keep_exercise.part_mode, 0)
                self._apply_mix_mode_to_track()
                self._update_speed_label()
                self._apply_transport_settings()
                self._jump_to_segment(s_idx)

            def _on_tracks_done(err: str | None) -> None:
                if err:
                    self._bg_status_text = f"Ошибка: {err}"
                else:
                    self._bg_status_text = self._safe_tr("ready_hint", "Готово", "Ready")
                QTimer.singleShot(0, lambda: self.pos_lbl.setText(self._bg_status_text))

            self._bg_status_text = "Подготовка дорожек…" if self.lang == "ru" else "Preparing tracks…"
            self.pos_lbl.setText(self._bg_status_text)
            self.transport.prepare_tracks_async(on_ready=_on_tracks_done)
            QTimer.singleShot(250, self._poll_bg_status)
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))

    def _poll_bg_status(self) -> None:
        if (
            self.transport is not None
            and getattr(self.transport, "is_rebuilding_buffer", False)
            and not self._bg_status_text.startswith("Ошибка")
        ):
            self.pos_lbl.setText("Подготовка звука…" if self.lang == "ru" else "Preparing audio…")
            QTimer.singleShot(200, self._poll_bg_status)
            return

        self.pos_lbl.setText(self._bg_status_text)

        if (
            self.transport is not None
            and not self.transport.is_ready
            and not self._bg_status_text.startswith("Ошибка")
        ):
            QTimer.singleShot(250, self._poll_bg_status)
            return

        if getattr(self, "_pending_play", False):
            self._pending_play = False
            if (
                self.transport is not None
                and not self.transport.is_playing
                and self.transport.is_ready
                and not getattr(self.transport, "is_rebuilding_buffer", False)
            ):
                self._on_toggle_play()

    # --- Микшер и режимы ---

    def _on_mixer_channel_changed(self, track_idx: int, volume: float, muted: bool, solo: bool) -> None:
        if self.transport is not None:
            self.transport.update_mixer_channel(track_idx, volume, muted, solo)

    def _on_leadin_toggled(self, checked: bool) -> None:
        """Legacy-обёртка: «подвод +1 такт» = 1 такт отсчёта (B5.4 — отдельный preroll)."""
        self._on_count_in_bars_selected(1 if checked else 0)
        self._sync_minimap_loop_visuals()

    def _on_cycle_mix_mode(self) -> None:
        self.track_mix_mode = (self.track_mix_mode + 1) % 3
        self._apply_mix_mode_to_track()

    def _on_cycle_metro_mode(self) -> None:
        self.metro_mode_idx = (self.metro_mode_idx + 1) % 3
        modes = ("all", "bar1", "off")
        self._update_mix_summary()
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], self.metro_vol_val / 100.0)

    def _on_metro_vol_changed(self, val: int) -> None:
        self.metro_vol_val = int(val)
        modes = ("all", "bar1", "off")
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], val / 100.0)

    def _apply_mix_mode_to_track(self) -> None:
        gains = (1.0, 0.30, 0.0)
        self._update_mix_summary()
        if self.transport is not None:
            self.transport.set_target_gain(gains[self.track_mix_mode])

    # --- Применение настроек транспорта ---

    def _apply_transport_settings(self) -> None:
        if self.transport is None or self.song_handle is None:
            return
        self.transport.target_track_idx = self.active_track_idx
        spd = max(0.10, min(2.5, self.target_bpm / float(max(20, self.reference_bpm))))
        song = self.song_handle.get_song()
        # B5.4: отсчёт/разгон — отдельный preroll-буфер; петля = ровно [A..B] без сдвига назад
        self.transport.set_count_in_settings(
            self.count_in_bars, self.count_in_mode, self.count_in_loop_mode
        )
        if self.loop_active:
            self.transport.set_loop_measures(self.loop_m_start, self.loop_m_end, speed_factor=spd)
        else:
            total = song.total_samples()
            old_loop = self.transport.loop
            was_same_whole = (
                old_loop is not None
                and old_loop.start_sample == 0
                and old_loop.end_sample == total
                and abs(old_loop.speed_factor - spd) < 1e-4
                and abs(self.transport.current_speed_factor - spd) < 1e-4
            )
            self.transport.loop = LoopRegion(
                0, total, speed_factor=spd, ramp_step=0.05, pre_roll_clicks=0
            )
            self.transport.current_speed_factor = spd
            if not was_same_whole:
                self.transport._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        modes = ("all", "bar1", "off")
        self.transport.set_metro_settings(modes[self.metro_mode_idx], self.metro_vol_val / 100.0)
        if getattr(self.transport, "is_rebuilding_buffer", False):
            QTimer.singleShot(150, self._poll_bg_status)

    def _get_measure_bpm(self, measure_idx: int) -> int:
        if self.song_handle is not None:
            song = self.song_handle.get_song()
            if song.tracks and 0 <= measure_idx < len(song.tracks[0].measures):
                return max(20, int(round(song.tracks[0].measures[measure_idx].tempo_bpm)))
        return 120

    # --- Зум ---

    def _change_zoom(self, delta: int) -> None:
        self.zoom_pct = max(30, min(125, self.zoom_pct + delta))
        self.scrolltrack.set_zoom(self.zoom_pct / 100.0)
        self.scrolltrack_b.set_zoom(self.zoom_pct / 100.0)

    def _on_auto_zoom(self) -> None:
        self.scrolltrack.set_auto_zoom_enabled(True)
        self.scrolltrack_b.set_auto_zoom_enabled(True)
        self.scrolltrack_b.set_auto_zoom_seconds(getattr(self.scrolltrack, "_auto_zoom_seconds", 5.0))
        self.zoom_pct = int(round(self.scrolltrack.zoom_factor * 100))
        if self.lang == "ru":
            self.pos_lbl.setText(f"Авто-масштаб ({self.zoom_pct}%)")
        else:
            self.pos_lbl.setText(f"Auto zoom ({self.zoom_pct}%)")

    # --- Проверка банка ---

    def _check_soundfont_status(self) -> None:
        if not self.synth._has_valid_sf2():
            self.warn_lbl.setText(
                "Внешний .sf2 SoundFont не загружен — используется встроенный синтезатор (настройте в разделе Звук)."
            )
            self.warn_banner.setVisible(True)

    def _on_listen_play_toggled(self, checked: bool) -> None:
        self.listen_play_mode = bool(checked)
        self._last_listen_play_pass = -1
        self._update_mix_summary()
        if not self.listen_play_mode:
            self._apply_mix_mode_to_track()

    def _on_fret_preview_click(self, _st: int, _fr: int) -> None:
        if self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (
                (self.sample_starts[self.current_seg_idx + 1] - s0)
                if (self.current_seg_idx + 1) < len(self.sample_starts)
                else 20000
            )
            self.transport.preview_segment_notes(s0, dur)

    # --- Скроллинг мышью ---

    def _start_scrub(self, direction: int) -> None:
        if not self.segments or not self.beat_offsets:
            return
        if self.transport and self.transport.is_playing:
            self._stop_playback()
        self._scrub_dir = direction
        self._scrub_beat = self.beat_offsets[self.current_seg_idx]
        self._scrub_last_t = time.perf_counter()
        self._scrub_timer.start()

    def _on_scrub_tick(self) -> None:
        if self._scrub_dir == 0 or not self.segments:
            self._scrub_timer.stop()
            return
        now = time.perf_counter()
        dt = min(0.05, now - self._scrub_last_t)
        self._scrub_last_t = now
        self._scrub_beat = max(
            0.0,
            min(
                self.total_beats,
                self._scrub_beat + self._scrub_dir * (self.target_bpm / 60.0) * 1.4 * dt,
            ),
        )
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - self._scrub_beat))
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self._scrub_beat)
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.show_paused(self.target_bpm, self._scrub_beat)
        if changed:
            seg = self.segments[idx]
            nxt = next(
                (self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]),
                [],
            )
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))

    def _stop_scrub(self) -> None:
        self._scrub_dir = 0
        self._scrub_timer.stop()
        if self.transport is not None and self.sample_starts:
            self.transport.seek_to_sample(self.sample_starts[self.current_seg_idx])

    # --- Настройки ---

    def _on_open_settings(self) -> None:
        dlg = SettingsDialog(self.storage, self.audio_cfg, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.installed_bank_path:
            if self.transport is not None:
                self._stop_playback()
            self.synth.set_user_bank(dlg.installed_bank_path)
            if self.transport is not None:
                self.transport.clear_cache()
        if dlg.selected_device:
            dev_name, api_name, _sr = dlg.selected_device
            if dev_name != self.audio_cfg.get("device_name") or api_name != self.audio_cfg.get("hostapi"):
                if self.transport is not None:
                    self._stop_playback()
                self.audio_out.stop()  # страховка: старый OutputStream не должен остаться живым
                bs = int(self.audio_cfg.get("blocksize", 512))
                self.audio_out = AudioOut(device_name=dev_name, blocksize=bs, hostapi=api_name)
                self.storage.save_audio_settings(dev_name, api_name, self.audio_out.sample_rate, bs)
                self.audio_cfg = self.storage.load_audio_settings()
                if self.song_handle is not None:
                    self.song_handle.rebuild_for_samplerate(self.audio_out.sample_rate)
                    self._bind_song_to_ui()
                    if self.transport is not None:
                        self.transport.audio = self.audio_out
                        self.transport.clear_cache()
                if self.lang == "ru":
                    self.pos_lbl.setText("Устройство изменено — проверьте синхронизацию курсора")
                else:
                    self.pos_lbl.setText("Device changed — please re-check cursor sync")

    def _on_open_donate_dialog(self) -> None:
        import webbrowser

        donate_url = "https://donatepay.ru/don/1547978"
        msg = QMessageBox(self)
        msg.setWindowTitle("Support Guitar Practice Studio")
        msg.setIcon(QMessageBox.Information)
        msg.setTextFormat(Qt.RichText)
        msg.setTextInteractionFlags(Qt.TextBrowserInteraction)
        msg.setText(
            "<b>Спасибо, что пользуетесь Guitar Practice Studio!</b><br><br>"
            "Проект распространяется под GNU AGPL-3.0. Поддержать разработку можно через <b>DonatePay</b>:<br><br>"
            f"<a href='{donate_url}'>{donate_url}</a>"
        )
        btn_open = msg.addButton("Открыть DonatePay", QMessageBox.AcceptRole)
        btn_copy = msg.addButton("Скопировать URL", QMessageBox.ActionRole)
        msg.addButton("Закрыть", QMessageBox.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_open:
            if not webbrowser.open(donate_url):
                QDesktopServices.openUrl(QUrl(donate_url))
        elif clicked == btn_copy:
            QApplication.clipboard().setText(donate_url)
            self.pos_lbl.setText(f"Скопировано: {donate_url}")

    def _on_open_tab(self) -> None:
        start_dir = self.storage.get_default_tabs_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, self._safe_tr("open_tab", "Открыть таб…", "Open tab…"), start_dir, SUPPORTED_FILTER
        )
        if path:
            self.storage.set_default_tabs_dir(os.path.dirname(path))
            self._open_tab_path(path, keep_exercise=None)

    def _on_show_demos_menu(self) -> None:
        menu = QMenu(self)
        submenus: dict[str, QMenu] = {}
        for demo_id, category, title, bpm in DEMO_CATALOG:
            if category not in submenus:
                submenus[category] = menu.addMenu(icon("music", "#f5eee6", 15), category)
            act = submenus[category].addAction(f"{title} ({int(bpm)} BPM)")
            act.triggered.connect(lambda _=False, did=demo_id: self._load_builtin_demo(did))
        menu.exec(self.btn_demos.mapToGlobal(self.btn_demos.rect().bottomLeft()))

    def _load_builtin_demo(self, demo_id: str) -> None:
        if self.transport is not None:
            self._stop_playback()
            # C1: освобождаем буферы (синтезатор + MP3) до загрузки новой песни
            try:
                self.transport.release_buffers()
                self.transport.shutdown()
            except Exception:
                pass
        self.song_handle = create_builtin_demo_handle(demo_id, sample_rate=self.audio_out.sample_rate)
        self.current_tab_path = ""
        self._current_tab_sha256 = ""
        self.current_exercise = None
        self._pending_play = False
        self._step_mode_active = False
        self._pitch_hint_shown = False
        self.transport = Transport(
            self.song_handle,
            self.audio_out,
            self.synth,
            song_ref=f"demo_{demo_id}",
            storage_dir=self.storage.storage_dir,
            source_sha256="",
        )
        self.transport.set_sync_offset_ms(self.sync_offset_ms)
        song = self.song_handle.get_song()
        self._wire_transport_mp3()
        self._wire_transport_pitch()
        self.mixer_panel.set_tracks(song.tracks)
        self.active_track_idx = 0
        self.current_seg_idx = 0
        # B5.2.1: новая демо-песня — старая петля A-B больше не актуальна
        self._reset_loop_for_new_song(song)
        self._bind_song_to_ui()
        self._bg_status_text = self._safe_tr("ready_hint", "Готово", "Ready")
        self.transport.prepare_tracks_async(on_ready=lambda _err: None)
        QTimer.singleShot(250, self._poll_bg_status)

    def _reset_loop_for_new_song(self, song) -> None:
        """B5.2.1: новая песня — старая петля A-B больше не актуальна.

        Выключает петлю и ставит границы в безопасный диапазон новой песни.
        Пользовательскую настройку lead_in_bars НЕ трогаем — она сохраняется
        между песнями. Синхронизацию с Transport и виджетами петли выполняют
        _apply_transport_settings() и _sync_minimap_loop_visuals(), которые
        вызываются ниже из _bind_song_to_ui().
        """
        tracks = getattr(song, "tracks", None)
        total_measures = len(tracks[0].measures) if tracks else 0
        self.loop_active = False
        self.loop_m_start, self.loop_m_end = reset_loop_bounds(total_measures)

    # --- Привязка песни к UI ---

    def _bind_song_to_ui(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        self.song_bpm = self._get_measure_bpm(0)
        self.reference_bpm = self.song_bpm
        self.target_bpm = self.song_bpm
        self.title_lbl.setText(song.title or "Untitled")
        self.track_combo.blockSignals(True)
        self.track_combo.clear()
        for tr_obj in song.tracks:
            self.track_combo.addItem(f"{tr_obj.index + 1}. {tr_obj.name}")
        self.active_track_idx = min(self.active_track_idx, max(0, len(song.tracks) - 1))
        self.track_combo.setCurrentIndex(self.active_track_idx)
        self.track_combo.blockSignals(False)

        self.track_b_combo.blockSignals(True)
        self.track_b_combo.clear()
        self.track_b_combo.addItem("— Нет —" if self.lang == "ru" else "— None —", -1)
        for tr_obj in song.tracks:
            self.track_b_combo.addItem(f"{tr_obj.index + 1}. {tr_obj.name}", tr_obj.index)
        self._pick_default_track_b(song)
        self.track_b_combo.blockSignals(False)

        self._update_speed_label()
        self._refresh_track_view()
        self._apply_transport_settings()
        self._update_guitar_hud_idle()

    def _pick_default_track_b(self, song) -> None:
        if len(song.tracks) < 2:
            self.active_track_b_idx = None
            self.track_b_combo.setCurrentIndex(0)
            return
        role_a = (
            song.tracks[self.active_track_idx].instrument_role
            if 0 <= self.active_track_idx < len(song.tracks)
            else ""
        )
        chosen = None
        if role_a == "drums":
            for t in song.tracks:
                if t.index != self.active_track_idx and t.instrument_role != "drums":
                    chosen = t.index
                    break
        else:
            for t in song.tracks:
                if t.instrument_role == "drums":
                    chosen = t.index
                    break
            if chosen is None:
                for t in song.tracks:
                    if t.index != self.active_track_idx and t.instrument_role == "bass":
                        chosen = t.index
                        break
            if chosen is None:
                chosen = next((t.index for t in song.tracks if t.index != self.active_track_idx), None)
        if chosen is None:
            self.active_track_b_idx = None
            self.track_b_combo.setCurrentIndex(0)
        else:
            self.active_track_b_idx = chosen
            pos = self.track_b_combo.findData(chosen)
            self.track_b_combo.setCurrentIndex(pos if pos >= 0 else 0)

    def _on_track_b_changed(self, combo_idx: int) -> None:
        if self.song_handle is None:
            return
        val = self.track_b_combo.itemData(combo_idx)
        new_idx = int(val) if (val is not None and int(val) >= 0) else None
        if new_idx is not None and new_idx == self.active_track_idx:
            new_idx = None
            self.track_b_combo.blockSignals(True)
            self.track_b_combo.setCurrentIndex(0)
            self.track_b_combo.blockSignals(False)
        self.active_track_b_idx = new_idx
        self._refresh_track_b_view()

    # --- Обновление дорожек ---

    def _string_labels_for(self, track) -> list[str]:
        """Подписи струн дорожки: ударные — раскладка барабанов, остальные —
        реальный строй из track.tuning (пусто/меньше 4 струн → стандартный E-A-D-G-B-E)."""
        if getattr(track, "instrument_role", "") == "drums":
            return ["1 BD", "2 SD", "3 HH", "4 OH", "5 T1", "6 T2"]
        pc = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        tuning: list[int] = []
        for v in (getattr(track, "tuning", ()) or ()):
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            if 12 <= iv <= 96:
                tuning.append(iv)
        if len(tuning) < 4:
            tuning = [64, 59, 55, 50, 45, 40]
        tuning = tuning[:7]
        return [f"{i + 1} {pc[midi % 12]}" for i, midi in enumerate(tuning)]

    def _refresh_track_view(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        if not song.tracks:
            return
        tr_obj = song.tracks[self.active_track_idx]
        self.segments, self.beat_offsets, self.sample_starts = track_to_view_segments(song, tr_obj)
        if self.segments:
            last_seg = self.segments[-1]
            self.total_beats = self.beat_offsets[-1] + last_seg.get("step_beats", last_seg["duration"])
        else:
            self.total_beats = 0.0
        # B5.3: секции песни (Intro/Verse/Chorus) — плашки над мини-картой, нормализованные по длительности
        self.minimap.set_song_data(
            self.segments,
            sections_to_minimap(song, tr_obj, self.segments, self.sample_starts),
            lang=self.lang,
        )
        # C3.4: сетка тактов для рисок и подписей «Т.N»/«B.N» на мини-карте
        measures = list(getattr(tr_obj, "measures", None) or [])
        try:
            self.minimap.set_measure_grid(
                [int(m.start_sample) for m in measures],
                [int(m.index) + 1 for m in measures],
                sample_rate=int(getattr(song, "sample_rate", 48000) or 48000),
            )
        except Exception:
            pass
        self.scrolltrack.set_string_labels(self._string_labels_for(tr_obj))
        if hasattr(self, "fretboard"):
            self.fretboard.set_tuning(tr_obj.tuning)
            # C3.2: отметка каподастра на грифе (0 = без каподастра)
            self.fretboard.set_capo(int(getattr(tr_obj, "capo", 0) or 0))
        self.scrolltrack.set_window([
            (self.beat_offsets[i], s["pos"], s["duration"], s.get("tech", {}))
            for i, s in enumerate(self.segments)
        ])
        self.scrolltrack.set_auto_zoom_enabled(True)
        self.zoom_pct = int(round(self.scrolltrack.zoom_factor * 100))
        self._render_at_segment(min(self.current_seg_idx, max(0, len(self.segments) - 1)))
        self._refresh_track_b_view()
        self._sync_minimap_loop_visuals()
        self._sync_sync_overlay_from_transport()
        self._update_tab_peak_envelope()

    def _apply_tab_edits(self, song) -> None:
        if not self.current_tab_path:
            return
        edits = self.tab_edit_store.load(self.current_tab_path)
        if not edits:
            return

        applied = 0
        skipped_sha = 0
        skipped_other = 0

        for e in edits:
            if e.source_sha256 and e.source_sha256 != self._current_tab_sha256:
                skipped_sha += 1
                continue
            try:
                if not (0 <= e.track < len(song.tracks)):
                    skipped_other += 1
                    continue
                tr = song.tracks[e.track]
                if not (0 <= e.measure < len(tr.measures)):
                    skipped_other += 1
                    continue
                m = tr.measures[e.measure]
                if not (0 <= e.beat < len(m.beats)):
                    skipped_other += 1
                    continue
                b = m.beats[e.beat]
                if not (0 <= e.note < len(b.notes)):
                    skipped_other += 1
                    continue
                n = b.notes[e.note]

                if int(n.string) != e.orig_string or int(n.fret) != e.orig_fret:
                    found = None
                    for b2 in m.beats:
                        for n2 in b2.notes:
                            if (
                                int(n2.start_sample) == e.start_sample
                                and int(n2.string) == e.orig_string
                                and int(n2.fret) == e.orig_fret
                            ):
                                found = n2
                                break
                        if found is not None:
                            break
                    if found is None:
                        skipped_other += 1
                        continue
                    n = found

                n.string = e.new_string
                n.fret = e.new_fret
                applied += 1
            except Exception:
                skipped_other += 1
                continue

        if applied or skipped_sha or skipped_other:
            if self.lang == "en":
                parts = []
                if applied:
                    parts.append(f"applied {applied}")
                if skipped_sha:
                    parts.append(f"version mismatch {skipped_sha}")
                if skipped_other:
                    parts.append(f"not found {skipped_other}")
                msg = "Tab edits: " + ", ".join(parts)
            else:
                parts = []
                if applied:
                    parts.append(f"применено {applied}")
                if skipped_sha:
                    parts.append(f"пропущено по версии {skipped_sha}")
                if skipped_other:
                    parts.append(f"не найдено {skipped_other}")
                msg = "Правки нот: " + ", ".join(parts)
            self._bg_status_text = msg
            print(msg)

    def _find_note_coords(self, song, track_idx: int, note_obj):
        if not (0 <= track_idx < len(song.tracks)):
            return None
        tr = song.tracks[track_idx]
        for mi, m in enumerate(tr.measures):
            for bi, b in enumerate(m.beats):
                for ni, n in enumerate(b.notes):
                    if n is note_obj:
                        return (track_idx, mi, bi, ni)
        return None

    def _on_edit_note_dialog(
        self, segments_list: list, seg_idx: int, string: int, fret: int, track_idx: int | None
    ) -> None:
        if self.song_handle is None or track_idx is None:
            return
        if not (0 <= seg_idx < len(segments_list)):
            return
        song = self.song_handle.get_song()
        seg = segments_list[seg_idx]
        note_refs = seg.get("note_refs", [])
        target_note = None
        for n in note_refs:
            if int(n.string) == int(string) and int(n.fret) == int(fret):
                target_note = n
                break
        if target_note is None:
            return
        coords = self._find_note_coords(song, track_idx, target_note)
        if coords is None:
            return
        ti, mi, bi, ni = coords

        orig_string = int(target_note.string)
        orig_fret = int(target_note.fret)
        start_sample = int(target_note.start_sample)

        new_string, ok1 = QInputDialog.getInt(self, "Струна", "Струна (1–6):", orig_string, 1, 6)
        if not ok1:
            return
        new_fret, ok2 = QInputDialog.getInt(self, "Лад", "Лад (0–24):", orig_fret, 0, 24)
        if not ok2:
            return

        target_note.string = new_string
        target_note.fret = new_fret

        edit = TabEdit(
            source_sha256=self._current_tab_sha256,
            track=ti,
            measure=mi,
            beat=bi,
            note=ni,
            orig_string=orig_string,
            orig_fret=orig_fret,
            new_string=new_string,
            new_fret=new_fret,
            start_sample=start_sample,
        )
        self.tab_edit_store.add(self.current_tab_path, edit)

        self._refresh_track_view()
        self._refresh_track_b_view()
        if self.transport is not None:
            self.transport.clear_cache()
            QTimer.singleShot(250, self._poll_bg_status)
        self.pos_lbl.setText(f"Нота изменена: струна {new_string}, лад {new_fret}")

    def _refresh_track_b_view(self) -> None:
        if self.song_handle is None:
            self.scrolltrack_b.setVisible(False)
            return
        song = self.song_handle.get_song()
        if self.active_track_b_idx is None or not (0 <= self.active_track_b_idx < len(song.tracks)):
            self.segments_b = []
            self.beat_offsets_b = []
            self.sample_starts_b = []
            self.scrolltrack_b.setVisible(False)
            if not self.guitar_mode:
                self.scrolltrack.setMinimumHeight(340)
            return

        tr_b = song.tracks[self.active_track_b_idx]
        self.segments_b, self.beat_offsets_b, self.sample_starts_b = track_to_view_segments(song, tr_b)
        self.current_seg_b_idx = 0

        self.scrolltrack_b.set_string_labels(self._string_labels_for(tr_b))

        self.scrolltrack_b.set_window([
            (self.beat_offsets_b[i], s["pos"], s["duration"], s.get("tech", {}))
            for i, s in enumerate(self.segments_b)
        ])
        if getattr(self.scrolltrack, "_auto_zoom_enabled", True):
            self.scrolltrack_b.set_auto_zoom_enabled(True)
            self.scrolltrack_b.set_auto_zoom_seconds(getattr(self.scrolltrack, "_auto_zoom_seconds", 5.0))
        else:
            self.scrolltrack_b.set_zoom(self.scrolltrack.zoom_factor)
        self.scrolltrack_b.set_position(self.scrolltrack.current_beat, self.scrolltrack.bpm, snap=True)
        self.scrolltrack_b.setVisible(not self.guitar_mode)
        if not self.guitar_mode:
            self.scrolltrack.setMinimumHeight(210)
            self.scrolltrack_b.setMinimumHeight(210)

    # --- Мини-карта / луп ---

    def _sync_minimap_loop_visuals(self) -> None:
        # Подсветка кнопок A/B
        for btn in (self.btn_loop_a, self.btn_loop_b):
            btn.setProperty("loopActive", bool(self.loop_active))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        if not self.segments:
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(0.0, 0.0, False)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(0.0, 0.0, False)
            return

        if not self.loop_active:
            self.minimap.set_state(self.current_seg_idx, 0, None)
            self.loop_status_lbl.setText(self._safe_tr("loop_whole", "Вся композиция", "Whole song"))
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(0.0, 0.0, False)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(0.0, 0.0, False)
            return

        s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
        e_idx = next(
            (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end),
            len(self.segments),
        )
        self.minimap.set_state(self.current_seg_idx, s_idx, e_idx)

        # Подсветка зоны на дорожках (если метод поддержан виджетом)
        try:
            start_beat = self.beat_offsets[s_idx] if s_idx < len(self.beat_offsets) else 0.0
            end_beat = self.beat_offsets[e_idx] if e_idx < len(self.beat_offsets) else self.total_beats
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(start_beat, end_beat, True)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(start_beat, end_beat, True)
        except Exception:
            pass

        bar_w = "Bars" if self.lang == "en" else "Такты"
        self.loop_status_lbl.setText(
            f"{bar_w} {self.loop_m_start + 1}–{self.loop_m_end + 1}{self._count_in_suffix()}"
        )

    def _on_minimap_loop_range(self, seg_a: int, seg_b: int) -> None:
        """B5.3: перетаскивание в теле мини-карты задаёт петлю A–B по тактам."""
        if not self.segments:
            return
        a = max(0, min(int(seg_a), len(self.segments) - 1))
        b = max(0, min(int(seg_b), len(self.segments) - 1))
        if b < a:
            a, b = b, a
        m_first = int(self.segments[a].get("measure_idx", 0))
        m_last = int(self.segments[b].get("measure_idx", 0))
        self.loop_m_start = m_first
        self.loop_m_end = max(m_first, m_last)
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_set_loop_a(self) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        self.loop_m_start = cur_m
        if not self.loop_active or self.loop_m_end < cur_m:
            self.loop_m_end = min(self.segments[-1].get("measure_idx", 0), cur_m + 3)
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_set_loop_b(self) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        if not self.loop_active:
            self.loop_m_start = max(0, cur_m - 3)
            self.loop_m_end = cur_m
        elif cur_m < self.loop_m_start:
            self.loop_m_end = self.loop_m_start
            self.loop_m_start = cur_m
        else:
            self.loop_m_end = cur_m
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_clear_loop(self) -> None:
        self.loop_active = False
        self.reference_bpm = self.song_bpm
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    # --- Темп и WSOLA ---

    def _change_bpm(self, delta: int) -> None:
        self._set_bpm(self.target_bpm + delta)

    def _set_bpm(self, bpm_val: int) -> None:
        self.target_bpm = max(20, min(260, int(bpm_val)))
        self._update_speed_label()
        self._apply_transport_settings()
        self._maybe_show_pitch_hint()
        self._update_guitar_hud_idle()

    def _speed_text(self, eff_bpm: int, orig_bpm: int, song_bpm: int) -> str:
        pct = int(round((eff_bpm / float(max(20, orig_bpm))) * 100))
        base = f"{eff_bpm} / {song_bpm} BPM ({pct}%)"
        if pct != 100:
            eng = getattr(self.transport, "_last_stretch_engine", "none") if self.transport else "none"
            if eng == "wsola":
                base += " · WSOLA (тон сохранён)" if self.lang == "ru" else " · WSOLA (pitch preserved)"
            else:
                base += " · resample (тон изменён)" if self.lang == "ru" else " · resample (pitch changes)"
        return base

    def _update_speed_label(self) -> None:
        self.speed_lbl.setText(self._speed_text(self.target_bpm, self.reference_bpm, self.song_bpm))

    def _update_speed_tooltip(self) -> None:
        if self.lang == "ru":
            self.speed_lbl.setToolTip(
                "Замедление с сохранением тона (WSOLA) применяется только к петле ≤20 сек.\n"
                "Для всего трека используется быстрый resample — тон меняется.\n\n"
                "Как: [ A ] [ B ] выделить петлю → ½ или -5 → WSOLA."
            )
        else:
            self.speed_lbl.setToolTip(
                "Pitch-preserving slowdown (WSOLA) applies only to loops ≤20s.\n"
                "Full track uses fast resample — pitch changes.\n\n"
                "How: [ A ] [ B ] select loop → ½ or -5 → WSOLA."
            )

    def _loop_duration_sec(self) -> float:
        if not self.loop_active or not self.segments or self.song_handle is None:
            return 999.0
        try:
            song = self.song_handle.get_song()
            s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
            e_idx = next(
                (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end),
                len(self.segments),
            )
            start_s = self.sample_starts[s_idx] if s_idx < len(self.sample_starts) else 0
            if e_idx < len(self.sample_starts):
                end_s = self.sample_starts[e_idx]
            else:
                end_s = song.total_samples()
            return max(0.0, (end_s - start_s) / float(song.sample_rate))
        except Exception:
            return 999.0

    def _maybe_show_pitch_hint(self) -> None:
        if self._pitch_hint_shown:
            return
        if abs(self.target_bpm - self.reference_bpm) < 1:
            return
        if self.loop_active and self._loop_duration_sec() <= 20.0:
            return
        self._pitch_hint_shown = True
        if self.lang == "ru":
            self.pos_lbl.setText(
                "Тон сохраняется только на петле ≤20 сек. Выделите петлю [A]...[B] для честного замедления."
            )
        else:
            self.pos_lbl.setText(
                "Pitch is preserved only on loop ≤20s. Select a loop [A]...[B] for pitch-preserving slowdown."
            )

    # --- Рендер и навигация ---

    def _render_at_segment(self, idx: int, preview_sound: bool = False) -> None:
        if not self.segments:
            return
        self.current_seg_idx = max(0, min(idx, len(self.segments) - 1))
        seg = self.segments[self.current_seg_idx]
        nxt = (
            []
            if self.guitar_mode
            else next(
                (
                    self.segments[j]["pos"]
                    for j in range(self.current_seg_idx + 1, len(self.segments))
                    if self.segments[j]["pos"]
                ),
                [],
            )
        )
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
        if preview_sound and self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (
                (self.sample_starts[self.current_seg_idx + 1] - s0)
                if (self.current_seg_idx + 1) < len(self.sample_starts)
                else 20000
            )
            self.transport.preview_segment_notes(s0, dur)
        self._update_guitar_hud_idle()

    def _jump_to_segment(self, idx: int) -> None:
        if not self.segments or self.transport is None:
            return
        idx = max(0, min(idx, len(self.segments) - 1))
        self._render_at_segment(idx, preview_sound=True)
        self.transport.seek_to_sample(self.sample_starts[idx])

    def _on_scrolltrack_seek(self, target_beat: float) -> None:
        if self.beat_offsets:
            idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - target_beat))
            self._jump_to_segment(idx)

    def _on_scrolltrack_b_seek(self, target_beat: float) -> None:
        if self.sample_starts_b:
            idx_b = min(range(len(self.sample_starts_b)), key=lambda i: abs(self.beat_offsets_b[i] - target_beat))
            if self.beat_offsets:
                idx_a = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - target_beat))
                self._jump_to_segment(idx_a)
            elif self.transport is not None:
                if self.transport.is_playing:
                    self._stop_playback()
                self.transport.seek_to_sample(self.sample_starts_b[idx_b])
                self.scrolltrack_b.show_paused(self.target_bpm, target_beat)
                self.scrolltrack.show_paused(self.target_bpm, target_beat)

    def _on_scrolltrack_note_clicked(self, beat: float, string: int, fret: int) -> None:
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - beat)) if self.beat_offsets else 0
        seg = self.segments[idx] if self.segments else {}
        tech = seg.get("tech", {}).get(f"{string}:{fret}", "")
        tech_txt = f" · {tech}" if tech else ""
        if self.lang == "en":
            self.pos_lbl.setText(f"Note: string {string}, fret {fret}{tech_txt}")
        else:
            self.pos_lbl.setText(f"Нота: струна {string}, лад {fret}{tech_txt}")

    def _on_scrolltrack_note_context_menu(self, beat: float, string: int, fret: int, global_pos) -> None:
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - beat)) if self.beat_offsets else 0
        seg = self.segments[idx] if self.segments else {}
        tech = seg.get("tech", {}).get(f"{string}:{fret}", "")
        tech_txt = f" · {tech}" if tech else ""

        menu = QMenu(self)
        a_edit = menu.addAction(icon("pencil", "#f5eee6", 15), "Изменить струну/лад…")
        a_edit.triggered.connect(lambda: self._on_edit_note_dialog(self.segments, idx, string, fret, self.active_track_idx))
        a_mark = menu.addAction(icon("flag", "#fbbf24", 15), "Пометить как сложное место")
        a_mark.triggered.connect(lambda: (self._jump_to_segment(idx), self._on_mark_hard_spot()))
        a_loop = menu.addAction(icon("repeat", "#f5eee6", 15), f"Залупить с такта {seg.get('measure_idx', 0) + 1}")
        a_loop.triggered.connect(lambda: (self._jump_to_segment(idx), self._on_set_loop_a()))
        menu.addSeparator()
        copy_txt = f"Струна {string}, лад {fret}{tech_txt}" if self.lang == "ru" else f"String {string}, fret {fret}{tech_txt}"
        a_copy = menu.addAction(icon("copy", "#f5eee6", 15), f"Скопировать: {copy_txt}")
        a_copy.triggered.connect(
            lambda: (QApplication.clipboard().setText(copy_txt), self.pos_lbl.setText(f"Скопировано: {copy_txt}"))
        )
        a_clear = menu.addAction(icon("x", "#f5eee6", 15), "Снять выделение")
        a_clear.triggered.connect(self.scrolltrack.clear_selection)
        menu.exec(global_pos)

    def _on_scrolltrack_b_note_context_menu(self, beat: float, string: int, fret: int, global_pos) -> None:
        idx = min(range(len(self.beat_offsets_b)), key=lambda i: abs(self.beat_offsets_b[i] - beat)) if self.beat_offsets_b else 0
        seg = self.segments_b[idx] if self.segments_b else {}
        menu = QMenu(self)
        a_edit = menu.addAction(icon("pencil", "#f5eee6", 15), "Изменить струну/лад…")
        a_edit.triggered.connect(
            lambda: self._on_edit_note_dialog(self.segments_b, idx, string, fret, self.active_track_b_idx)
        )
        a_loop = menu.addAction(icon("repeat", "#f5eee6", 15), f"Залупить с такта {seg.get('measure_idx', 0) + 1}")
        a_loop.triggered.connect(lambda: (self._on_scrolltrack_seek(beat), self._on_set_loop_a()))
        menu.addSeparator()
        copy_txt = f"Струна {string}, лад {fret}" if self.lang == "ru" else f"String {string}, fret {fret}"
        a_copy = menu.addAction(icon("copy", "#f5eee6", 15), f"Скопировать: {copy_txt}")
        a_copy.triggered.connect(
            lambda: (QApplication.clipboard().setText(copy_txt), self.pos_lbl.setText(f"Скопировано: {copy_txt}"))
        )
        a_clear = menu.addAction(icon("x", "#f5eee6", 15), "Снять выделение")
        a_clear.triggered.connect(self.scrolltrack_b.clear_selection)
        menu.exec(global_pos)

    def _step_measure(self, delta: int) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        first_in_cur = next(
            (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == cur_m),
            self.current_seg_idx,
        )
        if delta < 0:
            target_idx = (
                first_in_cur
                if self.current_seg_idx > first_in_cur
                else next(
                    (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == max(0, cur_m - 1)),
                    0,
                )
            )
        else:
            target_idx = next(
                (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= cur_m + 1),
                len(self.segments) - 1,
            )
        self._jump_to_segment(target_idx)

    def _on_track_changed(self, idx: int) -> None:
        if idx >= 0:
            self.active_track_idx = idx
            if self.active_track_b_idx == idx:
                self.active_track_b_idx = None
                self.track_b_combo.blockSignals(True)
                self.track_b_combo.setCurrentIndex(0)
                self.track_b_combo.blockSignals(False)
            self._refresh_track_view()
            if self.transport is not None:
                self.transport.target_track_idx = idx
                self.transport.audio.set_track_gains(self.transport._compute_effective_gains())

    # --- Step-режим ---

    def _on_step_play(self) -> None:
        if self.transport is None or not self.segments:
            return
        if self.transport.is_playing:
            self._stop_playback()
            return
        if not self.transport.is_ready:
            self.pos_lbl.setText("Подготовка дорожек…" if self.lang == "ru" else "Preparing tracks…")
            return

        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        self.loop_active = True
        self.loop_m_start = cur_m
        self.loop_m_end = cur_m
        self.reference_bpm = self._get_measure_bpm(cur_m)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()

        self._step_mode_active = False
        self._on_toggle_play()

        self._step_mode_active = True
        self._step_start_measure = cur_m
        self._step_loops_at_start = 0

        if self.lang == "ru":
            self.pos_lbl.setText(f"Шаг: такт {cur_m + 1}")
        else:
            self.pos_lbl.setText(f"Step: bar {cur_m + 1}")

    # --- Play/Stop ---

    def _on_toggle_play(self) -> None:
        if self.transport is None:
            return
        if self.transport.is_playing:
            self._stop_playback()
        else:
            if not self.transport.is_ready:
                msg = self._bg_status_text if getattr(self, "_bg_status_text", "") else ""
                if msg.startswith("Ошибка") or msg.startswith("Error"):
                    self.pos_lbl.setText(msg)
                else:
                    self.pos_lbl.setText("Подготовка дорожек…" if self.lang == "ru" else "Preparing tracks…")
                return
            if getattr(self.transport, "is_rebuilding_buffer", False):
                self._pending_play = True
                self.pos_lbl.setText("Подготовка звука…" if self.lang == "ru" else "Preparing audio…")
                QTimer.singleShot(200, self._poll_bg_status)
                return
            self._apply_transport_settings()
            cur_b = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            self.scrolltrack.set_position(cur_b, self.target_bpm, snap=True)
            if self.scrolltrack_b.isVisible():
                self.scrolltrack_b.set_position(cur_b, self.target_bpm, snap=True)
            self.transport.play()
            is_playing = self.transport.is_playing
            self._play_ui_active = is_playing
            self._set_play_button_visual(is_playing)
            if is_playing:
                self.perf.begin(time.perf_counter())
            self._sync_ui_timer()

    def _stop_playback(self) -> None:
        self._pending_play = False
        self._play_ui_active = False
        was_step = self._step_mode_active
        self._step_mode_active = False

        self.scrolltrack.stop()
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.stop()
        if self.transport is not None:
            # Инвариант: остановка всегда закрывает аудиопоток (stop() идемпотентен),
            # даже если трек уже доиграл сам и is_playing успел стать False.
            self.transport.stop()

        if was_step and self.loop_active:
            self.loop_active = False
            self.reference_bpm = self.song_bpm
            self._update_speed_label()
            self._sync_minimap_loop_visuals()

        self._set_play_button_visual(False)
        self._update_guitar_hud_idle()
        self.perf.idle()
        self._sync_ui_timer()

    # --- Единый тикер 60 Гц и кадры анимаций (B5.2) ---

    def _can_tick_ui(self) -> bool:
        """Окно видимо и не свёрнуто — только тогда крутим 60 Гц."""
        return self.isVisible() and not self.isMinimized()

    def _sync_ui_timer(self) -> None:
        """Единственное место старта/останова мастер-тикера: пауза, нет анимаций, окно скрыто."""
        if not hasattr(self, "fretboard"):
            return
        playing = self.transport is not None and self.transport.is_playing
        need = playing or self.fretboard.has_active_animation()
        if need and self._can_tick_ui():
            if not self._ui_timer.isActive():
                self._ui_timer.start()
        elif self._ui_timer.isActive():
            self._ui_timer.stop()

    def _ensure_anim_ticker(self) -> None:
        """Вызывается по сигналу animationRequested из виджетов."""
        self._sync_ui_timer()

    def _advance_frame_and_perf(self, now: float) -> None:
        """Кадр анимации виджета + статистика времени paintEvent в замер."""
        self.fretboard.advance_frame(now)
        self.perf.tick(now, self.fretboard.take_paint_stats())

    def _on_window_restored(self) -> None:
        """Принудительный repaint после возврата окна из свёрнутого/скрытого состояния."""
        if not hasattr(self, "fretboard"):
            return
        self.fretboard.force_repaint()
        self.scrolltrack.repaint()
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.repaint()
        self._sync_ui_timer()

    # --- Режим фокуса (B5.5): скрыть нижний док, не уничтожая виджеты ---

    def _handle_focus_hotkey(self, key: int, auto_repeat: bool) -> bool:
        """B5.5: F11 — вход/выход режима фокуса; Esc — выход только из активного фокуса."""
        if auto_repeat:
            return False
        if key == Qt.Key_F11:
            self._toggle_focus_mode()
            return True
        if key == Qt.Key_Escape and self.focus_mode:
            self._exit_focus_mode()
            return True
        return False

    def _toggle_focus_mode(self) -> None:
        self._set_focus_mode(not self.focus_mode)

    def _exit_focus_mode(self) -> bool:
        """Возвращает True, если режим фокуса был активен и выключен."""
        if not self.focus_mode:
            return False
        self._set_focus_mode(False)
        return True

    def _set_focus_mode(self, enabled: bool) -> None:
        """B5.5: нижний док скрывается/показывается через setVisible (= hide/show).

        Виджеты и layout не пересоздаются, геометрия и состояние окна
        (normal/maximized) не меняются — поэтому режим одинаково корректен
        на 1366×768 и 1920×1080.
        """
        enabled = bool(enabled)
        if enabled == self.focus_mode:
            return
        self.focus_mode = enabled
        dock = getattr(self, "bottom_dock", None)
        if dock is not None:
            dock.setVisible(not enabled)
        self._update_mix_summary()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            if self.isMinimized() or not self.isVisible():
                self._sync_ui_timer()
            else:
                self._on_window_restored()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._on_window_restored()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_ui_timer()

    def _on_ui_tick(self) -> None:
        now = time.perf_counter()
        if self.transport is None or not self.transport.is_playing:
            # Холостой тик (идут только анимации): _stop_playback только если UI ещё в режиме Play
            if self._play_ui_active:
                self._stop_playback()
            self.fretboard.advance_frame(now)
            self._sync_ui_timer()
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) if self.segments else 0
        local_orig_bpm = self._get_measure_bpm(cur_m)
        eff_bpm = int(round(local_orig_bpm * self.transport.current_speed_factor))
        pct = int(round((eff_bpm / float(max(20, local_orig_bpm))) * 100))
        spd_txt = self._speed_text(eff_bpm, local_orig_bpm, self.song_bpm)
        if self.speed_lbl.text() != spd_txt:
            self.speed_lbl.setText(spd_txt)

        if self.guitar_mode:
            hud_txt = f"{eff_bpm} / {self.song_bpm} BPM ({pct}%) · Pass {self.transport.session.loops_run + 1}"
            if self.hud_tempo_lbl.text() != hud_txt:
                self.hud_tempo_lbl.setText(hud_txt)

        if self.listen_play_mode and not self.transport.is_in_preroll:
            pass_num = self.transport.session.loops_run
            if pass_num != self._last_listen_play_pass:
                self._last_listen_play_pass = pass_num
                is_listen = (pass_num % 2) == 0
                self.transport.set_target_gain(1.0 if is_listen else 0.30)

        if self.transport.is_in_preroll:
            base_beat = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            offset_beats = self.transport.preroll_beat_offset
            lead_beat = base_beat + offset_beats
            self.scrolltrack.set_position(lead_beat, eff_bpm, snap=False)
            if self.scrolltrack_b.isVisible():
                self.scrolltrack_b.set_position(lead_beat, eff_bpm, snap=False)
            hud_name = self._safe_tr("count_in_hud", "Отсчёт", "Count-in")
            if self.transport.count_in_visual_pulse:
                # B5.4: > 180 BPM — мягкий пульс ●/○ вместо мелькающих цифр
                pre_txt = f"{hud_name} {pulse_glyph(offset_beats, self.transport.count_in_pulse_beats)}"
            else:
                beats_left = max(1, int(abs(offset_beats)) + 1)
                pre_txt = f"{hud_name}: {beats_left}…"
            if self.pos_lbl.text() != pre_txt:
                self.pos_lbl.setText(pre_txt)
            self._advance_frame_and_perf(now)
            return

        pos = self.transport.visual_sample_pos
        idx, beat = sample_to_segment_and_beat(pos, self.sample_starts, self.beat_offsets, self.segments)
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self.scrolltrack.set_position(beat, eff_bpm, snap=False)
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.set_position(beat, eff_bpm, snap=False)

        if self._step_mode_active and self.transport is not None:
            if self.transport.session.loops_run > self._step_loops_at_start:
                self._stop_playback()
                self._step_mode_active = False
                self.loop_active = False
                next_m = self._step_start_measure + 1
                next_idx = next(
                    (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= next_m),
                    len(self.segments) - 1,
                )
                self._jump_to_segment(next_idx)
                if self.lang == "ru":
                    self.pos_lbl.setText(f"Готово. Следующий: такт {next_m + 1}")
                else:
                    self.pos_lbl.setText(f"Done. Next: bar {next_m + 1}")
                self._advance_frame_and_perf(now)
                return

        if changed and 0 <= idx < len(self.segments):
            if not self.guitar_mode:
                self._sync_minimap_loop_visuals()
            seg = self.segments[idx]
            nxt = (
                []
                if self.guitar_mode
                else next(
                    (
                        self.segments[j]["pos"]
                        for j in range(idx + 1, len(self.segments))
                        if self.segments[j]["pos"]
                    ),
                    [],
                )
            )
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
            pos_txt = (
                f"Bar {seg.get('measure_idx', 0) + 1} · Loops: {self.transport.session.loops_run}"
                if self.lang == "en"
                else f"Такт {seg.get('measure_idx', 0) + 1} · Кругов: {self.transport.session.loops_run}"
            )
            if self.pos_lbl.text() != pos_txt:
                self.pos_lbl.setText(pos_txt)

        self._advance_frame_and_perf(now)

    def _on_clean_pass(self) -> None:
        if self.transport is None:
            return
        self.transport.clean_passes_streak = getattr(self.transport, "clean_passes_streak", 0) + 1
        if self.transport.clean_passes_streak >= 2:
            self.transport.clean_passes_streak = 0
            self.transport.restarts_count = 0
            new_bpm = min(self.reference_bpm, self.target_bpm + 5)
            self._set_bpm(new_bpm)
            if self.current_exercise is not None:
                self.current_exercise.local_bpm = new_bpm
                self.current_exercise = self.ex_store.save_exercise(self.current_exercise)
                self._refresh_resume_button()
            self.pos_lbl.setText(f"+5 BPM -> {new_bpm} BPM!")
        else:
            self.pos_lbl.setText("1/2 clean pass" if self.lang == "en" else "Чистый проход 1/2")
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} ({self.transport.clean_passes_streak}/2)")

    def _on_retry_pass(self) -> None:
        if self.transport is None or not self.segments:
            return
        self.transport.clean_passes_streak = 0
        self.transport.restarts_count = getattr(self.transport, "restarts_count", 0) + 1
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} (0/2)")
        start_m = (
            self.loop_m_start
            if self.loop_active
            else self.segments[self.current_seg_idx].get("measure_idx", 0)
        )
        seg_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= start_m), 0)
        self._jump_to_segment(seg_idx)

    def _on_mark_hard_spot(self) -> None:
        if self.segments:
            self.minimap.mark_error(self.current_seg_idx)

    def closeEvent(self, event) -> None:
        self._stop_scrub()
        self._stop_playback()
        self.perf.flush()
        if self.transport is not None:
            self.storage.save_practice_session(self.transport.session)
        super().closeEvent(event)