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
* **MP3 / WAV Backing Track Sync:** Attach an original recording to a tab, decode it in the background (48 kHz stereo, up to 15 min), balance «Synth ↔ Original», auto-fit the intro offset within **±15 s** (two-stage FFT peak correlation), and edit a monotonic sync-point map right on the minimap — with readable Tab/MP3 peak lanes (28 px each), bar grid (`T.1 / T.5…`), per-point tooltips `Bar N (mm:ss.d) ↔ MP3 mm:ss.d` and instant junction audition.
* **Loop Slowdown & Transpose:** Slow down and transpose A–B loops for both synth and MP3 (WSOLA), transpose audio by **−6..+6 semitones** (tabs and `Song` stay untouched), LRU loop stretch cache (loops ≤ 30 s).
* **Capo Support:** Capo fret is parsed from GPIF and legacy files, notes sound transposed, and the fretboard shows the capo bar with a `Capo N` badge.
* **Smart A–B Loop & Count-In Trainer:** Loop any bar range with customizable count-in (metronome clicks or musical pre-roll from the previous bar) and first-pass-only or every-pass ramp options.
* **Distraction-Free Focus Mode (`F11` / `Esc`):** Hides control cards so you can focus purely on the fretboard and tabs.
* **Non-Destructive Tab Edits & Bilingual UI:** Edit frets/strings safely without corrupting original files, and switch between **EN** and **RU** on the fly.

### 🗺️ Development Roadmap
* **Done — Core & Audio Engine:** 6-format parser, SF2 synth engine, WSOLA time-stretch, thread-safe transport, and automated `unittest` suite.
* **Done — Studio Dark UI, 60 FPS Polish & Smart Loop Ramp:** Warm low-fatigue dark palette, SVG icons, 3 bars per screen with note capsules, playhead glow, fretboard afterglow, song section markers, count-in/pre-roll trainer, Focus Mode (`F11`/`Esc`), and adaptive minimap.
* **Done — Backing Track Sync & Transpose (Stage C):** MP3/WAV binding with background decoding and volume balance, monotonic sync-point editor with 1x/2x/4x zoom, ±15 s auto-fit by attack peaks, visual sync lanes with bar grid, loop slowdown/transpose for MP3, capo support, and compact mixer cards.
* **Next — Dedicated Drum Kit & SF2 Folder Scanner (Stage D):** Separate drum SF2 bank slot and automatic SF2 folder scanning.
* **Planned — Interactive Practice Feedback & Exercise Generator (Stage E):** Live guitar audio input calibration (VU + noise gate + Quick Ping Check), rhythm timing feedback (`Early / On Time / Late`), and a spaced-repetition exercise generator.

### 🚀 Quick Start
1. **Windows Executable (Recommended):** Download the latest release archive from the [Releases](../../releases) section, extract it, and run `GuitarPracticeStudio.exe`.
2. **From Source (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com/IIvIIvI1/GuitarPracticeStudio.git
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
* **Синхронизация с MP3/WAV (минусовка):** привязка оригинальной записи к табулатуре, фоновое декодирование (48 кГц, стерео, до 15 минут), баланс «Синтезатор ↔ Оригинал», **авто-подгон** вступления в диапазоне **±15 с** (двухступенчатая FFT-корреляция пиков атак) и редактор монотонной карты опорных точек прямо на мини-карте — с читаемыми дорожками пиков Tab/MP3 (по 28 px), сеткой тактов (`Т.1 / Т.5…`), подсказкой `Такт N (мм:сс.д) ↔ MP3 мм:сс.д` и мгновенной проверкой стыка на слух.
* **Замедление и транспонирование петли:** петля A–B замедляется и транспонируется и для синтезатора, и для MP3 (WSOLA), смена строя **−6..+6 полутонов** только для звука (табы и `Song` не меняются), LRU-кэш растянутых петель (петли ≤ 30 с).
* **Поддержка каподастра:** лад каподастра читается из GPIF и legacy-файлов, ноты звучат транспонированно, на грифе — планка каподастра и подпись `Капо N`.
* **Умная петля A–B и разгон (Count-in / Pre-roll):** зацикливание любого участка с отсчётом метронома или музыкальным подводом по предыдущему такту (только на первом круге или на каждом повторе).
* **Режим фокуса (`F11` / `Esc`):** скрывает нижние панели управления, оставляя на экране только табулатуру и гриф.
* **Безопасные правки табов и двуязычный интерфейс:** редактирование аппликатур без перезаписи исходного файла и мгновенное переключение **RU / EN**.

### 🗺️ План развития (Roadmap)
* **Готово — Ядро и звуковой движок:** парсер 6 форматов GP, синтезатор SF2, замедление WSOLA, потокобезопасный транспорт и автотесты (`unittest`).
* **Готово — Студийный интерфейс, полировка 60 FPS и умный разгон петли:** тёплая тёмная палитра, SVG-иконки, 3 такта на экран с капсулами нот, свечение курсора, послесвечение нот на грифе, закладки секций, отсчёт Count-in / Pre-roll, Режим фокуса (`F11`/`Esc`) и адаптивная мини-карта.
* **Готово — Синхронизация с MP3/WAV и транспонирование (Этап C):** привязка минусовки с фоновым декодированием и балансом громкости, редактор опорных точек с зумом 1x/2x/4x, авто-подгон ±15 с по пикам атак, наглядные дорожки пиков с сеткой тактов, замедление/транспонирование MP3 на петле, каподастр и компактные карточки микшера.
* **Далее — Отдельный банк ударных и сканер папки SF2 (Этап D):** второй слот для ударного SF2-банка и автоматический поиск банков в папке.
* **В планах — Интерактивный «Учитель» и генератор упражнений (Этап E):** калибровка гитарного входа (VU + Noise Gate + Quick Ping Check), диагностика попадания в ритм («Раньше / Точно / Позже») и генератор упражнений с интервальными повторениями.

### 🚀 Быстрый запуск
1. **Готовая сборка для Windows (без установки Python):** скачайте архив из раздела [Releases](../../releases), распакуйте и запустите `GuitarPracticeStudio.exe`.
2. **Запуск из исходного кода (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com/IIvIIvI1/GuitarPracticeStudio.git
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
