from __future__ import annotations

import os
import time
from collections import Counter

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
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
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.audio_out import AudioOut
from core.gp_importer import LazySongHandle, open_gp_file
from core.models import Exercise, LoopRegion
from core.synth_engine import SynthEngine
from core.transport import Transport
from storage.app_storage import AppStorage
from storage.exercise_store import ExerciseStore, compute_file_sha256
from ui.settings_dialog import SettingsDialog
from ui.song_adapter import sample_to_segment_and_beat, track_to_view_segments
from ui.widgets.fretboard_widget import FretboardWidget
from ui.widgets.minimap_widget import MinimapWidget
from ui.widgets.mixer_widget import MixerWidget
from ui.widgets.scroll_track_widget import ScrollTrackWidget
from core.builtin_demos import DEMO_CATALOG, create_builtin_demo_handle
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont

SUPPORTED_FILTER = "Табулатуры Guitar Pro (*.gp3 *.gp4 *.gp5 *.gpx *.gp);;Все файлы (*.*)"
STUDIO_QSS = """
QMainWindow, QWidget#Root { background-color: #090d16; color: #f8fafc; font-family: 'Segoe UI'; font-size: 14px; }
QFrame.Card { background-color: #111827; border: 1px solid #1f2937; border-radius: 12px; }
QFrame.DockCard { background-color: #0f172a; border: 1px solid #1e293b; border-radius: 10px; }
QFrame.WarnBanner { background-color: #451a03; border: 1px solid #d97706; border-radius: 8px; }
QLabel { color: #e2e8f0; }
QLabel.Muted { color: #94a3b8; font-size: 12px; }
QLabel.SectionHdr { color: #64748b; font-size: 11px; font-weight: bold; letter-spacing: 0.6px; }
QLabel.Accent { color: #38bdf8; font-weight: bold; }
QPushButton {
    background-color: #1e293b; color: #f1f5f9; border: 1px solid #334155;
    border-radius: 8px; padding: 6px 11px; font-weight: 600;
}
QPushButton:hover { background-color: #334155; border-color: #475569; }
QPushButton:pressed { background-color: #0f172a; }
QPushButton#BtnPrimary { background-color: #1d4ed8; border-color: #3b82f6; color: #ffffff; }
QPushButton#BtnPrimary:hover { background-color: #2563eb; }
QPushButton#BtnResume { background-color: #065f46; border-color: #10b981; color: #ecfdf5; font-weight: bold; }
QPushButton#BtnResume:hover { background-color: #047857; }
QPushButton#BtnGuitarMode:checked { background-color: #7c3aed; border-color: #a78bfa; color: #ffffff; font-weight: bold; }
QPushButton#BtnPlay { background-color: #10b981; border-color: #059669; color: #052e16; font-size: 15px; font-weight: bold; padding: 8px 18px; }
QPushButton#BtnPlay:hover { background-color: #34d399; }
QPushButton#BtnStop { background-color: #ef4444; border-color: #dc2626; color: #ffffff; font-size: 15px; font-weight: bold; padding: 8px 18px; }
QComboBox { background-color: #0f172a; color: #f8fafc; border: 1px solid #334155; border-radius: 8px; padding: 6px 10px; }
QCheckBox { color: #e2e8f0; spacing: 6px; }
"""

