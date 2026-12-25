import inspect
import os
import sys
import unittest

# Тест работает без реального экрана и без звуковой карты
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ui.main_window import MainWindow, reset_loop_bounds


class _FakeTrack:
    def __init__(self, measures: int) -> None:
        self.measures = [object() for _ in range(measures)]


class _FakeSong:
    """Минимальная песня: важно только количество тактов в первом треке."""

    def __init__(self, measures: int) -> None:
        self.tracks = [_FakeTrack(measures)]


class _LoopHost:
    """Носитель только полей петли — без окна, звука и SF2."""

    def __init__(self, active: bool, m_start: int, m_end: int, lead_in_bars: int) -> None:
        self.loop_active = active
        self.loop_m_start = m_start
        self.loop_m_end = m_end
        self.lead_in_bars = lead_in_bars


class LoopResetTests(unittest.TestCase):
    """B5.2.1: новая песня сбрасывает петлю A-B, но сохраняет lead_in_bars."""

    def test_new_song_resets_loop_and_keeps_lead_in_bars(self):
        host = _LoopHost(active=True, m_start=1, m_end=2, lead_in_bars=2)
        song = _FakeSong(9)

        MainWindow._reset_loop_for_new_song(host, song)

        self.assertFalse(host.loop_active, "петля A-B должна выключаться у новой песни")
        self.assertEqual(
            (host.loop_m_start, host.loop_m_end),
            (0, 8),
            "границы петли должны стать полным диапазоном новой песни (0..N-1)",
        )
        self.assertEqual(host.lead_in_bars, 2, "настройка предотсчёта не должна затираться")

        # Сброс подключён в оба пути загрузки песни
        for name in ("_open_tab_path", "_load_builtin_demo"):
            src = inspect.getsource(getattr(MainWindow, name))
            self.assertIn(
                "self._reset_loop_for_new_song(song)",
                src,
                f"{name} должен сбрасывать петлю A-B у новой песни",
            )

        # Граничные случаи нормализации диапазона тактов
        self.assertEqual(reset_loop_bounds(0), (0, 0))
        self.assertEqual(reset_loop_bounds(1), (0, 0))
        self.assertEqual(reset_loop_bounds(4), (0, 3))


if __name__ == "__main__":
    unittest.main()
