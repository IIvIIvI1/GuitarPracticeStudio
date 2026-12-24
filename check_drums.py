from core.gp_importer import open_gp_file

path = r"C:\Users\дажацкдбдк\Desktop\Табы\korol_i_shut-golyie_koki.gp4"  # <-- подставьте путь к «Голые Коки»
handle = open_gp_file(path, sample_rate=48000)
song = handle.get_song()

for tr in song.tracks:
    if tr.instrument_role == "drums" or "Поруч" in tr.name:
        print("Трек:", tr.index, tr.name, "| role:", tr.instrument_role)
        total_notes = 0
        for m in tr.measures[:16]:
            beats_info = []
            for b in m.beats:
                ns = [(n.string, n.fret, n.velocity) for n in b.notes]
                if ns:
                    total_notes += len(ns)
                    beats_info.append(ns)
            print(f"  Такт {m.index + 1}: beats={len(m.beats)}, notes={beats_info[:5]}")
        print("Всего нот в первых 16 тактах:", total_notes)