import numpy as np
from core.gp_importer import open_gp_file
from core.synth_engine import SynthEngine
from storage.app_storage import AppStorage

storage = AppStorage(r"E:\GuitarPracticeStudio v2.0\storage")
bank = storage.get_active_user_bank()
print("Bank:", bank)

# r"..." — сырая строка, обратные слэши не считаются спецсимволами
path = r"C:\Users\дажацкдбдк\Desktop\Табы\korol_i_shut-golyie_koki.gp4"

handle = open_gp_file(path, sample_rate=48000)
song = handle.get_song()

for t in song.tracks:
    notes_count = sum(len(b.notes) for m in t.measures for b in m.beats)
    print(f"[{t.index}] {t.name!r} role={t.instrument_role} prog={t.program} vol={t.volume} muted={t.is_muted} notes={notes_count}")

synth = SynthEngine(user_bank_path=bank)
buffers = synth.render_all_tracks_1x(song, master_gain=0.85)
for idx, buf in buffers.items():
    peak = float(np.abs(buf).max()) if buf.size else 0.0
    rms = float(np.sqrt((buf ** 2).mean())) if buf.size else 0.0
    print(f"buf[{idx}] peak={peak:.4f} rms={rms:.4f} shape={buf.shape}")