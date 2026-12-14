from __future__ import annotations

import os
import time
from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFont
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
    QSlider,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from core.audio_out import AudioOut
from core.builtin_demos import DEMO_CATALOG, create_builtin_demo_handle
from core.gp_importer import LazySongHandle, open_gp_file
from core.models import Exercise, LoopRegion
from core.synth_engine import SynthEngine
from core.transport import Transport
from storage.app_storage import AppStorage
from storage.exercise_store import ExerciseStore, compute_file_sha256
from ui.i18n import load_lang, save_lang, tr
from ui.settings_dialog import SettingsDialog
from ui.song_adapter import sample_to_segment_and_beat, track_to_view_segments
from ui.widgets.fretboard_widget import FretboardWidget
from ui.widgets.minimap_widget import MinimapWidget
from ui.widgets.mixer_widget import MixerWidget
from ui.widgets.scroll_track_widget import ScrollTrackWidget

SUPPORTED_FILTER = "Guitar Pro (*.gp3 *.gp4 *.gp5 *.gpx *.gp);;All files (*.*)"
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
QMenu { background-color: #111827; color: #f1f5f9; border: 1px solid #334155; padding: 6px; }
QMenu::item { padding: 6px 18px; border-radius: 6px; }
QMenu::item:selected { background-color: #1e293b; }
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
        self.lang = load_lang(self.storage.storage_dir)

        self.setWindowTitle("Guitar Practice Studio")
        self.resize(1440, 820)
        self.setMinimumSize(1120, 700)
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
        self.track_mix_mode: int = 0
        self.metro_mode_idx: int = 0
        self.metro_vol_val: int = 70
        self.preroll_enabled: bool = True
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
        self._apply_language()
        self._check_soundfont_status()
        self._load_builtin_demo("chromatic_1234")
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
            if key == Qt.Key_M and not event.isAutoRepeat():
                self._on_mark_hard_spot()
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

        self.title_lbl = QLabel()
        self.title_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(self.title_lbl, 1)

        self.lbl_track = QLabel()
        hl.addWidget(self.lbl_track)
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

        self.btn_guitar_mode = QPushButton()
        self.btn_guitar_mode.setObjectName("BtnGuitarMode")
        self.btn_guitar_mode.setCheckable(True)
        self.btn_guitar_mode.setFocusPolicy(Qt.NoFocus)
        self.btn_guitar_mode.toggled.connect(self._on_toggle_guitar_mode)
        hl.addWidget(self.btn_guitar_mode)

        self.btn_lang = QPushButton()
        self.btn_lang.setFocusPolicy(Qt.NoFocus)
        self.btn_lang.clicked.connect(self._on_toggle_language)
        hl.addWidget(self.btn_lang)

        self.btn_settings = QPushButton()
        self.btn_settings.setFocusPolicy(Qt.NoFocus)
        self.btn_settings.clicked.connect(self._on_open_settings)
        hl.addWidget(self.btn_settings)

        self.btn_donate = QPushButton()
        self.btn_donate.setFocusPolicy(Qt.NoFocus)
        self.btn_donate.clicked.connect(self._on_open_donate_dialog)
        hl.addWidget(self.btn_donate)
        main_lay.addWidget(header)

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

        self.guitar_hud = QFrame()
        self.guitar_hud.setProperty("class", "DockCard")
        self.guitar_hud.setVisible(False)
        ghl = QHBoxLayout(self.guitar_hud)
        ghl.setContentsMargins(12, 6, 12, 6)
        self.hud_tempo_lbl = QLabel()
        self.hud_tempo_lbl.setFont(QFont("Segoe UI", 14, QFont.Bold))
        self.hud_tempo_lbl.setProperty("class", "Accent")
        ghl.addWidget(self.hud_tempo_lbl)
        ghl.addStretch(1)
        self.hud_hint_lbl = QLabel()
        self.hud_hint_lbl.setProperty("class", "Muted")
        ghl.addWidget(self.hud_hint_lbl)
        main_lay.addWidget(self.guitar_hud)
        self.minimap = MinimapWidget()
        self.minimap.seekSegment.connect(self._jump_to_segment)
        main_lay.addWidget(self.minimap)

        self.scrolltrack = ScrollTrackWidget()
        self.scrolltrack.set_tab_mode(True)
        self.scrolltrack.seekBeat.connect(self._on_scrolltrack_seek)
        main_lay.addWidget(self.scrolltrack, 1)

        self.fretboard = FretboardWidget()
        self.fretboard.noteClicked.connect(self._on_fret_preview_click)
        main_lay.addWidget(self.fretboard)

        self.mixer_panel = MixerWidget()
        self.mixer_panel.setVisible(False)
        self.mixer_panel.channelChanged.connect(self._on_mixer_channel_changed)
        main_lay.addWidget(self.mixer_panel)

        dock = QFrame()
        dock.setProperty("class", "Card")
        dl = QHBoxLayout(dock)
        dl.setContentsMargins(10, 6, 10, 6)
        dl.setSpacing(10)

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
        btn_b0 = QPushButton("⏮")
        btn_b0.setFocusPolicy(Qt.NoFocus)
        btn_b0.clicked.connect(lambda: self._jump_to_segment(0))
        n_row.addWidget(btn_b0)

        self.btn_bar_prev = QPushButton()
        self.btn_bar_prev.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_prev.clicked.connect(lambda: self._step_measure(-1))
        n_row.addWidget(self.btn_bar_prev)

        self.btn_play = QPushButton()
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.clicked.connect(self._on_toggle_play)
        n_row.addWidget(self.btn_play)

        self.btn_bar_next = QPushButton()
        self.btn_bar_next.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_next.clicked.connect(lambda: self._step_measure(1))
        n_row.addWidget(self.btn_bar_next)
        nl.addLayout(n_row)

        self.pos_lbl = QLabel()
        self.pos_lbl.setProperty("class", "Muted")
        nl.addWidget(self.pos_lbl)
        dl.addWidget(c_nav)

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
        for text, slot in (("[ A", self._on_set_loop_a), ("B ]", self._on_set_loop_b)):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(slot)
            l_row.addWidget(b)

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

        btn_half = QPushButton("½")
        btn_half.setFocusPolicy(Qt.NoFocus)
        btn_half.clicked.connect(lambda: self._set_bpm(max(20, self.reference_bpm // 2)))
        t_row.addWidget(btn_half)

        self.btn_orig = QPushButton()
        self.btn_orig.setFocusPolicy(Qt.NoFocus)
        self.btn_orig.clicked.connect(lambda: self._set_bpm(self.reference_bpm))
        t_row.addWidget(self.btn_orig)

        self.btn_audio_menu = QPushButton()
        self.btn_audio_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_audio_menu.clicked.connect(self._on_show_audio_menu)
        t_row.addWidget(self.btn_audio_menu)
        tl.addLayout(t_row)

        self.mix_summary_lbl = QLabel()
        self.mix_summary_lbl.setProperty("class", "Muted")
        tl.addWidget(self.mix_summary_lbl)

        dl.addWidget(c_tempo, 1)
        main_lay.addWidget(dock)

    def _on_toggle_language(self) -> None:
        self.lang = "en" if self.lang == "ru" else "ru"
        save_lang(self.storage.storage_dir, self.lang)
        self._apply_language()
    def _apply_language(self) -> None:
        L = self.lang
        self.btn_lang.setText(tr(L, "lang_btn"))
        self.btn_open_menu.setText(tr(L, "open_tab"))
        self.btn_demos.setText(tr(L, "demos"))
        self.lbl_track.setText(tr(L, "track_lbl"))
        self.btn_guitar_mode.setText(tr(L, "guitar_mode"))
        self.btn_settings.setText(tr(L, "settings"))
        self.btn_donate.setText(tr(L, "donate"))
        self.hdr_nav.setText(tr(L, "sec_nav"))
        self.btn_bar_prev.setText(tr(L, "btn_bar_prev"))
        self.btn_bar_next.setText(tr(L, "btn_bar_next"))
        self.btn_play.setText(tr(L, "btn_stop") if (self.transport and self.transport.is_playing) else tr(L, "btn_play"))
        self.hdr_loop.setText(tr(L, "sec_loop"))
        self.btn_whole.setText(tr(L, "btn_whole"))
        streak = getattr(self.transport, "clean_passes_streak", 0) if self.transport else 0
        self.btn_clean_pass.setText(f"{tr(L, 'btn_clean')} ({streak}/2)")
        self.btn_practice_menu.setText("🎯 Тренировка ▾" if L == "ru" else "🎯 Practice ▾")
        self.hdr_tempo.setText(tr(L, "sec_tempo"))
        self.btn_orig.setText(tr(L, "btn_orig"))
        self.btn_audio_menu.setText("🎚 Звук и метроном ▾" if L == "ru" else "🎚 Mix & Metro ▾")
        self.pos_lbl.setText(tr(L, "ready_hint"))
        self._refresh_resume_button()
        self._sync_minimap_loop_visuals()
        self._update_mix_summary()

    def _update_mix_summary(self) -> None:
        L = self.lang
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        lp_txt = f" · {tr(L, 'chk_lp')}" if self.listen_play_mode else ""
        self.mix_summary_lbl.setText(f"{tr(L, mix_keys[self.track_mix_mode])} · {tr(L, metro_keys[self.metro_mode_idx])}{lp_txt}")

    def _on_show_open_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_tab = menu.addAction(tr(L, "open_tab"))
        a_tab.triggered.connect(self._on_open_tab)
        a_gsp = menu.addAction("📥 Открыть .gsp…" if L == "ru" else "📥 Open .gsp…")
        a_gsp.triggered.connect(self._on_import_gsp)
        items = self.ex_store.list_exercises()
        if items:
            menu.addSeparator()
            sub = menu.addMenu(f"{tr(L, 'ex_list')} ({len(items)})")
            for ex in items:
                act = sub.addAction(f"🎸 {ex.title} · {ex.local_bpm}/{ex.song_bpm} BPM")
                act.triggered.connect(lambda _=False, target=ex: self._load_exercise_entity(target))
            if self.current_exercise is not None:
                sub.addSeparator()
                del_act = sub.addAction(f"🗑 Удалить «{self.current_exercise.title}»" if L == "ru" else f"🗑 Delete «{self.current_exercise.title}»")
                del_act.triggered.connect(self._on_delete_current_exercise)
        menu.exec(self.btn_open_menu.mapToGlobal(self.btn_open_menu.rect().bottomLeft()))

    def _on_show_practice_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_lead = menu.addAction(tr(L, "chk_leadin"))
        a_lead.setCheckable(True)
        a_lead.setChecked(self.lead_in_bars > 0)
        a_lead.toggled.connect(self._on_leadin_toggled)
        menu.addSeparator()
        a_retry = menu.addAction(tr(L, "btn_retry"))
        a_retry.triggered.connect(self._on_retry_pass)
        a_mark = menu.addAction(tr(L, "btn_mark"))
        a_mark.triggered.connect(self._on_mark_hard_spot)
        menu.addSeparator()
        a_save = menu.addAction(tr(L, "btn_save"))
        a_save.triggered.connect(self._on_save_exercise)
        if self.current_exercise is not None:
            a_new = menu.addAction("➕ Сохранить как новое…" if L == "ru" else "➕ Save as new…")
            a_new.triggered.connect(self._on_save_as_new_exercise)
        a_exp = menu.addAction("📤 Экспорт .gsp" if L == "ru" else "📤 Export .gsp")
        a_exp.triggered.connect(self._on_export_gsp)
        menu.exec(self.btn_practice_menu.mapToGlobal(self.btn_practice_menu.rect().bottomLeft()))
    def _on_show_audio_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        a_mix = menu.addAction(tr(L, mix_keys[self.track_mix_mode]))
        a_mix.triggered.connect(self._on_cycle_mix_mode)

        a_lp = menu.addAction(tr(L, "chk_lp"))
        a_lp.setCheckable(True)
        a_lp.setChecked(self.listen_play_mode)
        a_lp.toggled.connect(self._on_listen_play_toggled)

        a_mixer = menu.addAction(tr(L, "btn_mixer"))
        a_mixer.setCheckable(True)
        a_mixer.setChecked(self.mixer_panel.isVisible())
        a_mixer.toggled.connect(self.mixer_panel.setVisible)

        menu.addSeparator()
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        a_metro = menu.addAction(tr(L, metro_keys[self.metro_mode_idx]))
        a_metro.triggered.connect(self._on_cycle_metro_mode)

        a_pre = menu.addAction(tr(L, "chk_preroll"))
        a_pre.setCheckable(True)
        a_pre.setChecked(self.preroll_enabled)
        a_pre.toggled.connect(self._on_preroll_toggled)

        wa = QWidgetAction(menu)
        w_box = QWidget()
        wl = QHBoxLayout(w_box)
        wl.setContentsMargins(14, 4, 14, 4)
        wl.addWidget(QLabel("🔊 Metro:"))
        sld = QSlider(Qt.Horizontal)
        sld.setRange(0, 130)
        sld.setValue(self.metro_vol_val)
        sld.setFixedWidth(110)
        sld.valueChanged.connect(self._on_metro_vol_changed)
        wl.addWidget(sld)
        wa.setDefaultWidget(w_box)
        menu.addAction(wa)
        menu.exec(self.btn_audio_menu.mapToGlobal(self.btn_audio_menu.rect().bottomLeft()))

    def _on_preroll_toggled(self, checked: bool) -> None:
        self.preroll_enabled = bool(checked)
        self._apply_transport_settings()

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
                self.hud_hint_lbl.setText("Esc — pause · Space — play/stop · M — mark" if self.lang == "en" else "Esc — пауза · Space — старт/стоп · M — метка")
        else:
            self._change_zoom(-15)
        self._render_at_segment(self.current_seg_idx, preview_sound=False)

    def _refresh_resume_button(self) -> None:
        items = self.ex_store.list_exercises()
        if not items:
            self.btn_resume.setVisible(False)
            return
        latest = items[0]
        short_name = latest.title if len(latest.title) <= 16 else (latest.title[:14] + "…")
        self.btn_resume.setText(f"{tr(self.lang, 'resume_prefix')}: {short_name} ({latest.local_bpm} BPM)")
        self.btn_resume.setMaximumWidth(270)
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
            e_beat = self.beat_offsets[e_idx] + self.segments[e_idx]["duration"]
        modes = ("full", "guide", "minus")
        ex_id = self.current_exercise.id if self.current_exercise else ""
        return Exercise(
            id=ex_id, title=title, source_path=self.current_tab_path,
            source_sha256=compute_file_sha256(self.current_tab_path),
            track_index=self.active_track_idx, pass_index=0,
            loop_start_beat=s_beat, loop_end_beat=e_beat,
            local_bpm=self.target_bpm, song_bpm=self.song_bpm,
            lead_in_bars=self.lead_in_bars, part_mode=modes[self.track_mix_mode], note=note,
        )

    def _on_save_exercise(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        default_title = self.current_exercise.title if self.current_exercise else f"{self.title_lbl.text()} · {self.loop_m_start + 1}–{self.loop_m_end + 1}"
        title, ok = QInputDialog.getText(self, tr(self.lang, "btn_save"), "Title / Название:", text=default_title)
        if not ok or not title.strip():
            return
        old_note = self.current_exercise.note if self.current_exercise else ""
        note, _ = QInputDialog.getText(self, "Note / Заметка", "Note / На что обратить внимание:", text=old_note)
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
            if QMessageBox.question(self, "Source check", f"{reason}\nLocate tab file manually?") != QMessageBox.Yes:
                return
            picked, _ = QFileDialog.getOpenFileName(self, "Select tab", "", SUPPORTED_FILTER)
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
                self.warn_lbl.setText("⚠️ " + " · ".join(song.import_warnings))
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
                self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
                self.target_bpm = max(20, min(260, int(keep_exercise.local_bpm)))
                self.track_mix_mode = {"full": 0, "guide": 1, "minus": 2}.get(keep_exercise.part_mode, 0)
                self._apply_mix_mode_to_track()
                self._update_speed_label()
                self._apply_transport_settings()
                self._jump_to_segment(s_idx)

            def _on_tracks_done(err: str | None) -> None:
                self._bg_status_text = f"❌ {err}" if err else tr(self.lang, "ready_hint")

            self._bg_status_text = "⏳ Loading audio…" if self.lang == "en" else "⏳ Подготовка дорожек…"
            self.transport.prepare_tracks_async(on_ready=_on_tracks_done)
            QTimer.singleShot(250, self._poll_bg_status)
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))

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

    def _apply_transport_settings(self) -> None:
        if self.transport is None or self.song_handle is None:
            return
        self.transport.target_track_idx = self.active_track_idx
        spd = max(0.10, min(2.5, self.target_bpm / float(max(20, self.reference_bpm))))
        song = self.song_handle.get_song()
        pre_clicks = 4 if self.preroll_enabled else 0
        if self.loop_active:
            eff_start = max(0, self.loop_m_start - self.lead_in_bars)
            loop = self.transport.set_loop_measures(eff_start, self.loop_m_end, speed_factor=spd)
            loop.pre_roll_clicks = pre_clicks
        else:
            self.transport.loop = LoopRegion(0, song.total_samples(), speed_factor=spd, ramp_step=0.05, pre_roll_clicks=pre_clicks)
            self.transport.current_speed_factor = spd
            self.transport._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        modes = ("all", "bar1", "off")
        self.transport.set_metro_settings(modes[self.metro_mode_idx], self.metro_vol_val / 100.0)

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
            self.warn_lbl.setText("ℹ️ No external .sf2 SoundFont loaded — using built-in synth (configure in Audio settings).")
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
        self._scrub_beat = max(0.0, min(self.total_beats, self._scrub_beat + self._scrub_dir * (self.target_bpm / 60.0) * 1.4 * dt))
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - self._scrub_beat))
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self._scrub_beat)
        if changed:
            seg = self.segments[idx]
            nxt = next((self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]), [])
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))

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

    def _on_open_donate_dialog(self) -> None:
        import webbrowser

        donate_url = "https://donatepay.ru/don/1547978"
        msg = QMessageBox(self)
        msg.setWindowTitle("Support Guitar Practice Studio")
        msg.setIcon(QMessageBox.Information)
        msg.setTextFormat(Qt.RichText)
        msg.setTextInteractionFlags(Qt.TextBrowserInteraction)
        msg.setText(
            "<b>Thank you for using Guitar Practice Studio!</b><br><br>"
            "Open-source under GNU AGPL-3.0. You can support development via <b>DonatePay</b>:<br><br>"
            f"<a href='{donate_url}'>{donate_url}</a>"
        )
        btn_open = msg.addButton("🌐 Open DonatePay", QMessageBox.AcceptRole)
        btn_copy = msg.addButton("📋 Copy URL", QMessageBox.ActionRole)
        msg.addButton("Close", QMessageBox.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_open:
            if not webbrowser.open(donate_url):
                QDesktopServices.openUrl(QUrl(donate_url))
        elif clicked == btn_copy:
            QApplication.clipboard().setText(donate_url)
            self.pos_lbl.setText(f"📋 Copied: {donate_url}")

    def _on_open_tab(self) -> None:
        start_dir = self.storage.get_default_tabs_dir()
        path, _ = QFileDialog.getOpenFileName(self, tr(self.lang, "open_tab"), start_dir, SUPPORTED_FILTER)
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
        menu.exec(self.btn_demos.mapToGlobal(self.btn_demos.rect().bottomLeft()))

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
        self._bg_status_text = tr(self.lang, "ready_hint")
        self.transport.prepare_tracks_async(on_ready=lambda _err: None)
        QTimer.singleShot(250, self._poll_bg_status)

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
        self._update_speed_label()
        self._refresh_track_view()
        self._apply_transport_settings()

    def _refresh_track_view(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        if not song.tracks:
            return
        tr_obj = song.tracks[self.active_track_idx]
        self.segments, self.beat_offsets, self.sample_starts = track_to_view_segments(song, tr_obj)
        self.total_beats = (self.beat_offsets[-1] + self.segments[-1]["duration"]) if self.segments else 0.0
        self.minimap.set_song_data(self.segments)
        self.scrolltrack.set_window([(self.beat_offsets[i], s["pos"], s["duration"], "") for i, s in enumerate(self.segments)])
        self._render_at_segment(min(self.current_seg_idx, max(0, len(self.segments) - 1)))
    def _sync_minimap_loop_visuals(self) -> None:
        if not self.segments:
            return
        if not self.loop_active:
            self.minimap.set_state(self.current_seg_idx, 0, None)
            self.loop_status_lbl.setText(tr(self.lang, "loop_whole"))
            return
        eff_start = max(0, self.loop_m_start - self.lead_in_bars)
        s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= eff_start), 0)
        e_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end), len(self.segments))
        self.minimap.set_state(self.current_seg_idx, s_idx, e_idx)
        bar_w = "Bars" if self.lang == "en" else "Такты"
        lead_txt = f" (+{self.lead_in_bars})" if self.lead_in_bars > 0 else ""
        self.loop_status_lbl.setText(f"{bar_w} {self.loop_m_start + 1}–{self.loop_m_end + 1}{lead_txt}")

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
        nxt = [] if self.guitar_mode else next((self.segments[j]["pos"] for j in range(self.current_seg_idx + 1, len(self.segments)) if self.segments[j]["pos"]), [])
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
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
            target_idx = first_in_cur if self.current_seg_idx > first_in_cur else next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == max(0, cur_m - 1)), 0)
        else:
            target_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= cur_m + 1), len(self.segments) - 1)
        self._jump_to_segment(target_idx)

    def _on_track_changed(self, idx: int) -> None:
        if idx >= 0:
            self.active_track_idx = idx
            self._refresh_track_view()
            if self.transport is not None:
                self.transport.target_track_idx = idx
                self.transport.audio.set_track_gains(self.transport._compute_effective_gains())

    def _on_toggle_play(self) -> None:
        if self.transport is None:
            return
        if self.transport.is_playing:
            self._stop_playback()
        else:
            if not self.transport.is_ready:
                self.pos_lbl.setText("⏳ Preparing tracks…" if self.lang == "en" else "⏳ Дорожки ещё готовятся…")
                return
            self._apply_transport_settings()
            cur_b = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            self.scrolltrack.set_position(cur_b, self.target_bpm, snap=True)
            self.transport.play()
            self.btn_play.setObjectName("BtnStop")
            self.btn_play.setText(tr(self.lang, "btn_stop"))
            self.btn_play.setStyle(self.btn_play.style())
            self._ui_timer.start()

    def _stop_playback(self) -> None:
        self._ui_timer.stop()
        self.scrolltrack.stop()
        if self.transport is not None:
            self.transport.stop()
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setText(tr(self.lang, "btn_play"))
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
            hud_txt = f"🎯 {eff_bpm} / {self.song_bpm} BPM ({pct}%) · Pass {self.transport.session.loops_run + 1}"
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
            lead_beat = base_beat + self.transport.preroll_beat_offset
            self.scrolltrack.set_position(lead_beat, eff_bpm, snap=False)
            beats_left = max(1, int(abs(self.transport.preroll_beat_offset)) + 1)
            pre_txt = f"🥁 Count-in: {beats_left}…" if self.lang == "en" else f"🥁 Отсчёт: {beats_left}…"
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
            nxt = [] if self.guitar_mode else next((self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]), [])
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
            pos_txt = f"Bar {seg.get('measure_idx', 0) + 1} · Loops: {self.transport.session.loops_run}" if self.lang == "en" else f"Такт {seg.get('measure_idx', 0) + 1} · Кругов: {self.transport.session.loops_run}"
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
            if self.current_exercise is not None:
                self.current_exercise.local_bpm = new_bpm
                self.current_exercise = self.ex_store.save_exercise(self.current_exercise)
                self._refresh_resume_button()
            self.pos_lbl.setText(f"🎯 +5 BPM -> {new_bpm} BPM!")
        else:
            self.pos_lbl.setText("✓ 1/2 clean pass" if self.lang == "en" else "✓ Чистый проход 1/2")
        self.btn_clean_pass.setText(f"{tr(self.lang, 'btn_clean')} ({self.transport.clean_passes_streak}/2)")

    def _on_retry_pass(self) -> None:
        if self.transport is None or not self.segments:
            return
        self.transport.clean_passes_streak = 0
        self.transport.restarts_count = getattr(self.transport, "restarts_count", 0) + 1
        self.btn_clean_pass.setText(f"{tr(self.lang, 'btn_clean')} (0/2)")
        start_m = max(0, self.loop_m_start - self.lead_in_bars) if self.loop_active else self.segments[self.current_seg_idx].get("measure_idx", 0)
        seg_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= start_m), 0)
        self._jump_to_segment(seg_idx)

    def _on_mark_hard_spot(self) -> None:
        if self.segments:
            self.minimap.mark_error(self.current_seg_idx)

    def closeEvent(self, event) -> None:
        self._stop_scrub()
        self._stop_playback()
        if self.transport is not None:
            self.storage.save_practice_session(self.transport.session)
        super().closeEvent(event)
