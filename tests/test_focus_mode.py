"""B5.5: тесты режима фокуса (F11 / Esc) и единой терминологии отсчёта.

Окно MainWindow целиком не создаётся (нужен реальный звук и SF2), поэтому
методы проверяются на «носителе» с настоящими QFrame/QLabel в offscreen-режиме.
"""

import inspect
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QLabel

from ui.i18n import STRINGS
from ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])


class _FocusHost:
    """Носитель только полей фокуса/статус-бара — без звука, SF2 и окна."""

    def __init__(self, lang: str = "ru") -> None:
        self.lang = lang
        self.focus_mode = False
        self.bottom_dock = QFrame()
        self.bottom_dock.show()
        self.status_info_lbl = QLabel("")
        self.track_mix_mode = 0
        self.metro_mode_idx = 0
        self.count_in_bars = 1
        self.count_in_loop_mode = "first"
        self.listen_play_mode = False
        self.sync_offset_ms = 0

    _clean_btn_text = staticmethod(MainWindow._clean_btn_text)
    _safe_tr = MainWindow._safe_tr
    _count_in_suffix = MainWindow._count_in_suffix
    _update_mix_summary = MainWindow._update_mix_summary
    _set_focus_mode = MainWindow._set_focus_mode
    _toggle_focus_mode = MainWindow._toggle_focus_mode
    _exit_focus_mode = MainWindow._exit_focus_mode
    _handle_focus_hotkey = MainWindow._handle_focus_hotkey


class FocusModeTests(unittest.TestCase):
    """B5.5: F11 / Esc / меню ⋯ — нижний док скрывается через hide(), не уничтожается."""

    def setUp(self):
        self.host = _FocusHost()
        self.dock = self.host.bottom_dock

    def test_f11_hides_dock_and_second_f11_shows_it(self):
        self.assertFalse(self.dock.isHidden(), "док изначально видим")
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_F11, False))
        self.assertTrue(self.host.focus_mode)
        self.assertTrue(self.dock.isHidden(), "F11 должен скрывать нижний док")
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_F11, False))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden(), "повторный F11 возвращает док")

    def test_dock_hidden_not_destroyed(self):
        self.host._set_focus_mode(True)
        self.host._set_focus_mode(False)
        self.assertIs(self.host.bottom_dock, self.dock, "виджет дока не пересоздаётся")
        self.assertIsNone(self.dock.parent(), "родитель/владелец дока не меняется")

    def test_esc_ignored_when_focus_inactive(self):
        self.assertFalse(
            self.host._handle_focus_hotkey(Qt.Key_Escape, False),
            "Esc без фокуса уходит в штатную обработку (стоп/сброс выделения)",
        )
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden())

    def test_esc_exits_only_active_focus(self):
        self.host._set_focus_mode(True)
        self.assertTrue(self.dock.isHidden())
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_Escape, False))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden())

    def test_key_autorepeat_ignored(self):
        self.assertFalse(self.host._handle_focus_hotkey(Qt.Key_F11, True))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden())

    def test_status_bar_shows_focus_hint(self):
        self.host._set_focus_mode(True)
        self.assertIn("Фокус", self.host.status_info_lbl.text())
        self.host._set_focus_mode(False)
        self.assertNotIn("Фокус", self.host.status_info_lbl.text())

    def test_menu_has_focus_action(self):
        src = inspect.getsource(MainWindow._on_show_main_menu)
        self.assertIn("focus_mode", src, "пункт меню берёт текст из i18n-ключа focus_mode")
        self.assertIn('icon("maximize"', src, "у пункта меню иконка maximize")
        self.assertIn("_set_focus_mode", src, "пункт меню переключает режим фокуса")

    def test_eventfilter_guards_popups_and_dialogs(self):
        src = inspect.getsource(MainWindow.eventFilter)
        self.assertIn("_handle_focus_hotkey", src)
        self.assertIn("activePopupWidget", src, "открытое меню не перехватывается")
        self.assertIn("activeModalWidget", src, "открытый диалог не перехватывается")
        self.assertLess(
            src.index("_handle_focus_hotkey"),
            src.index("Qt.Key_Space"),
            "F11/Esc фокуса обрабатываются раньше остальных горячих клавиш",
        )

    def test_build_ui_stores_bottom_dock(self):
        self.assertIn("self.bottom_dock = dock", inspect.getsource(MainWindow._build_ui))
        self.assertIn("self.focus_mode: bool = False", inspect.getsource(MainWindow.__init__))


class FocusI18nTests(unittest.TestCase):
    """B5.5: ключи режима фокуса есть в ru и en, без raw-ключей."""

    def test_focus_keys_in_ru_and_en(self):
        for key in ("focus_mode", "focus_hint"):
            for lang in ("ru", "en"):
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"{key} пуст в {lang}")
                self.assertNotEqual(val, key, f"{key} — raw-ключ в {lang}")


class CountInTerminologyTests(unittest.TestCase):
    """B5.5: устаревшая приписка «(+N)» заменена единой терминологией отсчёта."""

    def test_suffix_ru_en_and_off(self):
        self.assertEqual(_FocusHost(lang="ru")._count_in_suffix(), " · Отсчёт: 1 такт")
        self.assertEqual(_FocusHost(lang="en")._count_in_suffix(), " · Count-in: 1 bar")

        off = _FocusHost()
        off.count_in_loop_mode = "off"
        self.assertEqual(off._count_in_suffix(), "")

        zero = _FocusHost()
        zero.count_in_bars = 0
        self.assertEqual(zero._count_in_suffix(), "")

    def test_loop_status_has_no_legacy_plus_suffix(self):
        src = inspect.getsource(MainWindow._sync_minimap_loop_visuals)
        self.assertNotIn("(+{", src, "устаревшая приписка «(+N)» удалена")
        self.assertIn("_count_in_suffix", src, "статус петли использует единую терминологию")


if __name__ == "__main__":
    unittest.main()
