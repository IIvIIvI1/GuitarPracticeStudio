from __future__ import annotations

import json
import os

STRINGS: dict[str, dict[str, str]] = {
    "ru": {
        "lang_btn": "🇷🇺 RU",
        "open_tab": "📂 Открыть таб…",
        "demos": "🎯 Демо",
        "track_lbl": "Партия:",
        "view_tab": "Вид: Табы",
        "guitar_mode": "🎸 За гитарой (G)",
        "settings": "⚙️ Звук",
        "donate": "☕ Поддержать",
        "resume_prefix": "▶ Продолжить",
        "ex_list": "📚 Упражнения",
        "sec_nav": "НАВИГАЦИЯ И СТАРТ",
        "btn_bar_prev": "⏪ Такт",
        "btn_bar_next": "Такт ⏩",
        "btn_play": "▶ Старт",
        "btn_stop": "■ Стоп",
        "sec_loop": "УПРАЖНЕНИЕ И ПЕТЛЯ A – B",
        "btn_whole": "Весь трек",
        "chk_leadin": "Подвод +1 такт",
        "loop_whole": "Вся композиция",
        "btn_save": "💾 Сохранить",
        "btn_clean": "✓ Чисто",
        "btn_retry": "↻ Повторить",
        "btn_mark": "🚩 Метка (M)",
        "attempts": "Попыток",
        "sec_tempo": "ТЕМП (РАБОЧИЙ / ОРИГИНАЛ) И БАЛАНС",
        "btn_orig": "Ориг.",
        "mix_full": "🔊 Партия слышна",
        "mix_guide": "🔉 Тихий ориентир",
        "mix_minus": "🔇 Без партии",
        "btn_mixer": "🎚 Микшер",
        "chk_lp": "🎧 Послушать → Сыграть",
        "metro_all": "🥁 Метро: Все доли",
        "metro_bar1": "🥁 Метро: 1-я доля",
        "metro_off": "🔇 Метро: Выкл",
        "chk_preroll": "Отсчёт",
        "count_in_menu": "Отсчёт и разгон",
        "count_in_bars_0": "Отсчёт: Выкл",
        "count_in_bars_1": "Отсчёт: 1 такт",
        "count_in_bars_2": "Отсчёт: 2 такта",
        "count_in_bars_4": "Отсчёт: 4 такта",
        "count_in_mode_clicks": "Режим: клики метронома",
        "count_in_mode_preroll": "Режим: музыкальный разгон (такт A − 1)",
        "count_in_loop_first": "Разгон только на 1-м круге",
        "count_in_loop_every": "Разгон на каждом круге",
        "count_in_loop_off": "Без отсчёта",
        "count_in_hud": "Отсчёт",
        "focus_mode": "Режим фокуса (F11)",
        "focus_hint": "Фокус: F11/Esc — вернуть карточки",
        "ready_hint": "Готов · Выделите фразу и сохраните упражнение",
    },
    "en": {
        "lang_btn": "🇬🇧 EN",
        "open_tab": "📂 Open Tab…",
        "demos": "🎯 Demos",
        "track_lbl": "Track:",
        "view_tab": "View: Tabs",
        "guitar_mode": "🎸 Guitar Mode (G)",
        "settings": "⚙️ Audio",
        "donate": "☕ Donate",
        "resume_prefix": "▶ Resume",
        "ex_list": "📚 Exercises",
        "sec_nav": "NAVIGATION & PLAYBACK",
        "btn_bar_prev": "⏪ Bar",
        "btn_bar_next": "Bar ⏩",
        "btn_play": "▶ Play",
        "btn_stop": "■ Stop",
        "sec_loop": "EXERCISE & A – B LOOP",
        "btn_whole": "Full Song",
        "chk_leadin": "Lead-in +1 bar",
        "loop_whole": "Full track",
        "btn_save": "💾 Save",
        "btn_clean": "✓ Clean",
        "btn_retry": "↻ Retry",
        "btn_mark": "🚩 Mark (M)",
        "attempts": "Retries",
        "sec_tempo": "TEMPO (WORKING / ORIGINAL) & MIX",
        "btn_orig": "Orig.",
        "mix_full": "🔊 Part Full",
        "mix_guide": "🔉 Quiet Guide",
        "mix_minus": "🔇 Part Muted",
        "btn_mixer": "🎚 Mixer",
        "chk_lp": "🎧 Listen → Play",
        "metro_all": "🥁 Metro: All beats",
        "metro_bar1": "🥁 Metro: Beat 1",
        "metro_off": "🔇 Metro: Off",
        "chk_preroll": "Count-in",
        "count_in_menu": "Count-in & pre-roll",
        "count_in_bars_0": "Count-in: Off",
        "count_in_bars_1": "Count-in: 1 bar",
        "count_in_bars_2": "Count-in: 2 bars",
        "count_in_bars_4": "Count-in: 4 bars",
        "count_in_mode_clicks": "Mode: metronome clicks",
        "count_in_mode_preroll": "Mode: musical pre-roll (bar A − 1)",
        "count_in_loop_first": "Pre-roll on 1st pass only",
        "count_in_loop_every": "Pre-roll on every pass",
        "count_in_loop_off": "No count-in",
        "count_in_hud": "Count-in",
        "focus_mode": "Focus Mode (F11)",
        "focus_hint": "Focus: F11/Esc to restore panels",
        "ready_hint": "Ready · Select a phrase with A–B and save as an exercise",
    },
}

def load_lang(storage_dir: str) -> str:
    path = os.path.join(storage_dir, "lang.json")
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                val = json.load(f).get("lang", "ru")
                return val if val in STRINGS else "ru"
        except (OSError, ValueError):
            pass
    return "ru"

def save_lang(storage_dir: str, lang: str) -> None:
    os.makedirs(storage_dir, exist_ok=True)
    path = os.path.join(storage_dir, "lang.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"lang": lang}, f)

def tr(lang: str, key: str) -> str:
    return STRINGS.get(lang, STRINGS["ru"]).get(key, key)
