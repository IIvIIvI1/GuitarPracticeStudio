# Архитектура GuitarPracticeStudio

```mermaid
flowchart TD
    Main["main.py"] --> MW["ui/main_window.py"]
    MW --> Adapt["ui/song_adapter.py"]
    MW --> Scroll["ui/widgets/scroll_track_widget.py"]
    MW --> Fret["ui/widgets/fretboard_widget.py"]
    MW --> Minimap["ui/widgets/minimap_widget.py"]
    Adapt --> Importer["core/gp_importer.py"]
    Importer --> Models["core/models.py"]
    MW --> Transport["core/transport.py"]
    Transport --> AudioOut["core/audio_out.py"]
    Transport --> Synth["core/synth_engine.py"]
    MW --> Exercises["core/exercises.py"]
    Exercises --> ExStore["storage/exercise_store.py"]
    MW --> AppStorage["storage/app_storage.py"]
```