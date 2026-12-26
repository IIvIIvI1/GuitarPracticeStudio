"""C3: интеграционные тесты Transport + LoopStretchCache + pitch-shift.

Проверяется: set_pitch (clamp, без Song-мутации), инвалидация кэша петель,
сборка петли со speed+pitch (длина, скорость в AudioOut), MP3 loop-буфер с
аффинным снимком, get_clocks в петле, повторное использование кэша,
инвалидация по границам петли, полная песня -> ресемпл без WSOLA,
ударные не транспонируются.
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import loop_stretch_cache as lsc
from core.models import Beat, LoopRegion, Measure, Note, Song, Track
from core.pitch_shift import effective_pitch_for_role
from core.transport import BuildState, Transport

SR = 48000
SOURCE_SHA = "src-sha-c3"


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    """Двойник AudioOut: пишет публикации буферов и снимков MP3."""

    def __init__(self, sr=SR):
        self.sample_rate = sr
        self.mp3_mixer = None
        self.mp3_state = None
        self.prepared_calls = []
        self.play_state = (False, 0, 0)
        self.is_running = False

    def set_mp3_mixer(self, mixer):
        self.mp3_mixer = mixer

    def set_mp3_state(self, state):
        self.mp3_state = state

    def set_prepared_audio(self, **kwargs):
        self.prepared_calls.append(kwargs)

    def get_smooth_playback_state(self):
        return self.play_state

    def seek_in_buffer(self, sample):
        pass

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False


def _sine(seconds=1.0, freq=440.0, sr=SR, amp=0.4):
    n = int(sr * seconds)
    t = np.arange(n, dtype=np.float64) / float(sr)
    mono = (amp * np.sin(2.0 * np.pi * float(freq) * t)).astype(np.float32)
    return np.column_stack([mono, mono])


def _peak_hz(buf, sr=SR):
    data = np.asarray(buf, dtype=np.float64)
    if data.ndim == 2:
        data = data[:, 0]
    if data.shape[0] < 32:
        return 0.0
    spec = np.abs(np.fft.rfft(data * np.hanning(data.shape[0])))
    freqs = np.fft.rfftfreq(data.shape[0], 1.0 / float(sr))
    return float(freqs[int(np.argmax(spec))])


def _song(total=SR * 4, with_drums=False):
    half = total // 2
    measures = [
        Measure(index=0, time_sig=(4, 4), start_sample=0, duration_sample=half, tempo_bpm=120.0),
        Measure(index=1, time_sig=(4, 4), start_sample=half, duration_sample=total - half, tempo_bpm=120.0),
    ]
    for m in measures:
        m.beats.append(
            Beat(
                start_sample=m.start_sample,
                duration_sample=m.duration_sample // 4,
                notes=[Note(string=0, fret=5, start_sample=m.start_sample, duration_sample=SR // 4)],
            )
        )
    guitar = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures=measures,
    )
    tracks = [guitar]
    if with_drums:
        drums = Track(
            index=1,
            name="Drums",
            instrument_role="drums",
            program=0,
            channel_hint=9,
            measures=measures,
        )
        tracks.append(drums)
    return Song(title="C3", sample_rate=SR, tracks=tracks, is_expanded=True)


def _wait_for(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def _wait_ready(tr, timeout=15.0):
    return _wait_for(
        lambda: (not tr.is_rebuilding_buffer) and tr.build_state == BuildState.READY,
        timeout,
    )


def _write_wav(path, seconds=2.5, sr=SR, value=0.25):
    n = int(sr * seconds)
    data = np.full((n, 2), value, dtype=np.float32)
    sf.write(str(path), data, int(sr), subtype="FLOAT")
    return path


class TransportPitchBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.song = _song()
        self.wav = _write_wav(os.path.join(self.tmp, "song.wav"))
        self._transports = []

    def tearDown(self):
        for tr in self._transports:
            try:
                tr.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    def _make_transport(self, audio=None, song=None, source_sha=SOURCE_SHA):
        tr = Transport(
            _FakeHandle(song if song is not None else self.song),
            audio if audio is not None else _FakeAudio(),
            synth=None,
            song_ref="song.gp5",
            storage_dir=self.tmp,
            source_sha256=source_sha,
        )
        self._transports.append(tr)
        return tr

    def _prepare(self, tr, song, seconds=4.0, freq=440.0):
        """Имитирует готовые буферы синтезатора (по одному на трек)."""
        n_tracks = max(1, len(song.tracks))
        buf = _sine(seconds, freq)
        tr._track_buffers_1x = [buf.copy() for _ in range(n_tracks)]
        tr._track_volumes = [1.0] * n_tracks
        tr._track_muted = [False] * n_tracks
        tr._tracks_ready = True
        tr._build_state = BuildState.READY
        return tr

    def _set_loop(self, tr, start, end, speed=1.0):
        tr.current_speed_factor = speed
        tr.loop = LoopRegion(start, end, speed)

    def _rebuild_and_wait(self, tr, audio, keep_pos=False, with_preroll=False):
        before = len(audio.prepared_calls)
        tr._build_state = BuildState.IDLE
        tr._rebuild_playback_buffer_async(keep_pos=keep_pos, with_preroll=with_preroll)
        self.assertTrue(_wait_ready(tr), "пересборка буфера не завершилась")
        self.assertTrue(
            _wait_for(lambda: len(audio.prepared_calls) > before),
            "буфер не опубликован в AudioOut",
        )
        return audio.prepared_calls[-1]

    def _attach_and_wait(self, tr):
        self.assertTrue(tr.attach_mp3(self.wav, 0))
        self.assertTrue(_wait_for(lambda: tr.mp3_available), "MP3 не загрузился")
        return tr


class TransportPitchApiTests(TransportPitchBase):
    def test_set_pitch_clamps_and_stores(self):
        tr = self._make_transport()
        self.assertEqual(tr.pitch_semitones, 0)
        tr.set_pitch(12)
        self.assertEqual(tr.pitch_semitones, 6)
        tr.set_pitch(-12)
        self.assertEqual(tr.pitch_semitones, -6)
        tr.set_pitch("3")
        self.assertEqual(tr.pitch_semitones, 3)

    def test_set_pitch_same_value_no_rebuild(self):
        tr = self._make_transport()
        with mock.patch.object(tr, "_rebuild_playback_buffer_async") as rebuild:
            tr.set_pitch(0)
            self.assertEqual(rebuild.call_count, 0)
            tr.set_pitch(2)
            self.assertEqual(rebuild.call_count, 1)

    def test_set_pitch_invalidates_cache(self):
        tr = self._make_transport()
        buf = _sine(1.0)
        out = tr.loop_cache.get_or_compute(buf, 0, SR // 2, 0.75, 0, SR)
        self.assertIsNotNone(out)
        self.assertEqual(len(tr.loop_cache), 1)
        tr.set_pitch(3)
        self.assertEqual(len(tr.loop_cache), 0, "смена строя очищает кэш петель")

    def test_release_buffers_clears_loop_cache(self):
        tr = self._make_transport()
        buf = _sine(1.0)
        tr.loop_cache.get_or_compute(buf, 0, SR // 2, 0.75, 2, SR)
        self.assertEqual(len(tr.loop_cache), 1)
        tr.release_buffers()
        self.assertEqual(len(tr.loop_cache), 0)
        self.assertFalse(tr.mp3_loop_active)


class TransportLoopPitchTests(TransportPitchBase):
    def test_loop_with_pitch_builds_buffers(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        spd = 0.75
        self._set_loop(tr, 0, SR * 2, spd)
        tr._pitch_semitones = 3
        call = self._rebuild_and_wait(tr, audio)
        expected_len = int(round((SR * 2) / spd))
        self.assertEqual(len(call["track_bufs"]), 1)
        self.assertEqual(call["track_bufs"][0].shape[0], expected_len)
        self.assertTrue(call["is_loop"])
        self.assertAlmostEqual(call["speed_factor"], spd, places=3)
        self.assertEqual(call["orig_span_samples"], SR * 2)
        self.assertEqual(call["orig_start_sample"], 0)

    def test_pitch_and_speed_combined(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        self._set_loop(tr, 0, SR, 0.75)
        tr._pitch_semitones = 3
        call = self._rebuild_and_wait(tr, audio)
        buf = call["track_bufs"][0]
        self.assertEqual(buf.shape[0], int(round(SR / 0.75)))
        expected = 440.0 * (2.0 ** (3.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(buf) / expected, 1.0, delta=0.05)

    def test_set_pitch_triggers_loop_rebuild(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        self._set_loop(tr, 0, SR, 1.0)
        tr.set_pitch(2)
        self.assertTrue(_wait_ready(tr), "set_pitch не пересобрал буфер")
        self.assertTrue(_wait_for(lambda: len(audio.prepared_calls) > 0))
        buf = audio.prepared_calls[-1]["track_bufs"][0]
        self.assertEqual(buf.shape[0], SR, "WSOLA вернул исходную длину")
        expected = 440.0 * (2.0 ** (2.0 / 12.0))
        self.assertAlmostEqual(_peak_hz(buf) / expected, 1.0, delta=0.05)

    def test_cache_reused_between_rebuilds(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        self._set_loop(tr, 0, SR, 0.75)
        tr._pitch_semitones = 2
        with mock.patch.object(
            lsc, "pitch_shift_and_stretch", wraps=lsc.pitch_shift_and_stretch
        ) as patched:
            self._rebuild_and_wait(tr, audio)
            first_calls = patched.call_count
            self.assertEqual(first_calls, 1)
            self._rebuild_and_wait(tr, audio)
            self.assertEqual(
                patched.call_count, first_calls, "повторная сборка берёт петлю из кэша"
            )

    def test_drums_not_transposed_in_loop(self):
        song = _song(with_drums=True)
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio, song=song), song)
        self._set_loop(tr, 0, SR, 0.75)
        tr._pitch_semitones = 3
        call = self._rebuild_and_wait(tr, audio)
        guitar_buf, drums_buf = call["track_bufs"][0], call["track_bufs"][1]
        self.assertEqual(effective_pitch_for_role("drums", 3), 0)
        self.assertEqual(guitar_buf.shape[0], drums_buf.shape[0])
        self.assertAlmostEqual(
            _peak_hz(guitar_buf) / (440.0 * 2.0 ** (3.0 / 12.0)), 1.0, delta=0.05
        )
        self.assertAlmostEqual(_peak_hz(drums_buf) / 440.0, 1.0, delta=0.05)

    def test_loop_bounds_change_invalidates_overlap(self):
        tr = self._make_transport()  # треки не готовы -> set_loop_measures без пересборки
        buf = _sine(4.0)
        tr.loop_cache.get_or_compute(buf, 0, SR, 0.75, 0, SR, source_tag="synth:0")
        tr.loop_cache.get_or_compute(buf, SR * 2, SR * 3, 0.75, 0, SR, source_tag="synth:0")
        self.assertEqual(len(tr.loop_cache), 2)
        tr.set_loop_measures(0, 0, 0.75)
        keys = tr.loop_cache.keys()
        self.assertEqual(len(keys), 1)
        self.assertEqual((keys[0].start_sample, keys[0].end_sample), (SR * 2, SR * 3))

    def test_full_song_pitch_resample_only(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        tr.loop = None
        tr._pitch_semitones = 3
        call = self._rebuild_and_wait(tr, audio)
        ratio = 2.0 ** (3.0 / 12.0)
        total = self.song.total_samples()
        self.assertFalse(call["is_loop"])
        self.assertEqual(call["orig_span_samples"], total)
        self.assertEqual(call["track_bufs"][0].shape[0], int(round(total / ratio)))
        self.assertAlmostEqual(call["speed_factor"], ratio, places=4)

    def test_song_not_mutated_after_transport_pitch(self):
        audio = _FakeAudio()
        tr = self._prepare(self._make_transport(audio), self.song)
        note = self.song.tracks[0].measures[0].beats[0].notes[0]
        before = (note.string, note.fret, self.song.tracks[0].measures[0].tempo_bpm)
        self._set_loop(tr, 0, SR, 0.75)
        tr._pitch_semitones = -4
        self._rebuild_and_wait(tr, audio)
        after = (note.string, note.fret, self.song.tracks[0].measures[0].tempo_bpm)
        self.assertEqual(before, after, "Song не мутирует при транспонировании")


class TransportMp3LoopTests(TransportPitchBase):
    def _loop_with_mp3(self, spd=0.75, pitch=3, start=SR, end=SR * 2):
        audio = _FakeAudio()
        tr = self._make_transport(audio)
        self._attach_and_wait(tr)
        self._prepare(tr, self.song)
        self._set_loop(tr, start, end, spd)
        tr._pitch_semitones = pitch
        call = self._rebuild_and_wait(tr, audio)
        return tr, audio, call

    def test_mp3_loop_buffer_and_affine(self):
        spd = 0.75
        tr, audio, _call = self._loop_with_mp3(spd=spd)
        span = SR
        expected_len = int(round(span / spd))
        self.assertTrue(tr.mp3_loop_active)
        self.assertIsNotNone(audio.mp3_state)
        buf, slope, intercept = audio.mp3_state
        self.assertEqual(buf.shape[0], expected_len)
        self.assertAlmostEqual(slope, expected_len / float(span), places=5)
        self.assertEqual(intercept, int(round(-SR * (expected_len / float(span)))))
        self.assertEqual(int(intercept + SR * slope), 0, "начало петли = индекс 0")
        end_pos = int(intercept + (SR * 2 - 1) * slope)
        self.assertLessEqual(abs(end_pos - (expected_len - 1)), 2)

    def test_get_clocks_mp3_sample_in_loop(self):
        tr, audio, _call = self._loop_with_mp3()
        buf, slope, intercept = audio.mp3_state
        loop_index = 72000  # внутри петли [48000, 96000)
        audio.is_running = True
        tr._is_playing = True
        audio.play_state = (False, loop_index, 1)
        clocks = tr.get_clocks()
        self.assertEqual(clocks.audible_sample, loop_index)
        expected = int(intercept + loop_index * slope)
        self.assertEqual(clocks.mp3_sample, max(0, min(expected, buf.shape[0] - 1)))
        self.assertGreaterEqual(clocks.mp3_sample, 0)
        self.assertLess(clocks.mp3_sample, buf.shape[0])

    def test_detach_clears_mp3_loop(self):
        tr, audio, _call = self._loop_with_mp3()
        self.assertTrue(tr.mp3_loop_active)
        tr.detach_mp3()
        self.assertFalse(tr.mp3_loop_active)
        self.assertIsNone(audio.mp3_state)


class PitchI18nAndWidgetTests(unittest.TestCase):
    PITCH_KEYS = (
        "pitch_label",
        "pitch_reset_btn",
        "pitch_suffix",
        "pitch_tooltip",
        "pitch_status",
    )

    def _app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        return QApplication.instance() or QApplication([])

    def test_i18n_pitch_keys_ru_en(self):
        from ui.i18n import STRINGS

        for lang in ("ru", "en"):
            for key in self.PITCH_KEYS:
                value = STRINGS.get(lang, {}).get(key, "")
                self.assertTrue(value, "нет ключа {0} в {1}".format(key, lang))
                self.assertNotEqual(value, key)
        self.assertNotEqual(STRINGS["ru"]["pitch_label"], STRINGS["en"]["pitch_label"])

    def test_pitch_widget_no_raw_keys(self):
        self._app()
        from ui.widgets.pitch_control_widget import PitchControlWidget

        w = PitchControlWidget()
        self.assertEqual(w.pitch(), 0)
        self.assertEqual(w.spin.minimum(), -6)
        self.assertEqual(w.spin.maximum(), 6)
        self.assertNotEqual(w.lbl_title.text(), "pitch_label")
        self.assertIn("Строй", w.lbl_title.text())
        self.assertNotIn("pitch_", w.spin.suffix())
        w.set_language("en")
        self.assertIn("Transpose", w.lbl_title.text())
        self.assertNotIn("pitch_", w.spin.suffix())
        self.assertNotIn("pitch_", w.btn_reset.toolTip())
        w.deleteLater()

    def test_pitch_widget_signals_and_reset(self):
        self._app()
        from ui.widgets.pitch_control_widget import PitchControlWidget

        w = PitchControlWidget()
        seen = []
        w.pitch_changed.connect(seen.append)
        w.set_pitch(4)
        self.assertEqual(w.pitch(), 4)
        self.assertEqual(seen, [], "set_pitch не эмитит сигнал")
        w.spin.setValue(-2)
        self.assertEqual(seen, [-2])
        w.set_pitch(3)
        w.btn_reset.click()
        self.assertEqual(w.pitch(), 0)
        self.assertEqual(seen[-1], 0)
        w.set_pitch(12)
        self.assertEqual(w.pitch(), 6, "clamp -6..+6 в спинбоксе")
        w.deleteLater()

    def test_mixer_has_pitch_panel(self):
        self._app()
        from ui.widgets.mixer_widget import MixerWidget

        m = MixerWidget()
        self.assertTrue(hasattr(m, "pitch_panel"))
        self.assertEqual(m.pitch_panel.pitch(), 0)
        m.set_tracks([])
        self.assertGreaterEqual(
            m._layout.indexOf(m._pitch_card), 0, "карточка строя не пересоздаётся"
        )
        m.deleteLater()


if __name__ == "__main__":
    unittest.main()