class MainWindow(QMainWindow):
    def __init__(self, storage: AppStorage) -> None:
        super().__init__()
        self.storage = storage
        self.ex_store = ExerciseStore(storage.storage_dir)
        self.current_exercise: Exercise | None = None
        self.current_tab_path: str = ""
        self.listen_play_mode: bool = False
        self.guitar_mode: bool = False
        self._last_listen_play_pass: int = -1

        self.setWindowTitle("Guitar Practice Studio")
        self.resize(1480, 820)
        self.setMinimumSize(1160, 720)
        self.setStyleSheet(STUDIO_QSS)

        self.audio_cfg = self.storage.load_audio_settings()
        self.audio_out = AudioOut(
            device_name=self.audio_cfg["device_name"],
            blocksize=max(512, int(self.audio_cfg["blocksize"])),
            hostapi=self.audio_cfg["hostapi"],
        )

        self.synth = SynthEngine(user_bank_path=self.storage.get_active_user_bank())
        self.song_handle: LazySongHandle | None = None
        self.transport: Transport | None = None
        self.active_track_idx: int = 0
        self.segments: list[dict] = []
        self.beat_offsets: list[float] = []
        self.sample_starts: list[int] = []
        self.total_beats: float = 0.0
        self.current_seg_idx: int = 0

        self.song_bpm: int = 120
        self.reference_bpm: int = 120
        self.target_bpm: int = 120
        self.track_mix_mode: int = 0  # 0 = 100%, 1 = 30%, 2 = 0%
        self.zoom_pct: int = 100
        self.loop_active: bool = False
        self.loop_m_start: int = 0
        self.loop_m_end: int = 3
        self.lead_in_bars: int = 0

        self._scrub_dir: int = 0
        self._scrub_beat: float = 0.0
        self._scrub_last_t: float = 0.0
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setInterval(16)
        self._scrub_timer.timeout.connect(self._on_scrub_tick)

        self._ui_timer = QTimer(self)
        self._ui_timer.setTimerType(Qt.PreciseTimer)
        self._ui_timer.setInterval(16)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        self._build_ui()
        self._refresh_resume_button()
        self._check_soundfont_status()
        self._load_builtin_demo("chromatic")
        QApplication.instance().installEventFilter(self)

    def eventFilter(self, obj, event):
        if not self.isActiveWindow():
            return False
        etype = event.type()
        if etype == QEvent.KeyPress:
            key = event.key()
            if key == Qt.Key_Space and not event.isAutoRepeat():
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
            if key == Qt.Key_Escape and not event.isAutoRepeat():
                self._on_clear_loop()
                return True
            if key == Qt.Key_M and not event.isAutoRepeat():
                self._on_mark_hard_spot()
                return True
            if key == Qt.Key_Escape and not event.isAutoRepeat():
                if self.transport and self.transport.is_playing:
                    self._stop_playback()
                else:
                    self._on_clear_loop()
                return True
            if key == Qt.Key_G and not event.isAutoRepeat():
                self.btn_guitar_mode.toggle()
                return True
            if key == Qt.Key_Escape and not event.isAutoRepeat():
                if self.transport and self.transport.is_playing:
                    self._stop_playback()
                else:
                    self._on_clear_loop()
                return True

        elif etype == QEvent.KeyRelease and not event.isAutoRepeat():
            if event.key() in (Qt.Key_Left, Qt.Key_Right) and self._scrub_dir != 0:
                self._stop_scrub()
                return True
        return super().eventFilter(obj, event)
    
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(12, 8, 12, 8)
        main_lay.setSpacing(6)

        header = QFrame()
        header.setProperty("class", "Card")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(8)

        brand = QLabel("🎸 GPS STUDIO")
        brand.setProperty("class", "Accent")
        brand.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(brand)

        self.btn_resume = QPushButton("▶ Продолжить")
        self.btn_resume.setObjectName("BtnResume")
        self.btn_resume.setFocusPolicy(Qt.NoFocus)
        self.btn_resume.setVisible(False)
        self.btn_resume.clicked.connect(self._on_resume_latest)
        hl.addWidget(self.btn_resume)

        self.btn_ex_list = QPushButton("📚 Упражнения")
        self.btn_ex_list.setFocusPolicy(Qt.NoFocus)
        self.btn_ex_list.setVisible(False)
        self.btn_ex_list.clicked.connect(self._on_show_exercises_menu)
        hl.addWidget(self.btn_ex_list)

        btn_open = QPushButton("📂 Открыть таб…")
        btn_open.setObjectName("BtnPrimary")
        btn_open.setFocusPolicy(Qt.NoFocus)
        btn_open.clicked.connect(self._on_open_tab)
        hl.addWidget(btn_open)

        btn_open_gsp = QPushButton("📥 .gsp")
        btn_open_gsp.setFocusPolicy(Qt.NoFocus)
        btn_open_gsp.clicked.connect(self._on_import_gsp)
        hl.addWidget(btn_open_gsp)

        btn_demos = QPushButton("🎯 Демо")
        btn_demos.setFocusPolicy(Qt.NoFocus)
        btn_demos.setToolTip("Встроенные упражнения для разминки без внешних файлов")
        btn_demos.clicked.connect(self._on_show_demos_menu)
        hl.addWidget(btn_demos)

        self.title_lbl = QLabel("Откройте табулатуру или нажмите «Продолжить»")
        self.title_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(self.title_lbl, 1)

        hl.addWidget(QLabel("Партия:"))
        self.track_combo = QComboBox()
        self.track_combo.setMinimumWidth(165)
        self.track_combo.setFocusPolicy(Qt.NoFocus)
        self.track_combo.currentIndexChanged.connect(self._on_track_changed)
        hl.addWidget(self.track_combo)

        for txt, d in (("🔍-", -15), ("🔍+", 15)):
            zb = QPushButton(txt)
            zb.setFocusPolicy(Qt.NoFocus)
            zb.clicked.connect(lambda _=False, delta=d: self._change_zoom(delta))
            hl.addWidget(zb)

        self.btn_tab_view = QPushButton("Вид: Табы")
        self.btn_tab_view.setCheckable(True)
        self.btn_tab_view.setChecked(True)
        self.btn_tab_view.setFocusPolicy(Qt.NoFocus)
        self.btn_tab_view.toggled.connect(self._on_tab_view_toggled)
        hl.addWidget(self.btn_tab_view)

        self.btn_guitar_mode = QPushButton("🎸 За гитарой (G)")
        self.btn_guitar_mode.setObjectName("BtnGuitarMode")
        self.btn_guitar_mode.setCheckable(True)
        self.btn_guitar_mode.setFocusPolicy(Qt.NoFocus)
        self.btn_guitar_mode.toggled.connect(self._on_toggle_guitar_mode)
        hl.addWidget(self.btn_guitar_mode)

        btn_settings = QPushButton("⚙️ Звук")
        btn_settings.setFocusPolicy(Qt.NoFocus)
        btn_settings.clicked.connect(self._on_open_settings)
        hl.addWidget(btn_settings)
        main_lay.addWidget(header)

        btn_donate = QPushButton("☕ Поддержать")
        btn_donate.setFocusPolicy(Qt.NoFocus)
        btn_donate.setToolTip("Поддержать развитие проекта на DonationPay")
        btn_donate.clicked.connect(self._on_open_donate_dialog)
        hl.addWidget(btn_donate)

        self.warn_banner = QFrame()
        self.warn_banner.setProperty("class", "WarnBanner")
        self.warn_banner.setVisible(False)
        wl = QHBoxLayout(self.warn_banner)
        wl.setContentsMargins(10, 4, 10, 4)
        self.warn_lbl = QLabel("")
        self.warn_lbl.setWordWrap(True)
        wl.addWidget(self.warn_lbl, 1)
        btn_hide_warn = QPushButton("Понятно")
        btn_hide_warn.setFocusPolicy(Qt.NoFocus)
        btn_hide_warn.clicked.connect(lambda: self.warn_banner.setVisible(False))
        wl.addWidget(btn_hide_warn)
        main_lay.addWidget(self.warn_banner)

        self.guitar_hud = QFrame()
        self.guitar_hud.setProperty("class", "DockCard")
        self.guitar_hud.setVisible(False)
        ghl = QHBoxLayout(self.guitar_hud)
        ghl.setContentsMargins(12, 6, 12, 6)
        self.hud_tempo_lbl = QLabel("🎯 ТРЕНИРОВКА: 120 / 120 BPM (100%)")
        self.hud_tempo_lbl.setFont(QFont("Segoe UI", 14, QFont.Bold))
        self.hud_tempo_lbl.setProperty("class", "Accent")
        ghl.addWidget(self.hud_tempo_lbl)
        ghl.addStretch(1)
        self.hud_hint_lbl = QLabel("Esc — пауза (петля защищена) · Space — старт/стоп · M — метка")
        self.hud_hint_lbl.setProperty("class", "Muted")
        ghl.addWidget(self.hud_hint_lbl)
        main_lay.addWidget(self.guitar_hud)

        self.btn_guitar_mode = QPushButton("🎸 За гитарой")
        self.btn_guitar_mode.setCheckable(True)
        self.btn_guitar_mode.setFocusPolicy(Qt.NoFocus)
        self.btn_guitar_mode.toggled.connect(self._on_toggle_guitar_mode)
        hl.addWidget(self.btn_guitar_mode)

        self.minimap = MinimapWidget()
        self.minimap.seekSegment.connect(self._jump_to_segment)
        main_lay.addWidget(self.minimap)

        self.scrolltrack = ScrollTrackWidget()
        self.scrolltrack.set_tab_mode(True)
        self.scrolltrack.seekBeat.connect(self._on_scrolltrack_seek)
        main_lay.addWidget(self.scrolltrack, 1)

        # Строго ОДИН компактный гриф внизу над пультом
        self.fretboard = FretboardWidget()
        self.fretboard.noteClicked.connect(self._on_fret_preview_click)
        main_lay.addWidget(self.fretboard)

        # Скрытый по умолчанию микшер (открывается кнопкой «🎚 Микшер»)
        self.mixer_panel = MixerWidget()
        self.mixer_panel.setVisible(False)
        self.mixer_panel.channelChanged.connect(self._on_mixer_channel_changed)
        main_lay.addWidget(self.mixer_panel)
        dock = QFrame()
        dock.setProperty("class", "Card")
        dl = QHBoxLayout(dock)
        dl.setContentsMargins(10, 6, 10, 6)
        dl.setSpacing(8)

        c_nav = QFrame()
        c_nav.setProperty("class", "DockCard")
        nl = QVBoxLayout(c_nav)
        nl.setContentsMargins(8, 6, 8, 6)
        nl.setSpacing(4)
        hdr_n = QLabel("НАВИГАЦИЯ И СТАРТ")
        hdr_n.setProperty("class", "SectionHdr")
        nl.addWidget(hdr_n)

        n_row = QHBoxLayout()
        n_row.setSpacing(5)
        for text, slot in (("⏮", lambda: self._jump_to_segment(0)), ("⏪ Такт", lambda: self._step_measure(-1)), ("Такт ⏩", lambda: self._step_measure(1))):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            n_row.addWidget(b)

        self.btn_play = QPushButton("▶ Старт")
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.clicked.connect(self._on_toggle_play)
        n_row.addWidget(self.btn_play)
        nl.addLayout(n_row)

        self.pos_lbl = QLabel("Готов · Выделите фразу и сохраните упражнение")
        self.pos_lbl.setProperty("class", "Muted")
        nl.addWidget(self.pos_lbl)
        dl.addWidget(c_nav)

        c_loop = QFrame()
        c_loop.setProperty("class", "DockCard")
        ll = QVBoxLayout(c_loop)
        ll.setContentsMargins(8, 6, 8, 6)
        ll.setSpacing(4)
        hdr_l = QLabel("УПРАЖНЕНИЕ И ПЕТЛЯ A – B")
        hdr_l.setProperty("class", "SectionHdr")
        ll.addWidget(hdr_l)

        l_row1 = QHBoxLayout()
        l_row1.setSpacing(5)
        for text, slot in (("[ A", self._on_set_loop_a), ("B ]", self._on_set_loop_b), ("Весь трек", self._on_clear_loop)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            l_row1.addWidget(b)

        self.chk_leadin = QCheckBox("Подвод +1 такт")
        self.chk_leadin.setFocusPolicy(Qt.NoFocus)
        self.chk_leadin.toggled.connect(self._on_leadin_toggled)
        l_row1.addWidget(self.chk_leadin)
        ll.addLayout(l_row1)

        l_row2 = QHBoxLayout()
        l_row2.setSpacing(5)
        self.loop_status_lbl = QLabel("Вся композиция")
        self.loop_status_lbl.setProperty("class", "Accent")
        l_row2.addWidget(self.loop_status_lbl, 1)

        btn_save_ex = QPushButton("💾 Сохранить")
        btn_save_ex.setObjectName("BtnPrimary")
        btn_save_ex.setFocusPolicy(Qt.NoFocus)
        btn_save_ex.clicked.connect(self._on_save_exercise)
        l_row2.addWidget(btn_save_ex)

        btn_exp_gsp = QPushButton("📤 .gsp")
        btn_exp_gsp.setFocusPolicy(Qt.NoFocus)
        btn_exp_gsp.clicked.connect(self._on_export_gsp)
        l_row2.addWidget(btn_exp_gsp)
        ll.addLayout(l_row2)

        l_row3 = QHBoxLayout()
        l_row3.setSpacing(5)
        self.btn_clean_pass = QPushButton("✓ Чисто (0/2)")
        self.btn_clean_pass.setObjectName("BtnResume")
        self.btn_clean_pass.setFocusPolicy(Qt.NoFocus)
        self.btn_clean_pass.setToolTip("Подтвердить чистый проход (2 чистых -> +5 BPM)")
        self.btn_clean_pass.clicked.connect(self._on_clean_pass)
        l_row3.addWidget(self.btn_clean_pass)

        btn_retry = QPushButton("↻ Повторить")
        btn_retry.setFocusPolicy(Qt.NoFocus)
        btn_retry.clicked.connect(self._on_retry_pass)
        l_row3.addWidget(btn_retry)

        btn_mark = QPushButton("🚩 Метка (M)")
        btn_mark.setFocusPolicy(Qt.NoFocus)
        btn_mark.clicked.connect(self._on_mark_hard_spot)
        l_row3.addWidget(btn_mark)

        self.attempts_lbl = QLabel("Попыток: 0")
        self.attempts_lbl.setProperty("class", "Muted")
        l_row3.addWidget(self.attempts_lbl)
        ll.addLayout(l_row3)
        dl.addWidget(c_loop)

        c_tempo = QFrame()
        c_tempo.setProperty("class", "DockCard")
        tl = QVBoxLayout(c_tempo)
        tl.setContentsMargins(8, 6, 8, 6)
        tl.setSpacing(4)
        hdr_t = QLabel("ТЕМП (РАБОЧИЙ / ОРИГИНАЛ) И БАЛАНС")
        hdr_t.setProperty("class", "SectionHdr")
        tl.addWidget(hdr_t)

        t_row1 = QHBoxLayout()
        t_row1.setSpacing(5)
        for lbl, delta in (("-5", -5), ("+5", 5)):
            b = QPushButton(lbl)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, d=delta: self._change_bpm(d))
            t_row1.addWidget(b)

        self.speed_lbl = QLabel("120 / 120 BPM (100%)")
        self.speed_lbl.setProperty("class", "Accent")
        self.speed_lbl.setAlignment(Qt.AlignCenter)
        self.speed_lbl.setMinimumWidth(160)
        t_row1.addWidget(self.speed_lbl)

        btn_half = QPushButton("½")
        btn_half.setFocusPolicy(Qt.NoFocus)
        btn_half.clicked.connect(lambda: self._set_bpm(max(20, self.reference_bpm // 2)))
        t_row1.addWidget(btn_half)

        btn_orig = QPushButton("Ориг.")
        btn_orig.setFocusPolicy(Qt.NoFocus)
        btn_orig.clicked.connect(lambda: self._set_bpm(self.reference_bpm))
        t_row1.addWidget(btn_orig)
        tl.addLayout(t_row1)

        t_row2 = QHBoxLayout()
        t_row2.setSpacing(8)
        self.btn_mix_mode = QPushButton("🔊 Партия слышна")
        self.btn_mix_mode.setFocusPolicy(Qt.NoFocus)
        self.btn_mix_mode.clicked.connect(self._on_cycle_mix_mode)
        t_row2.addWidget(self.btn_mix_mode)

        btn_mixer = QPushButton("🎚 Микшер")
        btn_mixer.setCheckable(True)
        btn_mixer.setFocusPolicy(Qt.NoFocus)
        btn_mixer.toggled.connect(self.mixer_panel.setVisible)
        t_row2.addWidget(btn_mixer)

        self.chk_listen_play = QCheckBox("🎧 Послушать → Сыграть")
        self.chk_listen_play.setFocusPolicy(Qt.NoFocus)
        self.chk_listen_play.toggled.connect(self._on_listen_play_toggled)
        t_row2.addWidget(self.chk_listen_play)

        self.metro_mode_idx = 0  # 0="all", 1="bar1", 2="off"
        self.btn_metro_mode = QPushButton("🥁 Метро: Все доли")
        self.btn_metro_mode.setFocusPolicy(Qt.NoFocus)
        self.btn_metro_mode.setToolTip("Переключить доли метронома: Все доли -> Только 1-я доля -> Выкл")
        self.btn_metro_mode.clicked.connect(self._on_cycle_metro_mode)
        t_row2.addWidget(self.btn_metro_mode)

        self.sld_metro_vol = QSlider(Qt.Horizontal)
        self.sld_metro_vol.setRange(0, 130)
        self.sld_metro_vol.setValue(70)
        self.sld_metro_vol.setFixedWidth(72)
        self.sld_metro_vol.setFocusPolicy(Qt.NoFocus)
        self.sld_metro_vol.setToolTip("Громкость метронома")
        self.sld_metro_vol.valueChanged.connect(self._on_metro_vol_changed)
        t_row2.addWidget(self.sld_metro_vol)


        self.chk_preroll = QCheckBox("Отсчёт")
        self.chk_preroll.setChecked(True)
        self.chk_preroll.setFocusPolicy(Qt.NoFocus)
        self.chk_preroll.toggled.connect(self._apply_transport_settings)
        t_row2.addWidget(self.chk_preroll)
        t_row2.addStretch(1)
        tl.addLayout(t_row2)

        dl.addWidget(c_tempo, 1)
        main_lay.addWidget(dock)

    def _on_toggle_guitar_mode(self, active: bool) -> None:
        self.guitar_mode = bool(active)
        self.minimap.setVisible(not active)
        self.guitar_hud.setVisible(active)
        if active:
            self.mixer_panel.setVisible(False)
            self._change_zoom(15)
            if self.current_exercise and self.current_exercise.note:
                self.hud_hint_lbl.setText(f"📝 {self.current_exercise.note}")
            else:
                self.hud_hint_lbl.setText("Esc — пауза (петля защищена) · Space — старт/стоп · M — метка")
        else:
            self._change_zoom(-15)
        self._render_at_segment(self.current_seg_idx, preview_sound=False)

    def _refresh_resume_button(self) -> None:
        items = self.ex_store.list_exercises()
        if not items:
            self.btn_resume.setVisible(False)
            self.btn_ex_list.setVisible(False)
            return
        latest = items[0]
        short_name = latest.title if len(latest.title) <= 16 else (latest.title[:14] + "…")
        self.btn_resume.setText(f"▶ Продолжить: {short_name} ({latest.local_bpm} BPM)")
        self.btn_resume.setToolTip(f"{latest.title} · {latest.local_bpm} / {latest.song_bpm} BPM")
        self.btn_resume.setMaximumWidth(270)
        self.btn_resume.setVisible(True)
        self.btn_ex_list.setText(f"📚 Упражнения ({len(items)})")
        self.btn_ex_list.setVisible(True)

    def _on_resume_latest(self) -> None:
        latest = self.ex_store.get_latest_exercise()
        if latest is not None:
            self._load_exercise_entity(latest)

    def _on_show_exercises_menu(self) -> None:
        items = self.ex_store.list_exercises()
        if not items:
            return
        menu = QMenu(self)
        for ex in items:
            note_part = f" — {ex.note[:24]}…" if len(ex.note) > 24 else (f" — {ex.note}" if ex.note else "")
            act = menu.addAction(f"🎸 {ex.title} · {ex.local_bpm}/{ex.song_bpm} BPM{note_part}")
            act.triggered.connect(lambda _=False, target=ex: self._load_exercise_entity(target))
        if self.current_exercise is not None:
            menu.addSeparator()
            del_act = menu.addAction(f"🗑 Удалить текущее («{self.current_exercise.title}»)")
            del_act.triggered.connect(self._on_delete_current_exercise)
        menu.exec(self.btn_ex_list.mapToGlobal(self.btn_ex_list.rect().bottomLeft()))
        if self.song_handle is not None and self.current_tab_path:
            menu.addSeparator()
            new_act = menu.addAction("➕ Сохранить текущую фразу как новое…")
            new_act.triggered.connect(self._on_save_as_new_exercise)

    def _on_save_as_new_exercise(self) -> None:
        self.current_exercise = None
        self._on_save_exercise()

    def _on_delete_current_exercise(self) -> None:
        if self.current_exercise is None:
            return
        self.ex_store.delete_exercise(self.current_exercise.id)
        self.current_exercise = None
        self._refresh_resume_button()
        self.pos_lbl.setText("Упражнение удалено из списка")

    def _build_current_exercise(self, title: str, note: str = "") -> Exercise:
        s_beat = self.beat_offsets[0] if self.beat_offsets else 0.0
        e_beat = self.total_beats
        if self.loop_active and self.segments:
            s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
            e_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end), len(self.segments) - 1)
            s_beat = self.beat_offsets[s_idx]
            e_beat = self.beat_offsets[e_idx] + self.segments[e_idx]["duration"]
        modes = ("full", "guide", "minus")
        ex_id = self.current_exercise.id if self.current_exercise else ""
        return Exercise(
            id=ex_id,
            title=title,
            source_path=self.current_tab_path,
            source_sha256=compute_file_sha256(self.current_tab_path),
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
            else f"{self.title_lbl.text()} · Такты {self.loop_m_start + 1}–{self.loop_m_end + 1}"
        )
        title, ok = QInputDialog.getText(self, "Сохранить упражнение", "Название фразы:", text=default_title)
        if not ok or not title.strip():
            return
        old_note = self.current_exercise.note if self.current_exercise else ""
        note, _ = QInputDialog.getText(self, "Заметка к упражнению", "На что обратить внимание:", text=old_note)
        ex = self._build_current_exercise(title.strip(), note.strip())
        self.current_exercise = self.ex_store.save_exercise(ex)
        self._refresh_resume_button()
        self.pos_lbl.setText(f"Сохранено упражнение: {self.current_exercise.title}")

    def _on_export_gsp(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        ex = self.current_exercise or self._build_current_exercise(self.title_lbl.text())
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт упражнения (.gsp)", f"{ex.title}.gsp", "Guitar Studio Exercise (*.gsp)")
        if path:
            self.ex_store.export_gsp(ex, path)

    def _on_import_gsp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Открыть упражнение (.gsp)", "", "Guitar Studio Exercise (*.gsp)")
        if not path:
            return
        try:
            ex = self.ex_store.import_gsp(path)
            self._load_exercise_entity(ex)
        except Exception as exc:
            QMessageBox.critical(self, "Ошибка загрузки .gsp", str(exc))

    def _load_exercise_entity(self, ex: Exercise) -> None:
        ok, reason = self.ex_store.verify_source(ex)
        src_path = ex.source_path
        if not ok:
            ans = QMessageBox.question(
                self,
                "Проверка файла упражнения",
                f"{reason}\nУказать файл табулатуры вручную (границы не будут перенесены молча)?",
            )
            if ans != QMessageBox.Yes:
                return
            picked, _ = QFileDialog.getOpenFileName(self, "Выберите исходный файл табулатуры", "", SUPPORTED_FILTER)
            if not picked:
                return
            src_path = picked

        self._open_tab_path(src_path, keep_exercise=ex)
    
    def _open_tab_path(self, path: str, keep_exercise: Exercise | None = None) -> None:
        if self.transport and self.transport.is_playing:
            self._stop_playback()
        try:
            self.song_handle = open_gp_file(path, sample_rate=self.audio_out.sample_rate)
            self.current_tab_path = path
            self.current_exercise = keep_exercise
            self.transport = Transport(self.song_handle, self.audio_out, self.synth, song_ref=os.path.basename(path))

            song = self.song_handle.get_song()
            if song.import_warnings:
                self.warn_lbl.setText("⚠️ Особенности импорта: " + " · ".join(song.import_warnings))
                self.warn_banner.setVisible(True)
            else:
                self.warn_banner.setVisible(False)

            self.mixer_panel.set_tracks(song.tracks)
            self.active_track_idx = keep_exercise.track_index if keep_exercise else 0
            self.current_seg_idx = 0
            self._bind_song_to_ui()

            if keep_exercise is not None and self.beat_offsets:
                s_idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_start_beat))
                e_idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_end_beat))
                self.loop_m_start = self.segments[s_idx].get("measure_idx", 0)
                self.loop_m_end = max(self.loop_m_start, self.segments[e_idx].get("measure_idx", 0))
                self.loop_active = True
                self.lead_in_bars = int(keep_exercise.lead_in_bars)
                self.chk_leadin.blockSignals(True)
                self.chk_leadin.setChecked(self.lead_in_bars > 0)
                self.chk_leadin.blockSignals(False)
                self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
                self.target_bpm = max(20, min(260, int(keep_exercise.local_bpm)))
                mode_map = {"full": 0, "guide": 1, "minus": 2}
                self.track_mix_mode = mode_map.get(keep_exercise.part_mode, 0)
                self._apply_mix_mode_to_track()
                self._update_speed_label()
                self._apply_transport_settings()
                self._jump_to_segment(s_idx)

                self.pos_lbl.setText("⏳ Подготовка дорожек в фоне…")

            def _on_tracks_done(err: str | None) -> None:
                if err:
                    self._bg_status_text = f"❌ Ошибка синтеза: {err}"
                else:
                    self._bg_status_text = "✅ Готов · Мгновенная перемотка, BPM и микшер активны"

            self._bg_status_text = "⏳ Подготовка дорожек в фоне…"
            self.transport.prepare_tracks_async(on_ready=_on_tracks_done)
            QTimer.singleShot(250, self._poll_bg_status)

        except Exception as exc:
            QMessageBox.critical(self, "Ошибка открытия файла", str(exc))

    def _poll_bg_status(self) -> None:
        self.pos_lbl.setText(self._bg_status_text)
        if self.transport is not None and not self.transport.is_ready and not self._bg_status_text.startswith("❌"):
            QTimer.singleShot(250, self._poll_bg_status)

    def _on_mixer_channel_changed(self, track_idx: int, volume: float, muted: bool, solo: bool) -> None:
        if self.transport is not None:
            self.transport.update_mixer_channel(track_idx, volume, muted, solo)

    def _on_leadin_toggled(self, checked: bool) -> None:
        self.lead_in_bars = 1 if checked else 0
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_cycle_mix_mode(self) -> None:
        self.track_mix_mode = (self.track_mix_mode + 1) % 3
        self._apply_mix_mode_to_track()

    def _on_cycle_metro_mode(self) -> None:
        self.metro_mode_idx = (self.metro_mode_idx + 1) % 3
        labels = ("🥁 Метро: Все доли", "🥁 Метро: 1-я доля", "🔇 Метро: Выкл")
        modes = ("all", "bar1", "off")
        self.btn_metro_mode.setText(labels[self.metro_mode_idx])
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], self.sld_metro_vol.value() / 100.0)

    def _on_metro_vol_changed(self, val: int) -> None:
        modes = ("all", "bar1", "off")
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], val / 100.0)

    def _apply_mix_mode_to_track(self) -> None:
        labels = ("🔊 Партия слышна", "🔉 Тихий ориентир", "🔇 Без партии")
        gains = (1.0, 0.30, 0.0)
        self.btn_mix_mode.setText(labels[self.track_mix_mode])
        if self.transport is not None:
            # Переключение без перерендера и сброса кэша (Коммит 1)
            self.transport.set_target_gain(gains[self.track_mix_mode])

    def _apply_transport_settings(self) -> None:
        if self.transport is None or self.song_handle is None:
            return
        self.transport.target_track_idx = self.active_track_idx
        spd = max(0.10, min(2.5, self.target_bpm / float(max(20, self.reference_bpm))))
        song = self.song_handle.get_song()
        pre_clicks = 4 if self.chk_preroll.isChecked() else 0
        if self.loop_active:
            eff_start = max(0, self.loop_m_start - self.lead_in_bars)
            loop = self.transport.set_loop_measures(eff_start, self.loop_m_end, speed_factor=spd)
            loop.pre_roll_clicks = pre_clicks
        else:
            self.transport.loop = LoopRegion(0, song.total_samples(), speed_factor=spd, ramp_step=0.05, pre_roll_clicks=pre_clicks)
            self.transport.current_speed_factor = spd
            self.transport._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        modes = ("all", "bar1", "off")
        self.transport.set_metro_settings(modes[self.metro_mode_idx], self.sld_metro_vol.value() / 100.0)

    def _get_measure_bpm(self, measure_idx: int) -> int:
        if self.song_handle is not None:
            song = self.song_handle.get_song()
            if song.tracks and 0 <= measure_idx < len(song.tracks[0].measures):
                return max(20, int(round(song.tracks[0].measures[measure_idx].tempo_bpm)))
        return 120

    def _change_zoom(self, delta: int) -> None:
        self.zoom_pct = max(45, min(125, self.zoom_pct + delta))
        self.scrolltrack.set_zoom(self.zoom_pct / 100.0)

    def _check_soundfont_status(self) -> None:
        if not self.synth._has_valid_sf2():
            self.warn_lbl.setText(
                "ℹ️ Внешний банк .sf2 не подключён — используется встроенный физический синтез (подключите .sf2 в «⚙️ Звук»)."
            )
            self.warn_banner.setVisible(True)

    def _on_listen_play_toggled(self, checked: bool) -> None:
        self.listen_play_mode = bool(checked)
        self._last_listen_play_pass = -1
        if not self.listen_play_mode:
            self._apply_mix_mode_to_track()

    def _on_fret_preview_click(self, _st: int, _fr: int) -> None:
        if self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (self.sample_starts[self.current_seg_idx + 1] - s0) if (self.current_seg_idx + 1) < len(self.sample_starts) else 20000
            self.transport.preview_segment_notes(s0, dur)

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
        beats_per_sec = (self.target_bpm / 60.0) * 1.4
        self._scrub_beat = max(0.0, min(self.total_beats, self._scrub_beat + self._scrub_dir * beats_per_sec * dt))

        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - self._scrub_beat))
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self._scrub_beat)

        if changed:
            seg = self.segments[idx]
            nxt = next((self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]), [])
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
            self.pos_lbl.setText(f"Такт {seg.get('measure_idx', 0) + 1} · Нота {idx + 1}/{len(self.segments)}")

    def _stop_scrub(self) -> None:
        self._scrub_dir = 0
        self._scrub_timer.stop()
        if self.transport is not None and self.sample_starts:
            self.transport.seek_to_sample(self.sample_starts[self.current_seg_idx])

    def _on_open_settings(self) -> None:
        dlg = SettingsDialog(self.storage, self.audio_cfg, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return
        if dlg.installed_bank_path:
            if self.transport and self.transport.is_playing:
                self._stop_playback()
            self.synth.set_user_bank(dlg.installed_bank_path)
            if self.transport is not None:
                self.transport.clear_cache()
        if dlg.selected_device:
            dev_name, api_name, _sr = dlg.selected_device
            if dev_name != self.audio_cfg.get("device_name") or api_name != self.audio_cfg.get("hostapi"):
                if self.transport and self.transport.is_playing:
                    self._stop_playback()
                bs = int(self.audio_cfg.get("blocksize", 256))
                self.audio_out = AudioOut(device_name=dev_name, blocksize=bs, hostapi=api_name)
                self.storage.save_audio_settings(dev_name, api_name, self.audio_out.sample_rate, bs)
                self.audio_cfg = self.storage.load_audio_settings()
                if self.song_handle is not None:
                    self.song_handle.rebuild_for_samplerate(self.audio_out.sample_rate)
                    self._bind_song_to_ui()
                    if self.transport is not None:
                        self.transport.audio = self.audio_out
                        self.transport.clear_cache()

    def _on_open_donate_dialog(self) -> None:
        donate_url = "https://donatepay.ru/don/1547978"  # Замените на вашу ссылку DonationPay
        msg = QMessageBox(self)
        msg.setWindowTitle("Поддержать Guitar Practice Studio")
        msg.setIcon(QMessageBox.Information)
        msg.setText(
            "<b>Спасибо за интерес к Guitar Practice Studio!</b><br><br>"
            "Проект полностью бесплатен и открыт под лицензией GNU AGPL-3.0.<br>"
            "Если тренажёр помогает в ежедневной практике, вы можете поддержать "
            "выход новых обновлений через <b>DonationPay</b>:"
        )
        msg.setInformativeText(f"<a href='{donate_url}'>{donate_url}</a>")
        btn_open_browser = msg.addButton("🌐 Открыть DonationPay", QMessageBox.AcceptRole)
        btn_copy = msg.addButton("📋 Скопировать ссылку", QMessageBox.ActionRole)
        msg.addButton("Закрыть", QMessageBox.RejectRole)

        msg.exec()
        clicked = msg.clickedButton()
        if clicked == btn_open_browser:
            QDesktopServices.openUrl(QUrl(donate_url))
        elif clicked == btn_copy:
            QApplication.clipboard().setText(donate_url)
            self.pos_lbl.setText("📋https://donatepay.ru/don/1547978")

    def _on_tab_view_toggled(self, checked: bool) -> None:
        self.scrolltrack.set_tab_mode(checked)
        self.btn_tab_view.setText("Вид: Табы" if checked else "Вид: Капсулы")

    def _on_open_tab(self) -> None:
        start_dir = self.storage.get_default_tabs_dir()
        path, _ = QFileDialog.getOpenFileName(self, "Открыть табулатуру", start_dir, SUPPORTED_FILTER)
        if path:
            self.storage.set_default_tabs_dir(os.path.dirname(path))
            self._open_tab_path(path, keep_exercise=None)

    def _on_show_demos_menu(self) -> None:
        menu = QMenu(self)
        submenus: dict[str, QMenu] = {}
        for demo_id, category, title, bpm in DEMO_CATALOG:
            if category not in submenus:
                submenus[category] = menu.addMenu(f"📂 {category}")
            act = submenus[category].addAction(f"🎸 {title} ({int(bpm)} BPM)")
            act.triggered.connect(lambda _=False, did=demo_id: self._load_builtin_demo(did))
        menu.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))

    def _load_builtin_demo(self, demo_id: str) -> None:
        if self.transport and self.transport.is_playing:
            self._stop_playback()
        self.song_handle = create_builtin_demo_handle(demo_id, sample_rate=self.audio_out.sample_rate)
        self.current_tab_path = ""
        self.current_exercise = None
        self.transport = Transport(self.song_handle, self.audio_out, self.synth, song_ref=f"demo_{demo_id}")
        song = self.song_handle.get_song()
        self.mixer_panel.set_tracks(song.tracks)
        self.active_track_idx = 0
        self.current_seg_idx = 0
        self._bind_song_to_ui()
        self._bg_status_text = "✅ Демо-упражнение готово · Нажмите Space или «▶ Старт»"
        self.transport.prepare_tracks_async(on_ready=lambda _err: None)
        QTimer.singleShot(250, self._poll_bg_status)

    def _bind_song_to_ui(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        self.song_bpm = self._get_measure_bpm(0)
        self.reference_bpm = self.song_bpm
        self.target_bpm = self.song_bpm
        self.title_lbl.setText(song.title or "Без названия")

        self.track_combo.blockSignals(True)
        self.track_combo.clear()
        for tr in song.tracks:
            self.track_combo.addItem(f"{tr.index + 1}. {tr.name}")
        self.active_track_idx = min(self.active_track_idx, max(0, len(song.tracks) - 1))
        self.track_combo.setCurrentIndex(self.active_track_idx)
        self.track_combo.blockSignals(False)

        self._update_speed_label()
        self._refresh_track_view()
        self._apply_transport_settings()

    def _refresh_track_view(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        if not song.tracks:
            return
        tr = song.tracks[self.active_track_idx]
        self.segments, self.beat_offsets, self.sample_starts = track_to_view_segments(song, tr)
        self.total_beats = (self.beat_offsets[-1] + self.segments[-1]["duration"]) if self.segments else 0.0
        self.minimap.set_song_data(self.segments)
        self.scrolltrack.set_window(
            [(self.beat_offsets[i], s["pos"], s["duration"], "") for i, s in enumerate(self.segments)]
        )
        self._render_at_segment(min(self.current_seg_idx, max(0, len(self.segments) - 1)))

    def _sync_minimap_loop_visuals(self) -> None:
        if not self.segments:
            return
        if not self.loop_active:
            self.minimap.set_state(self.current_seg_idx, 0, None)
            self.loop_status_lbl.setText("Вся композиция")
            return
        eff_start = max(0, self.loop_m_start - self.lead_in_bars)
        s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= eff_start), 0)
        e_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end), len(self.segments))
        self.minimap.set_state(self.current_seg_idx, s_idx, e_idx)
        lead_txt = f" (+{self.lead_in_bars} подвод)" if self.lead_in_bars > 0 else ""
        self.loop_status_lbl.setText(f"Такты {self.loop_m_start + 1}–{self.loop_m_end + 1}{lead_txt}")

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

    def _change_bpm(self, delta: int) -> None:
        self._set_bpm(self.target_bpm + delta)

    def _set_bpm(self, bpm_val: int) -> None:
        self.target_bpm = max(20, min(260, int(bpm_val)))
        self._update_speed_label()
        self._apply_transport_settings()

    def _update_speed_label(self) -> None:
        pct = int(round((self.target_bpm / float(max(20, self.reference_bpm))) * 100))
        self.speed_lbl.setText(f"{self.target_bpm} / {self.song_bpm} BPM ({pct}%)")

    def _render_at_segment(self, idx: int, preview_sound: bool = False) -> None:
        if not self.segments:
            return
        self.current_seg_idx = max(0, min(idx, len(self.segments) - 1))
        seg = self.segments[self.current_seg_idx]
        nxt = [] if self.guitar_mode else next(
            (self.segments[j]["pos"] for j in range(self.current_seg_idx + 1, len(self.segments)) if self.segments[j]["pos"]), []
        )
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
        self.pos_lbl.setText(f"Такт {seg.get('measure_idx', 0) + 1} · Нота {self.current_seg_idx + 1}/{len(self.segments)}")
        if preview_sound and self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (self.sample_starts[self.current_seg_idx + 1] - s0) if (self.current_seg_idx + 1) < len(self.sample_starts) else 20000
            self.transport.preview_segment_notes(s0, dur)

    def _jump_to_segment(self, idx: int) -> None:
        if not self.segments or self.transport is None:
            return
        idx = max(0, min(idx, len(self.segments) - 1))
        self._render_at_segment(idx, preview_sound=True)
        self.transport.seek_to_sample(self.sample_starts[idx])

    def _on_scrolltrack_seek(self, target_beat: float) -> None:
        if self.beat_offsets:
            self._jump_to_segment(min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - target_beat)))

    def _step_measure(self, delta: int) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        first_in_cur = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == cur_m), self.current_seg_idx)
        if delta < 0:
            target_idx = first_in_cur if self.current_seg_idx > first_in_cur else next(
                (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == max(0, cur_m - 1)), 0
            )
        else:
            target_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= cur_m + 1), len(self.segments) - 1)
        self._jump_to_segment(target_idx)

    def _on_track_changed(self, idx: int) -> None:
        if idx >= 0:
            self.active_track_idx = idx
            self._refresh_track_view()
            if self.transport is not None:
                self.transport.target_track_idx = idx
                self.transport._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)

    def _on_toggle_play(self) -> None:
        if self.transport is None:
            return
        if self.transport.is_playing:
            self._stop_playback()
        else:
            if not self.transport.is_ready:
                self.pos_lbl.setText("⏳ Подождите 1–2 сек, дорожки ещё готовятся…")
                return
            self._apply_transport_settings()
            cur_b = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            self.scrolltrack.set_position(cur_b, self.target_bpm, snap=True)
            self.transport.play()
            self.btn_play.setObjectName("BtnStop")
            self.btn_play.setText("■ Стоп")
            self.btn_play.setStyle(self.btn_play.style())
            self._ui_timer.start()

    def _stop_playback(self) -> None:
        self._ui_timer.stop()
        self.scrolltrack.stop()
        if self.transport is not None:
            self.transport.stop()
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setText("▶ Старт")
        self.btn_play.setStyle(self.btn_play.style())

    def _on_ui_tick(self) -> None:
        if self.transport is None or not self.transport.is_playing:
            self._stop_playback()
            return

        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) if self.segments else 0
        local_orig_bpm = self._get_measure_bpm(cur_m)
        eff_bpm = int(round(local_orig_bpm * self.transport.current_speed_factor))
        pct = int(round((eff_bpm / float(max(20, local_orig_bpm))) * 100))
        spd_txt = f"{eff_bpm} / {self.song_bpm} BPM ({pct}%)"
        if self.speed_lbl.text() != spd_txt:
            self.speed_lbl.setText(spd_txt)

        if self.guitar_mode:
            hud_txt = f"🎯 РАЗГОН: {eff_bpm} / {self.song_bpm} BPM ({pct}%) · Круг {self.transport.session.loops_run + 1}"
            if self.hud_tempo_lbl.text() != hud_txt:
                self.hud_tempo_lbl.setText(hud_txt)

        if self.listen_play_mode and not self.transport.is_in_preroll:
            pass_num = self.transport.session.loops_run
            if pass_num != self._last_listen_play_pass:
                self._last_listen_play_pass = pass_num
                is_listen = (pass_num % 2) == 0
                self.transport.set_target_gain(1.0 if is_listen else 0.30)
                self.btn_mix_mode.setText("🎧 Круг 1: Слушаем (100%)" if is_listen else "🎸 Круг 2: Играем (30%)")

        if self.transport.is_in_preroll:
            base_beat = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            lead_beat = base_beat + self.transport.preroll_beat_offset
            self.scrolltrack.set_position(lead_beat, eff_bpm, snap=False)
            beats_left = max(1, int(abs(self.transport.preroll_beat_offset)) + 1)
            pre_txt = f"🥁 Отсчёт палочек: {beats_left}…"
            if self.pos_lbl.text() != pre_txt:
                self.pos_lbl.setText(pre_txt)
            return

        pos = self.transport.audible_sample_pos
        idx, beat = sample_to_segment_and_beat(pos, self.sample_starts, self.beat_offsets, self.segments)
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self.scrolltrack.set_position(beat, eff_bpm, snap=False)

        if changed and 0 <= idx < len(self.segments):
            if not self.guitar_mode:
                self._sync_minimap_loop_visuals()
            seg = self.segments[idx]
            nxt = [] if self.guitar_mode else next(
                (self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]), []
            )
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
            pos_txt = f"Такт {seg.get('measure_idx', 0) + 1} · Кругов: {self.transport.session.loops_run}"
            if self.pos_lbl.text() != pos_txt:
                self.pos_lbl.setText(pos_txt)

    def _on_clean_pass(self) -> None:
        if self.transport is None:
            return
        self.transport.clean_passes_streak = getattr(self.transport, "clean_passes_streak", 0) + 1
        if self.transport.clean_passes_streak >= 2:
            self.transport.clean_passes_streak = 0
            self.transport.restarts_count = 0
            new_bpm = min(self.reference_bpm, self.target_bpm + 5)
            self._set_bpm(new_bpm)
            self.pos_lbl.setText(f"🎯 2 чистых прохода! Новый темп: {new_bpm} BPM")
        else:
            self.pos_lbl.setText("✓ Чистый проход 1/2 — сыграйте ещё раз чисто для +5 BPM")
        self.btn_clean_pass.setText(f"✓ Чисто ({self.transport.clean_passes_streak}/2)")
        self.attempts_lbl.setText(f"Попыток: {getattr(self.transport, 'restarts_count', 0)}")
        if self.transport.clean_passes_streak >= 2:
            self.transport.clean_passes_streak = 0
            self.transport.restarts_count = 0
            new_bpm = min(self.reference_bpm, self.target_bpm + 5)
            self._set_bpm(new_bpm)
            if self.current_exercise is not None:
                self.current_exercise.local_bpm = new_bpm
                self.current_exercise = self.ex_store.save_exercise(self.current_exercise)
                self._refresh_resume_button()
            self.pos_lbl.setText(f"🎯 2 чистых прохода! Новый темп: {new_bpm} BPM")

    def _on_retry_pass(self) -> None:
        if self.transport is None or not self.segments:
            return
        self.transport.clean_passes_streak = 0
        self.transport.restarts_count = getattr(self.transport, "restarts_count", 0) + 1
        self.btn_clean_pass.setText("✓ Чисто (0/2)")
        self.attempts_lbl.setText(f"Попыток: {self.transport.restarts_count}")
        start_m = max(0, self.loop_m_start - self.lead_in_bars) if self.loop_active else self.segments[self.current_seg_idx].get("measure_idx", 0)
        seg_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= start_m), 0)
        self._jump_to_segment(seg_idx)

    def _on_mark_hard_spot(self) -> None:
        if not self.segments:
            return
        self.minimap.mark_error(self.current_seg_idx)
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) + 1
        self.pos_lbl.setText(f"🚩 Поставлена ручная метка трудного места на такте {cur_m}")

    def closeEvent(self, event) -> None:
        self._stop_scrub()
        self._stop_playback()
        if self.transport is not None:
            self.storage.save_practice_session(self.transport.session)
        super().closeEvent(event)
