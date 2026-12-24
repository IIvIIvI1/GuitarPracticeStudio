import os
import sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core.gp_importer import open_gp_file

fixtures = os.path.join(ROOT, "tests", "fixtures")
for name in sorted(os.listdir(fixtures)):
    if not name.lower().endswith(".gpx"):
        continue
    path = os.path.join(fixtures, name)
    handle = open_gp_file(path, sample_rate=48000)
    song = handle.get_song()
    print(f"\n=== {name} ===")
    for tr in song.tracks:
        notes = sum(len(b.notes) for m in tr.measures for b in m.beats)
        print(f"  [{tr.index}] {tr.name!r:<25} role={tr.instrument_role:<10} program={tr.program:<4} notes={notes}")