import numpy as np
import tinysoundfont

sf2 = r"E:\GuitarPracticeStudio v2.0\storage\user_bank.sf2"
synth = tinysoundfont.Synth(samplerate=48000)
sfid = synth.sfload(sf2)
print("sfid =", sfid)

for bank, prog in [(128, 0), (0, 0), (128, 48)]:
    try:
        synth.program_select(9, sfid, bank, prog)
        synth.noteon(9, 36, 110)   # Kick
        synth.noteon(9, 38, 110)   # Snare
        buf = synth.generate(24000)  # 0.5 сек
        arr = np.frombuffer(buf, dtype=np.float32).reshape(-1, 2)
        peak = float(np.abs(arr).max())
        rms = float(np.sqrt((arr ** 2).mean()))
        print(f"bank={bank} prog={prog}: peak={peak:.4f}, rms={rms:.4f}")
        synth.noteoff(9, 36)
        synth.noteoff(9, 38)
        synth.all_notes_off()
    except Exception as e:
        print(f"bank={bank} prog={prog}: ERROR {e}")