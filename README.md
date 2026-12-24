# v2 — experimental. Свой рендерер табов + синхронизация MP3
# 🎸 Guitar Practice Studio

**Language:** English | [Русский](#-guitar-practice-studio-русская-версия)

A desktop guitar practice trainer built with Python (PySide6 + WASAPI + TinySoundFont) for daily rehearsal of Guitar Pro tablatures (`.gp3`, `.gp4`, `.gp5`, `.gpx`, `.gp`) and built-in technical etudes.

## ✨ Key Features

* **60 FPS Scrolling Tabs + Interactive Fretboard:** Smooth real-time playback with highlights for current and upcoming positions, bends, slides, and legato.
* **Pitch-Preserving Slowdown (WSOLA Time-Stretch):** Change playback speed (`½`, `-5 / +5 BPM`, `Orig.`) without lowering guitar pitch.
* **Smart `A–B` Loop & Deliberate Tempo Ramp:**
  * `+1 bar` lead-in before the loop and drumstick count-in matched to the exact time signature (`3/4`, `4/4`, `6/8`).
  * Automatic `+5 BPM` tempo increase only after two confirmed clean passes (`✓ Clean 2/2`), plus retry counter and manual hard-spot bookmarks (`M`).
* **Listen → Play Mode:** Alternates passes automatically (Pass 1 — full 100% part, Pass 2 — quiet 30% guide or backing track).
* **Guitar Mode (`G`):** Distraction-free stage layout maximizing tab visibility, showing only active notes on the fretboard, and protecting `Esc` from accidentally clearing your loop.
* **Exercise System (`.gsp`) & Bilingual UI (`EN / RU`):** Save phrases with custom tempo and notes, resume in one click, and switch interface language on the fly.
* **Built-in Warmups & Etudes:** Chromatic `1–2–3–4`, Spider walk, all 5 pentatonic boxes, blues scale with `♭5`, and classical etudes ready out of the box.

## 🚀 Quick Start

1. **Windows Executable (No Python required):** Download `GuitarPracticeStudio.exe` from the [Releases](https://github.com) page and double-click to run.
2. **From Source:**
   * Clone repository: `git clone https://github.com`
   * Install dependencies: `pip install -r requirements.txt`
   * Run: `python main.py`
   * *(Optional)* Load any `.sf2` SoundFont bank via **⚙️ Audio** for studio instrument tone.

## ☕ Support the Project

👉 **[Support on DonationPay](https://donatepay.ru/don/1547978)**

## ⚖️ License

Licensed under the **GNU Affero General Public License v3.0 (GNU AGPL-3.0)**. All derivative works and network deployments must remain open-source under AGPL-3.0. See [LICENSE](LICENSE).

---

## 🇷🇺 Русская версия

Настольный гитарный тренажёр на Python для разбора табулатур Guitar Pro и ежедневной практики.

### ✨ Основные возможности
* **Дорожка табов + гриф:** плавная прокрутка в 60 FPS с подсветкой нот и приёмов игры.
* **Замедление без потери строя:** изменение темпа (`½`, `-5 / +5 BPM`) с сохранением высоты нот (WSOLA).
* **Умная петля `A–B`:** подвод `+1 такт`, отсчёт палочек в размере такта (`3/4`, `4/4`, `6/8`) и рост темпа на `+5 BPM` после двух чистых проходов.
* **Режим «Послушать → Сыграть»:** чередование проходов (1-й круг — 100%, 2-й круг — 30% или минус).
* **Режим «За гитарой» (`G`) и языки (`RU / EN`):** крупный вид табов, фокус грифа на текущих нотах, защита `Esc` и мгновенное переключение интерфейса.
* **Упражнения (`.gsp`) и встроенные этюды:** сохранение фраз, кнопка `▶ Продолжить`, хроматика, все 5 боксов пентатоники, блюз и этюды.

### 🚀 Запуск
1. **Готовый `.exe` (без установки Python):** скачайте архив или `.exe` из раздела **Releases** справа и запустите.
2. **Из исходного кода:**
   * Клонируйте репозиторий, установите зависимости через `pip install -r requirements.txt` и запустите `python main.py`.

### ☕ Поддержать проект
* Страница автора на **https://donatepay.ru/don/1547978**: добавьте сюда вашу ссылку из старого README.

### ⚖️ Лицензия
Проект открыт под лицензией **GNU AGPL-3.0**. Подробности — в файле `LICENSE`.
