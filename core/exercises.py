"""Генератор интерактивных гитарных упражнений, гамм и разминок с картой бокса на грифе."""

ROOT_FRETS = {
    "E": 0, "F": 1, "F#": 2, "G": 3, "G#": 4, "A": 5,
    "A#": 6, "B": 7, "C": 8, "C#": 9, "D": 10, "D#": 11,
}
ROOT_ORDER = ["A", "E", "G", "C", "D", "B", "F", "F#"]

EXERCISE_LIST = [
    "Разминка «Паук» (1-2-3-4)",
    "Минорная пентатоника (Бокс 1)",
    "Натуральный минор (3 ноты на струну)",
    "Мажорная гамма (Ионийский лад)",
    "Перебор аккордов (Am – F – C – G)",
    "Легато (Hammer-on разминка)",
]

def _collect_box(segs, root_pcs=None):
    """Собирает уникальные позиции (струна, лад, is_root) для фоновой отрисовки бокса на грифе."""
    open_midi = {1: 64, 2: 59, 3: 55, 4: 50, 5: 45, 6: 40}
    seen = set()
    box = []
    for s in segs:
        for st, fr in s.get("pos") or []:
            if (st, fr) not in seen:
                seen.add((st, fr))
                pc = (open_midi.get(st, 64) + fr) % 12
                is_root = bool(root_pcs and pc in root_pcs)
                box.append((st, fr, is_root))
    return box

def build_exercise(name, root_note="A", bpm=90):
    base = ROOT_FRETS.get(root_note, 5)
    if base == 0:
        base = 12

    root_pc = ROOT_FRETS.get(root_note, 5) % 12
    segs = []
    title = f"{name} ({root_note})"

    if "Паук" in name:
        start_f = max(1, min(12, base))
        for st in range(6, 0, -1):
            for step in range(4):
                segs.append({"pos": [(st, start_f + step)], "duration": 0.5, "tech": {}, "chord": ""})
        for st in range(1, 7):
            for step in range(3, -1, -1):
                segs.append({"pos": [(st, start_f + step)], "duration": 0.5, "tech": {}, "chord": ""})
        box = _collect_box(segs)

    elif "пентатоника" in name.lower():
        b = 0 if root_note == "E" else ROOT_FRETS.get(root_note, 5)
        offsets = [
            (6, 0), (6, 3),
            (5, 0), (5, 2),
            (4, 0), (4, 2),
            (3, 0), (3, 2),
            (2, 0), (2, 3),
            (1, 0), (1, 3),
        ]
        seq = offsets + list(reversed(offsets[:-1]))
        for st, d in seq:
            segs.append({"pos": [(st, b + d)], "duration": 0.5, "tech": {}, "chord": f"{root_note}m"})
        box = _collect_box(segs, root_pcs={root_pc})

    elif "Натуральный минор" in name:
        b = max(1, ROOT_FRETS.get(root_note, 5))
        pattern = [
            (6, 0), (6, 2), (6, 3),
            (5, 0), (5, 2), (5, 3),
            (4, 0), (4, 2), (4, 4),
            (3, 0), (3, 2), (3, 4),
            (2, 1), (2, 3), (2, 5),
            (1, 1), (1, 3), (1, 5),
        ]
        for st, d in pattern + list(reversed(pattern[:-1])):
            segs.append({"pos": [(st, b + d)], "duration": 0.5, "tech": {}, "chord": f"{root_note}m"})
        box = _collect_box(segs, root_pcs={root_pc})

    elif "Мажорная гамма" in name:
        b = max(1, ROOT_FRETS.get(root_note, 5))
        pattern = [
            (6, 0), (6, 2), (6, 4),
            (5, 0), (5, 2), (5, 4),
            (4, 1), (4, 2), (4, 4),
            (3, 1), (3, 2), (3, 4),
            (2, 2), (2, 4), (2, 5),
            (1, 2), (1, 4), (1, 5),
        ]
        for st, d in pattern + list(reversed(pattern[:-1])):
            segs.append({"pos": [(st, b + d)], "duration": 0.5, "tech": {}, "chord": root_note})
        box = _collect_box(segs, root_pcs={root_pc})

    elif "Перебор" in name:
        chords = [
            ("Am", [(5, 0), (4, 2), (3, 2), (2, 1), (1, 0), (2, 1), (3, 2), (4, 2)]),
            ("F",  [(4, 3), (3, 2), (2, 1), (1, 1), (2, 1), (3, 2), (4, 3), (3, 2)]),
            ("C",  [(5, 3), (4, 2), (3, 0), (2, 1), (1, 0), (2, 1), (3, 0), (4, 2)]),
            ("G",  [(6, 3), (5, 2), (4, 0), (3, 0), (2, 0), (1, 3), (2, 0), (3, 0)]),
        ]
        for ch_name, notes in chords:
            for st, fr in notes:
                segs.append({"pos": [(st, fr)], "duration": 0.5, "tech": {}, "chord": ch_name})
        box = _collect_box(segs)

    else:
        b = max(1, min(12, base))
        for st in range(6, 0, -1):
            segs.append({"pos": [(st, b)], "duration": 0.5, "tech": {}, "chord": ""})
            segs.append({"pos": [(st, b + 2)], "duration": 0.5, "tech": {f"{st}:{b + 2}": "hammer"}, "chord": ""})
            segs.append({"pos": [(st, b + 3)], "duration": 0.5, "tech": {f"{st}:{b + 3}": "hammer"}, "chord": ""})
            segs.append({"pos": [(st, b + 2)], "duration": 0.5, "tech": {}, "chord": ""})
        box = _collect_box(segs, root_pcs={root_pc})

    return {
        "path": f"exercise://{name}_{root_note}",
        "title": title,
        "tempo": int(bpm),
        "beats_per_bar": 4.0,
        "tracks": [{"name": "Упражнение", "is_bass": False, "segments": segs}],
        "active_track": 0,
        "segments": segs,
        "scale_box": box,
    }
