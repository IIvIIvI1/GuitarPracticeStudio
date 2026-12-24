# Test Fixtures

This folder holds **local-only** `.gp*` / `.gtp` / `.gpx` tabulature files
used by `tests/test_parsers.py` to verify parsing of all 6 Guitar Pro formats.

## Why not in Git?

The fixtures contain tabulatures of copyrighted songs and are therefore
**excluded from the public repository** via `.gitignore`.

If you clone this project, parser tests will be **skipped automatically**
(see `test_parsers.py`, `self.skipTest` for missing fixtures) — they will
not fail.

## Expected files (optional, for local testing)

Place one file of each format in this folder to enable full parser tests:

| Format | Extension |
|---|---|
| Guitar Pro 3 | `.gp3` |
| Guitar Pro 4 | `.gp4` |
| Guitar Pro 5 | `.gp5` |
| Guitar Pro 6 (BCFZ) | `.gpx` |
| Guitar Pro 7/8 (ZIP+GPIF) | `.gp` |
| Guitar Pro TablEdit | `.gtp` |

Minimum: 2–4 bars, any simple riff. Files are excluded from Git and
never published.

## For public release

If you want parser tests to run on CI / fresh clones, generate your own
minimal fixtures (2–4 bars, <50 KB each) via Guitar Pro or TuxGuitar,
add them to the repo with a permissive license (CC0), and remove the
corresponding lines from `.gitignore`.