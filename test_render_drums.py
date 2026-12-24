import os
import glob
import numpy as np
from core.gp_importer import open_gp_file
from core.synth_engine import SynthEngine
from storage.app_storage import AppStorage


def find_gp_file() -> str:
    # 1) Пробуем взять последнюю папку из storage/tabs_dir.json
    storage_dir = r"E:\GuitarPracticeStudio v2.0\storage"
    candidates: list[str] = []

    tabs_cfg = os.path.join(storage_dir, "tabs_dir.json")
    if os.path.isfile(tabs_cfg):
        try:
            import json
            with open(tabs_cfg, "r", encoding="utf-8") as f:
                d = json.load(f)
            folder = str(d.get("tabs_dir", "")).strip()
            if folder and os.path.isdir(folder):
                candidates.extend(glob.glob(os.path.join(folder, "*.gp")))
                candidates.extend(glob.glob(os.path.join(folder, "*.gpx")))
                candidates.extend(glob.glob(os.path.join(folder, "*.gp5")))
        except Exception:
            pass

    # 2) Ищем в типичных местах проекта
    for root in (
        r"E:\GuitarPracticeStudio v2.0\tabs",
        r"E:\GuitarPracticeStudio v2.0\songs",
        r"E:\GuitarPracticeStudio v2.0",
    ):
        if os.path.isdir(root):
            candidates.extend(glob.glob(os.path.join(root, "*.gp")))
            candidates.extend(glob.glob(os.path.join(root, "*.gpx")))
            candidates.extend(glob.glob(os.path.join(root, "*.gp5")))

    # Фильтр по «Голые Коки» (если такой есть)
    for c in candidates:
        name = os.path.basename(c).lower()
        if "гол" in name and "кок" in name:
            return c

    if candidates:
        return candidates[0]
    return input("Введите полный путь к .gp файлу: ").strip().strip('"')


def main():
    storage = AppStorage(r"E:\GuitarPracticeStudio v2.0\storage")
    bank = storage.get_active_user_bank()
    print("Bank:", bank)

    synth = SynthEngine(user_bank_path=bank)

    path = find_gp_file()
    print("File:", path)

    handle = open_gp_file(path, sample_rate=48000)
    song = handle.get_song()

    print("\nTracks:")
    for t in song.tracks:
        notes_count = sum(len(b.notes) for m in t.measures for b in m.beats)
        print(f"  [{t.index}] {t.name!r} role={t.instrument_role} prog={t.program} notes={notes_count}")

    print("\nRender per-track buffers...")
    buffers = synth.render_all_tracks_1x(song, master_gain=0.85)
    for idx, buf in buffers.items():
        peak = float(np.abs(buf).max()) if buf.size else 0.0
        rms = float(np.sqrt((buf ** 2).mean())) if buf.size else 0.0
        print(f"  track {idx}: shape={buf.shape}, peak={peak:.4f}, rms={rms:.4f}")


if __name__ == "__main__":
    main()