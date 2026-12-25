# 🎸 Guitar Practice Studio (GPS STUDIO) v2.0

**Language:** [English](#-english) | [Русский](#-русский)

> **v2.0** — A fast, native 60 FPS desktop guitar practice trainer built with Python (PySide6 + WASAPI + TinySoundFont). Focused on deliberate daily practice without game gimmicks, 3D clutter, or bloated DAW menus.

<!-- Replace the line below with a real screenshot once B5 is finished:
![Guitar Practice Studio UI](docs/preview.png)
-->

---

## 🇬🇧 English

### ✨ Core Capabilities
* **All Major Tab Formats:** Opens `.gp3`, `.gp4`, `.gp5`, `.gpx` (BCFZ/BCFS), `.gp`, and `.gtp` files with full repeat and alternate-ending unfolding.
* **Live SoundFont Audio (SF2):** Low-latency WASAPI playback at 48 kHz using a single `TinySoundFont` engine with dedicated percussion channel mapping.
* **60 FPS Scrolling Tabs & Interactive Fretboard:** Hardware-friendly `QPainter` rendering with playhead glow, note afterglow, string color coding, and section bookmarks.
* **Pitch-Preserving Slowdown (WSOLA):** Slow down tricky riffs without altering guitar pitch, plus fast resampling for full-track previews.
* **Smart A–B Loop & Count-In Trainer:** Loop any bar range with customizable count-in (metronome clicks or musical pre-roll from the previous bar) and first-pass-only or every-pass ramp options.
* **Distraction-Free Focus Mode (`F11` / `Esc`):** Hides control cards so you can focus purely on the fretboard and tabs.
* **Non-Destructive Tab Edits & Bilingual UI:** Edit frets/strings safely without corrupting original files, and switch between **EN** and **RU** on the fly.

### 🗺️ Development Roadmap
* **Done — Core & Audio Engine:** 6-format parser, SF2 synth engine, WSOLA time-stretch, thread-safe transport, and automated `unittest` suite.
* **Done — Studio Dark UI & SVG Iconography:** Warm low-fatigue dark palette, vector icon set, streamlined header, and loop zone visualization.
* **In Progress — 60 FPS Polish & Smart Loop Ramp:** Playhead glow, fretboard afterglow, song section markers, count-in/pre-roll trainer, and Focus Mode (`F11`/`Esc`).
* **Next — Backing Track Sync & Transpose:** MP3/WAV alignment with timeline anchoring, volume crossfade, loop slowdown, and pitch transpose (`-6..+6` semitones).
* **Planned — Dedicated Drum Kit & Interactive Practice Feedback:** Separate drum SF2 bank slot, live guitar audio input calibration, rhythm timing feedback (`Early / On Time / Late`), and spaced-repetition etude generator.

### 🚀 Quick Start
1. **Windows Executable (Recommended):** Download the latest release archive from the [Releases](../../releases) section, extract it, and run `GuitarPracticeStudio.exe`.
2. **From Source (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com
   cd GuitarPracticeStudio
   pip install -r requirements.txt
   python main.py
   ```
   *(Place your `.sf2` SoundFont bank into `storage/user_bank.sf2` or select one in settings.)*

### ☕ Support & Community
* **YouTube Channel:** [https://www.youtube.com/@IIvIIvIIGUITAR](https://youtube.com)
* **Support the Project:** [donatepay.ru/don/1547978](DonationPay)

### ⚖️ License
Licensed under **GNU AGPL-3.0**. See [LICENSE](LICENSE) for details.

---

## 🇷🇺 Русский

> **v2.0** — Быстрый нативный десктопный тренажёр (60 FPS) для ежедневного разбора гитарных партий по табулатурам с живым звуком (SF2). Никаких 3D-игр, очков и перегруженных меню DAW — только удобный студийный инструмент для занятий.

### ✨ Основные возможности
* **Поддержка 6 форматов табулатур:** открывает `.gp3`, `.gp4`, `.gp5`, `.gpx` (BCFZ/BCFS), `.gp` и `.gtp` с корректным разворотом реприз и вольт.
* **Живой звук через SoundFont (SF2):** вывод звука через WASAPI (48 кГц) на базе `TinySoundFont` с поддержкой ударных партий.
* **Плавная дорожка табов и гриф (60 FPS):** оптимизированная отрисовка на `QPainter` со свечением курсора, затуханием отзвучавших нот, цветовой кодировкой струн и закладками секций песни.
* **Замедление без искажения высоты тона (WSOLA):** отрабатывайте сложные пассажи в медленном темпе без «плывущего» строя.
* **Умная петля A–B и разгон (Count-in / Pre-roll):** зацикливание любого участка с отсчётом метронома или музыкальным подводом по предыдущему такту (только на первом круге или на каждом повторе).
* **Режим фокуса (`F11` / `Esc`):** скрывает нижние панели управления, оставляя на экране только табулатуру и гриф.
* **Безопасные правки табов и двуязычный интерфейс:** редактирование аппликатур без перезаписи исходного файла и мгновенное переключение **RU / EN**.

### 🗺️ План развития (Roadmap)
* **Готово — Ядро и звуковой движок:** парсер 6 форматов GP, синтезатор SF2, замедление WSOLA, потокобезопасный транспорт и базовые автотесты (`unittest`).
* **Готово — Студийный интерфейс и векторные иконки:** тёплая тёмная палитра без усталости для глаз, SVG-иконки, разгруженная шапка и подсветка петли.
* **В работе — Полировка 60 FPS и умный разгон петли:** свечение курсора, послесвечение нот на грифе, закладки секций песни, отсчёт Count-in / Pre-roll и Режим фокуса (`F11`/`Esc`).
* **Далее — Синхронизация с MP3/WAV и транспонирование:** привязка минусовок к сетке тактов, баланс громкости «Синтезатор / Оригинал», замедление MP3 на петле и смена строя (`-6..+6` полутонов).
* **В планах — Отдельный банк ударных и интерактивный «Учитель»:** второй слот для ударного SF2-банка, калибровка гитарного входа (AudioIn), диагностика попадания в ритм («Раньше / Точно / Позже») и генератор подводящих упражнений.

### 🚀 Быстрый запуск
1. **Готовая сборка для Windows (без установки Python):** скачайте архив из раздела [Releases](../../releases), распакуйте и запустите `GuitarPracticeStudio.exe`.
2. **Запуск из исходного кода (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com
   cd GuitarPracticeStudio
   pip install -r requirements.txt
   python main.py
   ```
   *(Положите звуковой банк `.sf2` в `storage/user_bank.sf2` или выберите его в настройках программы.)*

### ☕ Поддержать проект
* **YouTube-канал:** [https://www.youtube.com/@IIvIIvIIGUITAR](https://youtube.com)
* **Поддержать разработку:** [donatepay.ru/don/1547978](DonationPay)

### ⚖️ Лицензия
Проект распространяется под лицензией **GNU AGPL-3.0**. Подробности в файле [LICENSE](LICENSE).
