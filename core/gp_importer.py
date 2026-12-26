from __future__ import annotations

import os
import re
import zipfile
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from core.models import Beat, Measure, Note, SectionMark, Song, Technique, Track

PPQ = 960
STANDARD_TUNING = [64, 59, 55, 50, 45, 40]


@dataclass(slots=True)
class RawNote:
    string: int
    fret: int
    velocity: int = 100
    technique: Technique = Technique.NONE
    bend_semitones: float = 0.0
    is_tied: bool = False


@dataclass(slots=True)
class RawBeat:
    offset_ticks: int
    duration_ticks: int
    notes: list[RawNote] = field(default_factory=list)
    is_rest: bool = False


@dataclass(slots=True)
class RawMeasureHeader:
    index: int
    time_sig: tuple[int, int] = (4, 4)
    tempo_bpm: float | None = None
    is_repeat_open: bool = False
    repeat_close: int = 0
    repeat_alternative: int = 0
    section_title: str = ""    # B5.3: название секции (Intro / Verse / Chorus …)
    section_letter: str = ""   # B5.3: буква секции A/B/C (Guitar Pro 7+)


@dataclass(slots=True)
class RawTrack:
    index: int
    name: str
    instrument_role: str
    program: int
    channel_hint: int
    is_percussion: bool = False
    tuning: list[int] = field(default_factory=lambda: list(STANDARD_TUNING))
    capo: int = 0
    measures_beats: list[list[RawBeat]] = field(default_factory=list)


@dataclass(slots=True)
class RawScore:
    title: str = ""
    artist: str = ""
    initial_tempo: float = 120.0
    headers: list[RawMeasureHeader] = field(default_factory=list)
    tracks: list[RawTrack] = field(default_factory=list)


def expand_measure_indices(headers: list[RawMeasureHeader]) -> list[int]:
    total = len(headers)
    if total == 0:
        return []

    order: list[int] = []
    idx = 0
    repeat_start = 0
    pass_num = 1
    repeats_left: dict[int, int] = {}
    safety = 0
    max_steps = total * 16

    while idx < total and safety < max_steps:
        safety += 1
        hdr = headers[idx]

        if hdr.is_repeat_open:
            if repeat_start != idx:
                repeat_start = idx
                pass_num = 1

        if hdr.repeat_alternative > 0:
            pass_bit = 1 << (pass_num - 1)
            if (hdr.repeat_alternative & pass_bit) == 0:
                idx += 1
                continue

        order.append(idx)

        if hdr.repeat_close > 0:
            if idx not in repeats_left:
                repeats_left[idx] = (hdr.repeat_close - 1) if hdr.repeat_close >= 2 else 1

            if repeats_left[idx] > 0:
                repeats_left[idx] -= 1
                pass_num += 1
                idx = repeat_start
                continue
            else:
                del repeats_left[idx]
                pass_num = 1

        idx += 1

    return order


def _ticks_to_samples_accum(
    ticks: int,
    tempo_bpm: float,
    sample_rate: int,
    remainder_acc: float,
) -> tuple[int, float]:
    safe_bpm = max(20.0, min(400.0, float(tempo_bpm)))
    exact = (float(ticks) / float(PPQ)) * (60.0 / safe_bpm) * float(sample_rate) + remainder_acc
    whole = int(round(exact))
    new_remainder = exact - float(whole)
    return whole, new_remainder


def build_song(raw: RawScore, sample_rate: int) -> Song:
    sr = int(sample_rate)
    expanded_indices = expand_measure_indices(raw.headers)

    measure_timeline: list[tuple[int, RawMeasureHeader, int, int, float]] = []
    cur_sample = 0
    rem_acc = 0.0
    active_tempo = float(raw.initial_tempo or 120.0)

    for raw_m_idx in expanded_indices:
        hdr = raw.headers[raw_m_idx]
        if hdr.tempo_bpm is not None and hdr.tempo_bpm > 0:
            active_tempo = float(hdr.tempo_bpm)

        num, den = hdr.time_sig
        measure_ticks = int(round(PPQ * 4.0 * (float(num) / float(max(1, den)))))
        dur_samples, rem_acc = _ticks_to_samples_accum(measure_ticks, active_tempo, sr, rem_acc)

        measure_timeline.append((raw_m_idx, hdr, cur_sample, dur_samples, active_tempo))
        cur_sample += dur_samples

    # B5.3: закладки секций — по одной на каждый раскрытый такт с маркером
    # (при развороте реприз маркер повторяется на каждом круге — так и нужно для навигации)
    sections: list[SectionMark] = []
    for exp_idx, (raw_m_idx, hdr, m_start, _m_dur, _m_tempo) in enumerate(measure_timeline):
        if hdr.section_title:
            sections.append(
                SectionMark(
                    measure_index=exp_idx,
                    title=hdr.section_title,
                    letter=hdr.section_letter,
                    start_sample=m_start,
                )
            )

    out_tracks: list[Track] = []
    for r_tr in raw.tracks:
        out_measures: list[Measure] = []
        is_drum_tr = (r_tr.instrument_role == "drums" or r_tr.is_percussion)
        last_active_notes: dict = {}

        for exp_idx, (raw_m_idx, hdr, m_start, m_dur, m_tempo) in enumerate(measure_timeline):
            raw_beats = r_tr.measures_beats[raw_m_idx] if raw_m_idx < len(r_tr.measures_beats) else []
            out_beats: list[Beat] = []

            beat_cur_sample = m_start
            beat_rem_acc = 0.0

            for rb in raw_beats:
                b_dur_samples, beat_rem_acc = _ticks_to_samples_accum(
                    rb.duration_ticks, m_tempo, sr, beat_rem_acc
                )
                if beat_cur_sample + b_dur_samples > m_start + m_dur:
                    b_dur_samples = max(0, (m_start + m_dur) - beat_cur_sample)

                out_notes: list[Note] = []
                for rn in rb.notes:
                    tie_key = (rn.string, rn.fret) if is_drum_tr else rn.string
                    if rn.is_tied and tie_key in last_active_notes:
                        prev_note = last_active_notes[tie_key]
                        prev_note.duration_sample += b_dur_samples
                        if rn.bend_semitones > prev_note.bend_semitones:
                            prev_note.bend_semitones = rn.bend_semitones
                        continue

                    note_obj = Note(
                        string=rn.string,
                        fret=rn.fret,
                        start_sample=beat_cur_sample,
                        duration_sample=max(1, b_dur_samples),
                        velocity=rn.velocity,
                        technique=rn.technique,
                        bend_semitones=rn.bend_semitones,
                    )
                    out_notes.append(note_obj)
                    last_active_notes[tie_key] = note_obj

                active_keys_now = {
                    ((rn.string, rn.fret) if is_drum_tr else rn.string)
                    for rn in rb.notes
                }
                for st_key in list(last_active_notes.keys()):
                    if st_key not in active_keys_now:
                        del last_active_notes[st_key]

                out_beats.append(
                    Beat(
                        start_sample=beat_cur_sample,
                        duration_sample=b_dur_samples,
                        notes=out_notes,
                        is_rest=rb.is_rest or (len(out_notes) == 0 and len(rb.notes) == 0),
                    )
                )
                beat_cur_sample += b_dur_samples

            out_measures.append(
                Measure(
                    index=exp_idx,
                    time_sig=hdr.time_sig,
                    start_sample=m_start,
                    duration_sample=m_dur,
                    tempo_bpm=m_tempo,
                    repeat_count=max(1, hdr.repeat_close) if hdr.repeat_close > 0 else 1,
                    volt=hdr.repeat_alternative if hdr.repeat_alternative > 0 else None,
                    beats=out_beats,
                )
            )

        out_tracks.append(
            Track(
                index=r_tr.index,
                name=r_tr.name,
                instrument_role=r_tr.instrument_role,
                program=r_tr.program,
                channel_hint=r_tr.channel_hint,
                measures=out_measures,
                tuning=tuple(int(v) for v in (r_tr.tuning or ())),
                capo=max(0, int(getattr(r_tr, "capo", 0) or 0)),
            )
        )

    return Song(
        title=raw.title,
        artist=raw.artist,
        sample_rate=sr,
        tracks=out_tracks,
        is_expanded=True,
        sections=sections,
    )


_GP_DURATION_TICKS = {
    1: PPQ * 4,
    2: PPQ * 2,
    4: PPQ,
    8: PPQ // 2,
    16: PPQ // 4,
    32: PPQ // 8,
    64: PPQ // 16,
}


def _fix_cp1251(text: str | None) -> str:
    if not text:
        return ""
    try:
        return text.encode("latin1").decode("cp1251")
    except Exception:
        return text


def _legacy_marker_title(marker) -> str:
    """B5.3: название секции из MeasureHeader.marker (gp3/gp4/gp5/.gtp)."""
    if marker is None:
        return ""
    raw = getattr(marker, "title", "") or ""
    return _fix_cp1251(str(raw)).strip()


def _gpif_section_marker(master_bar_el) -> tuple[str, str]:
    """B5.3: (letter, title) из <MasterBar><Section><Letter/><Text/>… (GP7/GP8 GPIF)."""
    if master_bar_el is None:
        return "", ""
    sec_el = None
    for child in list(master_bar_el):
        tag = child.tag if isinstance(child.tag, str) else ""
        if tag.rsplit("}", 1)[-1] == "Section":
            sec_el = child
            break
    if sec_el is None:
        return "", ""

    def _child_text(name: str) -> str:
        for child in list(sec_el):
            tag = child.tag if isinstance(child.tag, str) else ""
            if tag.rsplit("}", 1)[-1] == name:
                return (child.text or "").strip()
        return ""

    return _child_text("Letter"), _child_text("Text")


def _gp_beat_ticks(beat) -> int:
    dur_obj = getattr(beat, "duration", None)
    val = int(getattr(dur_obj, "value", 4) or 4)
    ticks = _GP_DURATION_TICKS.get(val, PPQ)

    if getattr(dur_obj, "isDotted", False):
        ticks = (ticks * 3) // 2
    if getattr(dur_obj, "isDoubleDotted", False):
        ticks = (ticks * 7) // 4

    tup = getattr(dur_obj, "tuplet", None)
    if tup is not None:
        enters = int(getattr(tup, "enters", 1) or 1)
        times = int(getattr(tup, "times", 1) or 1)
        if enters > 0 and times > 0 and enters != times:
            ticks = max(1, round((ticks * times) / enters))

    return max(1, int(ticks))


def _gp_extract_note_effects(note) -> tuple[Technique, float, bool]:
    note_type = getattr(getattr(note, "type", None), "name", "")
    is_tied = note_type == "tie"
    if note_type == "dead":
        return Technique.DEAD_NOTE, 0.0, is_tied

    eff = getattr(note, "effect", None)
    if eff is None:
        return Technique.NONE, 0.0, is_tied

    bend = getattr(eff, "bend", None)
    if bend is not None:
        raw_val = int(getattr(bend, "value", 100) or 100)
        semis = round((raw_val / 50.0) * 2.0) / 2.0
        return Technique.BEND, max(0.25, min(4.0, float(semis))), is_tied

    if getattr(eff, "slides", None):
        return Technique.SLIDE, 0.0, is_tied
    if getattr(eff, "hammer", False):
        return Technique.HAMMER_ON, 0.0, is_tied
    if getattr(eff, "vibrato", False):
        return Technique.VIBRATO, 0.0, is_tied
    if getattr(eff, "palmMute", False):
        return Technique.PALM_MUTE, 0.0, is_tied
    if getattr(eff, "ghostNote", False):
        return Technique.DEAD_NOTE, 0.0, is_tied
    if getattr(eff, "letRing", False):
        return Technique.LET_RING, 0.0, is_tied

    return Technique.NONE, 0.0, is_tied


def _detect_instrument_role(name: str, is_perc: bool, num_strings: int, gm_prog: int) -> str:
    if is_perc:
        return "drums"
    low = name.lower()
    if num_strings in (4, 5) or (32 <= gm_prog <= 39) or "bass" in low or "бас" in low:
        return "bass"
    if (0 <= gm_prog <= 23) or (40 <= gm_prog <= 111) or any(
        w in low for w in ("piano", "key", "synth", "vocal", "voice", "клав", "вокал", "синт")
    ):
        return "keys"
    if any(w in low for w in ("solo", "lead", "соло", "лид")):
        return "lead_guitar"
    if any(w in low for w in ("acoustic", "nylon", "акуст")):
        return "acoustic_guitar"
    return "rhythm_guitar"


_DRUM_ELEMENT_FALLBACK = {
    0: 36,
    1: 38,
    2: 42,
    3: 46,
    4: 48,
    5: 45,
    6: 43,
    7: 49,
    8: 51,
}


def _drum_midi_from_element(element: int, variation: int = 0) -> int:
    e = int(element)
    v = int(variation)
    if e == 2 and v == 1:
        return 46
    if e == 2 and v == 0:
        return 42
    return _DRUM_ELEMENT_FALLBACK.get(e, 36)


def _drum_lane_from_midi(midi: int) -> int:
    m = int(midi)
    if m in (35, 36):
        return 1
    if m in (38, 40):
        return 2
    if m in (42, 44):
        return 3
    if m in (46, 49, 51, 52, 53, 55, 57, 59):
        return 4
    if m in (45, 47, 48, 50):
        return 5
    if m in (41, 43):
        return 6
    return 1


def _detect_legacy_drums(track, ch_num: int) -> bool:
    if bool(getattr(track, "isPercussionTrack", False)):
        return True
    if int(ch_num) == 9:
        return True
    name = (_fix_cp1251(getattr(track, "name", "")) or "").lower()
    return any(k in name for k in ("drum", "perc", "удар", "бараб"))


def _parse_gp345_to_raw(path: str) -> RawScore:
    import guitarpro

    gp_song = guitarpro.parse(path)
    title = _fix_cp1251(getattr(gp_song, "title", "")) or os.path.splitext(os.path.basename(path))[0]
    artist = _fix_cp1251(getattr(gp_song, "artist", ""))
    initial_tempo = float(getattr(gp_song, "tempo", 120) or 120.0)

    gp_headers = getattr(gp_song, "measureHeaders", []) or []
    raw_headers: list[RawMeasureHeader] = []
    for idx, h in enumerate(gp_headers):
        ts = getattr(h, "timeSignature", None)
        num = int(getattr(ts, "numerator", 4) or 4) if ts else 4
        den = int(getattr(getattr(ts, "denominator", None), "value", 4) or 4) if ts else 4

        raw_headers.append(
            RawMeasureHeader(
                index=idx,
                time_sig=(num, den),
                tempo_bpm=None,
                is_repeat_open=bool(getattr(h, "isRepeatOpen", False)),
                repeat_close=int(getattr(h, "repeatClose", 0) or 0),
                repeat_alternative=int(getattr(h, "repeatAlternative", 0) or 0),
                section_title=_legacy_marker_title(getattr(h, "marker", None)),
            )
        )

    raw_tracks: list[RawTrack] = []
    for t_idx, tr in enumerate(getattr(gp_song, "tracks", []) or []):
        t_name = _fix_cp1251(getattr(tr, "name", "")) or f"Track {t_idx + 1}"
        ch_obj = getattr(tr, "channel", None)
        ch_num = int(getattr(ch_obj, "channel", t_idx) or t_idx)
        gm_prog = int(getattr(ch_obj, "instrument", 25) or 25)

        is_perc = _detect_legacy_drums(tr, ch_num)
        strings = getattr(tr, "strings", []) or []
        tuning = [int(getattr(s, "value", 40) or 40) for s in strings] or list(STANDARD_TUNING)
        # C3.2: legacy-каподастр из track.offset (.gp3/.gp4/.gp5/.gtp); у ударных не применяется
        capo = max(0, int(getattr(tr, "offset", 0) or 0))
        role = _detect_instrument_role(t_name, is_perc, len(strings), gm_prog)
        is_perc = (role == "drums") or is_perc
        if is_perc:
            capo = 0

        if is_perc:
            prog = 0
        elif role == "bass":
            prog = 33
        elif role == "keys":
            prog = 0
        elif role == "lead_guitar":
            prog = 29
        else:
            prog = gm_prog if gm_prog > 0 else 25

        measures_beats: list[list[RawBeat]] = []
        gp_measures = getattr(tr, "measures", []) or []

        for m_idx, m in enumerate(gp_measures):
            voices = getattr(m, "voices", []) or []

            for v in voices:
                for b in getattr(v, "beats", []) or []:
                    eff_b = getattr(b, "effect", None)
                    mix = getattr(eff_b, "mixTableChange", None) if eff_b else None
                    tempo_chg = getattr(mix, "tempo", None) if mix else None
                    if tempo_chg is not None and m_idx < len(raw_headers):
                        new_bpm = float(getattr(tempo_chg, "value", 0) or 0)
                        if new_bpm > 0:
                            raw_headers[m_idx].tempo_bpm = new_bpm

            def _parse_legacy_voice(voice) -> list[RawBeat]:
                beats_list: list[RawBeat] = []
                offset_ticks = 0
                for b in getattr(voice, "beats", []) or []:
                    dur_ticks = _gp_beat_ticks(b)
                    b_status = getattr(getattr(b, "status", None), "name", "")
                    is_rest = b_status == "rest"

                    raw_notes: list[RawNote] = []
                    if not is_rest:
                        for n in getattr(b, "notes", []) or []:
                            st_raw = int(getattr(n, "string", 1) or 1)
                            fr_raw = int(getattr(n, "value", 0) or 0)
                            vel = int(getattr(n, "velocity", 95) or 95)
                            tech, bend_semi, is_tied = _gp_extract_note_effects(n)

                            if is_perc:
                                if 27 <= fr_raw <= 87:
                                    midi = fr_raw
                                else:
                                    lane_idx = max(0, min(5, st_raw - 1))
                                    midi = _drum_midi_from_element(lane_idx, 0)
                                st_i = _drum_lane_from_midi(midi)
                                fr_i = midi
                            else:
                                st_i = st_raw
                                fr_i = fr_raw
                                if not (1 <= st_i <= 7) or not (0 <= fr_i <= 30):
                                    continue

                            raw_notes.append(
                                RawNote(
                                    string=st_i,
                                    fret=fr_i,
                                    velocity=max(1, min(127, vel)),
                                    technique=tech,
                                    bend_semitones=bend_semi,
                                    is_tied=is_tied,
                                )
                            )

                    beats_list.append(
                        RawBeat(
                            offset_ticks=offset_ticks,
                            duration_ticks=dur_ticks,
                            notes=raw_notes,
                            is_rest=is_rest or (len(raw_notes) == 0),
                        )
                    )
                    offset_ticks += dur_ticks
                return beats_list

            voice_beats_list = [_parse_legacy_voice(v) for v in voices]
            if is_perc and len(voice_beats_list) > 1:
                beats_list = _merge_voice_beats(voice_beats_list)
            elif voice_beats_list:
                beats_list = voice_beats_list[0]
            else:
                beats_list = []

            measures_beats.append(beats_list)

        raw_tracks.append(
            RawTrack(
                index=t_idx,
                name=t_name,
                instrument_role=role,
                program=prog,
                channel_hint=9 if is_perc else (t_idx if t_idx < 9 else t_idx + 1),
                is_percussion=is_perc,
                tuning=tuning,
                capo=capo,
                measures_beats=measures_beats,
            )
        )

    return RawScore(
        title=title,
        artist=artist,
        initial_tempo=initial_tempo,
        headers=raw_headers,
        tracks=raw_tracks,
    )


def _merge_voice_beats(voice_beats_list: list[list[RawBeat]]) -> list[RawBeat]:
    if not voice_beats_list:
        return []
    boundaries = {0}
    for vb in voice_beats_list:
        for rb in vb:
            boundaries.add(rb.offset_ticks)
            boundaries.add(rb.offset_ticks + rb.duration_ticks)
    bnds = sorted(boundaries)
    merged: list[RawBeat] = []
    for i in range(len(bnds) - 1):
        t0, t1 = bnds[i], bnds[i + 1]
        if t1 <= t0:
            continue
        notes_here: list[RawNote] = []
        for vb in voice_beats_list:
            for rb in vb:
                if rb.offset_ticks == t0:
                    notes_here.extend(rb.notes)
        merged.append(
            RawBeat(
                offset_ticks=t0,
                duration_ticks=t1 - t0,
                notes=notes_here,
                is_rest=(len(notes_here) == 0),
            )
        )
    return merged


_XML_NOTE_VALUE_TICKS = {
    "Whole": PPQ * 4,
    "Half": PPQ * 2,
    "Quarter": PPQ,
    "Eighth": PPQ // 2,
    "Sixteenth": PPQ // 4,
    "ThirtySecond": PPQ // 8,
    "SixtyFourth": PPQ // 16,
}


def _strip_ns(text: str) -> str:
    return re.sub(r'xmlns(:\w+)?="[^"]*"', "", text)


def _xml_kids(el, name: str):
    if el is None:
        return []
    low = name.lower()
    return [c for c in el if isinstance(c.tag, str) and c.tag.lower() == low]


def _xml_first(el, name: str):
    k = _xml_kids(el, name)
    return k[0] if k else None


def _xml_by_id(el, name: str) -> dict[int, ET.Element]:
    out: dict[int, ET.Element] = {}
    kids = _xml_kids(el, name)
    for idx, c in enumerate(kids):
        key = None
        for attr in ("id", "ref"):
            v = c.get(attr)
            if v is not None:
                try:
                    key = int(v)
                    break
                except ValueError:
                    pass
        if key is None:
            key = idx
        out[key] = c
    return out


def _xml_ids_from(container, name: str) -> list[int]:
    out: list[int] = []
    if container is None:
        return out
    for e in _xml_kids(container, name):
        txt = (e.text or "").strip()
        if txt:
            ok = False
            for tok in txt.split():
                try:
                    out.append(int(tok))
                    ok = True
                except ValueError:
                    pass
            if ok:
                continue
        for attr in ("id", "ref"):
            aid = e.get(attr)
            if aid:
                try:
                    out.append(int(aid))
                    break
                except ValueError:
                    pass
    if not out:
        for tok in (container.text or "").split():
            try:
                out.append(int(tok))
            except ValueError:
                pass
    return out


def _xml_rhythm_ticks(rhythm: ET.Element | None) -> int:
    if rhythm is None:
        return PPQ
    val_el = _xml_first(rhythm, "NoteValue")
    ticks = _XML_NOTE_VALUE_TICKS.get((val_el.text or "").strip(), PPQ) if val_el is not None else PPQ

    dots = _xml_first(rhythm, "AugmentationDot")
    if dots is not None:
        try:
            cnt = int(dots.get("count") or 1)
        except ValueError:
            cnt = 1
        if cnt == 1:
            ticks = (ticks * 3) // 2
        elif cnt >= 2:
            ticks = (ticks * 7) // 4

    tup = _xml_first(rhythm, "PrimaryTuplet")
    if tup is not None:
        try:
            num = int(tup.get("num") or 1)
            den = int(tup.get("den") or 1)
            if num > 0 and den > 0 and num != den:
                ticks = max(1, round((ticks * den) / num))
        except ValueError:
            pass

    return max(1, int(ticks))


def _xml_prop_val(props: ET.Element | None, name: str) -> str | None:
    if props is None:
        return None
    target = name.lower()
    for p in _xml_kids(props, "Property"):
        key = ((p.get("type") or "") + (p.get("name") or "")).lower()
        if key != target:
            continue
        for tag in ("Value", "Int", "Float", "Fret", "String", "Bitset", "Number", "Bool"):
            el = _xml_first(p, tag)
            if el is not None and (el.text or "").strip():
                return el.text.strip()
        for sub in p.iter():
            if sub is not p and (sub.text or "").strip():
                return sub.text.strip()
    return None


def _xml_note_val(note_el: ET.Element, props: ET.Element | None, *names: str) -> str | None:
    for name in names:
        v = _xml_prop_val(props, name)
        if v is not None:
            return v
        direct = _xml_first(note_el, name)
        if direct is not None:
            if (direct.text or "").strip():
                return direct.text.strip()
            for tag in ("Number", "Int", "Value", "Float", "Fret", "String"):
                sub = _xml_first(direct, tag)
                if sub is not None and (sub.text or "").strip():
                    return sub.text.strip()
    return None


def _parse_percussion_map(root: ET.Element, track_el: ET.Element | None = None) -> tuple[dict[int, int], dict[tuple[int, int], int], dict[int, int]]:
    by_id: dict[int, int] = {}
    by_elem_var: dict[tuple[int, int], int] = {}
    by_elem: dict[int, int] = {}

    sources = [root]
    if track_el is not None:
        sources.append(track_el)

    seen_ids: set[int] = set()
    for src in sources:
        for el in src.iter():
            if not isinstance(el.tag, str):
                continue
            tag_low = el.tag.lower()
            if tag_low not in ("articulation", "drum", "percussionnote"):
                continue

            aid = el.get("id")
            aid_int = None
            if aid is not None:
                try:
                    aid_int = int(aid)
                except ValueError:
                    pass
            if aid_int is not None and aid_int in seen_ids and src is root:
                # track-specific might override? keep first root, allow track override if different
                pass
            if aid_int is not None:
                seen_ids.add(aid_int)

            midi: int | None = None
            for tag in ("Midi", "OutputMidi", "MidiNote", "Note", "Sound"):
                sub = _xml_first(el, tag)
                if sub is not None and (sub.text or "").strip():
                    try:
                        val = int(float(sub.text.strip()))
                        if 0 <= val <= 127:
                            midi = val
                            break
                    except ValueError:
                        pass

            if midi is None:
                props = _xml_first(el, "Properties")
                ms = _xml_prop_val(props, "Midi") or _xml_prop_val(props, "OutputMidi") or _xml_prop_val(props, "MidiNote")
                if ms:
                    try:
                        midi = int(float(ms))
                    except ValueError:
                        pass

            elem: int | None = None
            var: int | None = None
            for tag, is_elem in (("Element", True), ("Variation", False)):
                sub = _xml_first(el, tag)
                if sub is not None and (sub.text or "").strip():
                    try:
                        val = int(sub.text.strip())
                        if is_elem:
                            elem = val
                        else:
                            var = val
                    except ValueError:
                        pass
            if elem is None or var is None:
                props = _xml_first(el, "Properties")
                es = _xml_prop_val(props, "Element")
                vs = _xml_prop_val(props, "Variation")
                if es and elem is None:
                    try:
                        elem = int(es)
                    except ValueError:
                        pass
                if vs and var is None:
                    try:
                        var = int(vs)
                    except ValueError:
                        pass

            name_el = _xml_first(el, "Name")
            name = (name_el.text or "").strip().lower() if name_el is not None else ""
            if midi is None and name:
                if "kick" in name or "bass drum" in name:
                    midi = 36
                elif "snare" in name:
                    midi = 38
                elif "hi-hat" in name or "hihat" in name or "hh" in name:
                    midi = 46 if "open" in name else 42
                elif "crash" in name:
                    midi = 49
                elif "ride" in name:
                    midi = 51
                elif "tom" in name:
                    midi = 48 if "high" in name else (45 if "mid" in name else 43)

            if midi is not None:
                midi = max(27, min(87, int(midi)))
                if aid_int is not None and src is track_el:
                    by_id[aid_int] = midi
                elif aid_int is not None and aid_int not in by_id:
                    by_id[aid_int] = midi
                if elem is not None and var is not None:
                    if src is track_el or (elem, var) not in by_elem_var:
                        by_elem_var[(elem, var)] = midi
                if elem is not None:
                    if src is track_el or elem not in by_elem:
                        by_elem[elem] = midi
    return by_id, by_elem_var, by_elem


def _find_xml_section(root: ET.Element, name: str) -> ET.Element | None:
    low = name.lower()
    for parent in (root, _xml_first(root, "Score")):
        if parent is None:
            continue
        for child in parent:
            if isinstance(child.tag, str) and child.tag.lower() == low:
                return child
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.lower() == low:
            return el
    return None


def _gpif_track_tuning(tr_el: ET.Element | None) -> list[int]:
    """GPIF: строй трека из <Property name="Tuning"><Pitches>40 45 50 55 59 64</Pitches>.

    В XML струны перечислены от НИЖНЕЙ к ВЕРХНЕЙ (индекс 0 = самая низкая).
    У GP6 свойство лежит в <Track><Properties>, у GP7 — в <Track><Staves><Staff><Properties>.

    Возвращает список в формате GPS: индекс 0 = 1-я (самая высокая) струна.
    Пустой список — если строя нет или он нулевой (ударные).
    """
    if tr_el is None:
        return []
    pitches: list[int] = []
    for el in tr_el.iter():
        if not isinstance(el.tag, str) or el.tag.lower() != "property":
            continue
        if (el.get("name") or "").strip().lower() != "tuning":
            continue
        p_el = _xml_first(el, "Pitches")
        if p_el is None or not (p_el.text or "").strip():
            continue
        vals: list[int] = []
        for tok in p_el.text.split():
            try:
                vals.append(int(float(tok)))
            except ValueError:
                pass
        if vals:
            pitches = vals
            break
    if len(pitches) < 4 or all(v <= 0 for v in pitches):
        return []
    return list(reversed(pitches))


def _gpif_track_capo(tr_el: ET.Element | None) -> int:
    """C3.2: GPIF-каподастр трека из <CapoFret> (GP6/GP7) или <Property name="CapoFret">.

    Возвращает неотрицательное целое; 0 — каподастра нет.
    """
    if tr_el is None:
        return 0
    val = 0
    for el in tr_el.iter():
        if not isinstance(el.tag, str):
            continue
        tag_l = el.tag.lower()
        if tag_l == "capofret":
            try:
                val = int(float((el.text or "0").strip().split()[0]))
            except (ValueError, IndexError):
                val = 0
            break
        if tag_l == "property" and (el.get("name") or "").strip().lower() in ("capofret", "capo"):
            txt = (el.text or "").strip()
            if not txt:
                child = next(iter(el), None)
                txt = (child.text or "").strip() if child is not None else ""
            try:
                val = int(float(txt.split()[0])) if txt else 0
            except (ValueError, IndexError):
                val = 0
            break
    return max(0, val)


def _parse_gpx_gp_to_raw(path: str) -> RawScore:
    data_bytes: bytes | None = None
    xml_name = ""

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            candidates = [
                n for n in names
                if n.lower().endswith(("score.gpif", "score.gpx", ".gpif"))
            ]
            if not candidates:
                candidates = [n for n in names if n.lower().endswith(".xml")]
            if not candidates:
                raise ValueError(f"В архиве {os.path.basename(path)} не найден score.gpif / score.gpx")
            candidates.sort(key=lambda n: (0 if "score.gpif" in n.lower() else (1 if "score.gpx" in n.lower() else 2)))
            xml_name = candidates[0]
            data_bytes = zf.read(xml_name)
    else:
        with open(path, "rb") as f:
            data_bytes = f.read()

    if data_bytes.startswith(b"BCFZ"):
        bcfs = _decompress_bcfz(data_bytes)
        data_bytes = _extract_gpif_from_bcfs(bcfs)
    elif data_bytes.startswith(b"BCFS"):
        data_bytes = _extract_gpif_from_bcfs(data_bytes)

    raw_text = data_bytes.decode("utf-8-sig", "ignore")
    # Иногда перед XML есть мусор/заголовок — обрезаем до первого тега/декларации
    for marker in ("<?xml", "<GPIF", "<GuitarPro", "<Score", "<score"):
        idx = raw_text.find(marker)
        if idx > 0:
            raw_text = raw_text[idx:]
            break
    raw_text = _strip_ns(raw_text)
    root = ET.fromstring(raw_text)

    score_el = _xml_first(root, "Score") or root
    master_track = _xml_first(root, "MasterTrack") or _xml_first(score_el, "MasterTrack")

    title = os.path.splitext(os.path.basename(path))[0]
    artist = ""
    meta = _xml_first(score_el, "MetaData") or _xml_first(root, "MetaData")
    if meta is not None:
        t_el = _xml_first(meta, "Title")
        a_el = _xml_first(meta, "Artist")
        if t_el is not None and (t_el.text or "").strip():
            title = t_el.text.strip()
        if a_el is not None and (a_el.text or "").strip():
            artist = a_el.text.strip()

    bars_map = _xml_by_id(_find_xml_section(root, "Bars"), "Bar")
    voices_map = _xml_by_id(_find_xml_section(root, "Voices"), "Voice")
    beats_map = _xml_by_id(_find_xml_section(root, "Beats"), "Beat")
    notes_map = _xml_by_id(_find_xml_section(root, "Notes"), "Note")
    rhythms_map = _xml_by_id(_find_xml_section(root, "Rhythms"), "Rhythm")

    tracks_section = _find_xml_section(root, "Tracks")
    raw_tracks_xml = _xml_kids(tracks_section, "Track")
    track_by_id: dict[int, ET.Element] = {}
    for idx, tr in enumerate(raw_tracks_xml):
        tid = tr.get("id")
        key = idx
        if tid is not None:
            try:
                key = int(tid)
            except ValueError:
                key = idx
        track_by_id[key] = tr

    tracks_xml: list[ET.Element] = []
    master_tracks_el = _xml_first(master_track, "Tracks") if master_track is not None else None
    if master_tracks_el is not None:
        for tid in _xml_ids_from(master_tracks_el, "Track"):
            tr = track_by_id.get(tid)
            if tr is not None and tr not in tracks_xml:
                tracks_xml.append(tr)
    for tr in raw_tracks_xml:
        if tr not in tracks_xml:
            tracks_xml.append(tr)

    master_bars_section = _find_xml_section(root, "MasterBars")
    master_bars = _xml_kids(master_bars_section, "MasterBar")

    tempo_by_bar: dict[int, float] = {}

    def _extract_float(el: ET.Element | None) -> float | None:
        if el is None:
            return None
        txt = (el.text or "").strip()
        if txt:
            try:
                return float(txt.split()[0])
            except ValueError:
                pass
        for tag in ("Number", "Value", "Float"):
            sub = _xml_first(el, tag)
            if sub is not None and (sub.text or "").strip():
                try:
                    return float(sub.text.strip().split()[0])
                except ValueError:
                    pass
        return None

    if master_track is not None:
        autos = _xml_first(master_track, "Automations")
        for a in _xml_kids(autos, "Automation"):
            type_el = _xml_first(a, "Type")
            a_type = (type_el.text or a.get("name") or "").strip().lower()
            if a_type == "tempo":
                bar_el = _xml_first(a, "Bar")
                val_el = _xml_first(a, "Value")
                if bar_el is not None and val_el is not None:
                    try:
                        b_idx = int((bar_el.text or "0").strip().split()[0])
                    except ValueError:
                        b_idx = 0
                    bpm_val = _extract_float(val_el)
                    if bpm_val and bpm_val > 0:
                        tempo_by_bar[b_idx] = bpm_val

    initial_tempo = 120.0
    score_tempo = _xml_first(score_el, "Tempo")
    if score_tempo is not None:
        tv = _extract_float(score_tempo)
        if tv and tv > 0:
            initial_tempo = tv
    if 0 in tempo_by_bar:
        initial_tempo = tempo_by_bar[0]

    raw_headers: list[RawMeasureHeader] = []
    for m_idx, mb in enumerate(master_bars):
        num, den = 4, 4
        time_el = _xml_first(mb, "Time")
        if time_el is not None:
            txt = (time_el.text or "").strip()
            if "/" in txt:
                parts = txt.split("/")
                try:
                    num, den = int(parts[0]), int(parts[1])
                except ValueError:
                    num, den = 4, 4
            else:
                tn = time_el.get("num") or time_el.get("numerator")
                td = time_el.get("den") or time_el.get("denominator")
                if tn and td:
                    try:
                        num, den = int(tn), int(td)
                    except ValueError:
                        pass

        bar_tempo = tempo_by_bar.get(m_idx)
        mb_tempo_el = _xml_first(mb, "Tempo")
        if bar_tempo is None and mb_tempo_el is not None:
            tv = _extract_float(mb_tempo_el)
            if tv and tv > 0:
                bar_tempo = tv
                if m_idx == 0:
                    initial_tempo = tv

        rep_open = False
        rep_close = 0
        rep_alt = 0
        rep_el = _xml_first(mb, "Repeat")
        if rep_el is not None:
            rep_open = (rep_el.get("start") or "").lower() == "true"
            if (rep_el.get("end") or "").lower() == "true":
                try:
                    rep_close = max(2, int(rep_el.get("count") or 2))
                except ValueError:
                    rep_close = 2

        alt_el = _xml_first(mb, "AlternateEndings")
        if alt_el is not None and (alt_el.text or "").strip():
            for tok in alt_el.text.split():
                try:
                    v_num = int(tok)
                    if 1 <= v_num <= 16:
                        rep_alt |= 1 << (v_num - 1)
                except ValueError:
                    pass

        sec_letter, sec_title = _gpif_section_marker(mb)

        raw_headers.append(
            RawMeasureHeader(
                index=m_idx,
                time_sig=(num, den),
                tempo_bpm=bar_tempo,
                is_repeat_open=rep_open,
                repeat_close=rep_close,
                repeat_alternative=rep_alt,
                section_title=sec_title,
                section_letter=sec_letter,
            )
        )

    raw_tracks: list[RawTrack] = []
    for t_idx, tr_el in enumerate(tracks_xml):
        name_el = _xml_first(tr_el, "Name")
        t_name = (name_el.text or "").strip() if name_el is not None else f"Track {t_idx + 1}"

        is_perc_xml = False
        for el in tr_el.iter():
            if not isinstance(el.tag, str):
                continue
            tag_l = el.tag.lower()
            txt = (el.text or "").strip().lower()
            if "percussion" in tag_l or tag_l in ("drums", "drumkit"):
                if txt not in ("false", "0"):
                    is_perc_xml = True
                    break
            if tag_l in ("type", "instrumenttype", "clef") and "percussion" in txt:
                is_perc_xml = True
                break
            if "percussion" in txt and tag_l in ("name", "value", "type"):
                is_perc_xml = True
                break
            if tag_l in ("channel", "primarychannel", "midichannel"):
                try:
                    if int(float(txt)) == 9:
                        is_perc_xml = True
                        break
                except ValueError:
                    pass
            if tag_l in ("percussion", "ispercussion") and txt in ("true", "1"):
                is_perc_xml = True
                break

        low_name = t_name.lower()
        if any(k in low_name for k in ("drum", "бараб", "удар", "perc", "kit")):
            is_perc_xml = True

        # Строй трека из <Tuning> (в файле — от нижней струны к верхней);
        # пусто/нули (ударные) → стандартный строй, число струн = 6.
        tuning = _gpif_track_tuning(tr_el) or list(STANDARD_TUNING)
        num_strings = len(tuning) if len(tuning) >= 4 else len(STANDARD_TUNING)

        role = _detect_instrument_role(t_name, is_perc_xml, num_strings, 25)
        is_perc = (role == "drums") or is_perc_xml
        # C3.2: каподастр из <CapoFret> (у ударных не применяется)
        capo = 0 if is_perc else _gpif_track_capo(tr_el)

        perc_by_id, perc_by_ev, perc_by_el = _parse_percussion_map(root, tr_el)

        prog = 0
        for key_path in (
            ("GeneralMidi", "Program"),
            ("Midi", "Program"),
            ("Channel", "Program"),
            ("Sound", "Program"),
        ):
            el_parent = tr_el
            ok = True
            for k in key_path:
                el_parent = _xml_first(el_parent, k)
                if el_parent is None:
                    ok = False
                    break
            if ok and el_parent is not None:
                try:
                    prog = int(float((el_parent.text or "0").strip().split()[0]))
                    break
                except ValueError:
                    pass
        if is_perc:
            prog = 0
        elif role == "bass":
            prog = 33
        elif role == "keys":
            prog = 0 if prog == 0 else prog
        elif role == "lead_guitar":
            prog = 29 if prog == 0 else prog
        elif role == "acoustic_guitar" or role == "rhythm_guitar":
            prog = 25 if prog == 0 else prog

        def _parse_voice_beats(voice_el) -> list[RawBeat]:
            beats_out: list[RawBeat] = []
            offset_ticks = 0
            for bid in _xml_ids_from(_xml_first(voice_el, "Beats"), "Beat"):
                b_el = beats_map.get(bid)
                if b_el is None:
                    continue
                r_el = _xml_first(b_el, "Rhythm")
                r_id = None
                if r_el is not None:
                    ref_str = r_el.get("ref") or (r_el.text or "").strip()
                    if ref_str:
                        try:
                            r_id = int(ref_str)
                        except ValueError:
                            pass
                dur_ticks = _xml_rhythm_ticks(rhythms_map.get(r_id))

                raw_notes: list[RawNote] = []
                for nid in _xml_ids_from(_xml_first(b_el, "Notes"), "Note"):
                    n_el = notes_map.get(nid)
                    if n_el is None:
                        continue
                    props = _xml_first(n_el, "Properties")

                    if not is_perc:
                        st_s = _xml_note_val(n_el, props, "String")
                        fr_s = _xml_note_val(n_el, props, "Fret")
                        try:
                            st_raw = int(float(st_s))
                            fr_i = int(float(fr_s))
                        except (TypeError, ValueError):
                            continue
                        # GPIF: <String> 0-базовый от САМОЙ НИЗКОЙ струны (0 = 6-я у гитары,
                        # 0 = 4-я у баса). Внутренний формат GPS: 1-базовый от САМОЙ ВЫСОКОЙ.
                        st_i = num_strings - st_raw
                        if not (1 <= st_i <= num_strings) or not (0 <= fr_i <= 30):
                            continue
                    else:
                        midi: int | None = None

                        for key in ("Midi", "OutputMidi", "MidiNote"):
                            ms = _xml_note_val(n_el, props, key)
                            if ms:
                                try:
                                    midi = int(float(ms))
                                    break
                                except ValueError:
                                    pass

                        if midi is None:
                            for ref_tag in ("Instrument", "Articulation", "Sound"):
                                ref_el = _xml_first(n_el, ref_tag)
                                if ref_el is not None:
                                    r = ref_el.get("ref") or (ref_el.text or "").strip()
                                    if r:
                                        try:
                                            rid = int(r)
                                            if rid in perc_by_id:
                                                midi = perc_by_id[rid]
                                                break
                                        except ValueError:
                                            pass

                        elem: int | None = None
                        var: int | None = None
                        es = _xml_note_val(n_el, props, "Element")
                        vs = _xml_note_val(n_el, props, "Variation")
                        if es:
                            try:
                                elem = int(float(es))
                            except ValueError:
                                pass
                        if vs:
                            try:
                                var = int(float(vs))
                            except ValueError:
                                pass

                        if midi is None and elem is not None:
                            if (elem, var or 0) in perc_by_ev:
                                midi = perc_by_ev[(elem, var or 0)]
                            elif elem in perc_by_el:
                                midi = perc_by_el[elem]
                            else:
                                midi = _drum_midi_from_element(elem, var or 0)

                        if midi is None:
                            st_s = _xml_note_val(n_el, props, "String")
                            fr_s = _xml_note_val(n_el, props, "Fret")
                            if st_s is not None:
                                try:
                                    st_raw = int(float(st_s))
                                    lane_raw = st_raw + 1 if 0 <= st_raw <= 5 else st_raw
                                    fr_val = int(float(fr_s)) if fr_s is not None else 0
                                    if 27 <= fr_val <= 87:
                                        midi = fr_val
                                    else:
                                        midi = _drum_midi_from_element(max(0, lane_raw - 1), 0)
                                except ValueError:
                                    pass

                        if midi is None:
                            midi = 36
                        midi = max(27, min(87, int(midi)))
                        st_i = _drum_lane_from_midi(midi)
                        fr_i = midi

                    tie_el = _xml_first(n_el, "Tie")
                    is_tied = tie_el is not None and (tie_el.get("destination") or "").lower() == "true"
                    tech = Technique.DEAD_NOTE if _xml_note_val(n_el, props, "Muted") == "1" else Technique.NONE

                    raw_notes.append(
                        RawNote(
                            string=st_i,
                            fret=fr_i,
                            velocity=95,
                            technique=tech,
                            bend_semitones=0.0,
                            is_tied=is_tied,
                        )
                    )

                beats_out.append(
                    RawBeat(
                        offset_ticks=offset_ticks,
                        duration_ticks=dur_ticks,
                        notes=raw_notes,
                        is_rest=(len(raw_notes) == 0),
                    )
                )
                offset_ticks += dur_ticks
            return beats_out

        measures_beats: list[list[RawBeat]] = []
        for mb in master_bars:
            bars_el = _xml_first(mb, "Bars")
            bar_obj = None
            if bars_el is not None:
                bar_ids = _xml_ids_from(bars_el, "Bar")
                if not bar_ids:
                    txt_ids = []
                    for tok in (bars_el.text or "").split():
                        try:
                            txt_ids.append(int(tok))
                        except ValueError:
                            pass
                    bar_ids = txt_ids
                if t_idx < len(bar_ids):
                    bar_obj = bars_map.get(bar_ids[t_idx])

            beats_list: list[RawBeat] = []
            if bar_obj is not None:
                voice_ids = _xml_ids_from(_xml_first(bar_obj, "Voices"), "Voice")
                if not voice_ids:
                    v_txt = []
                    for tok in ((_xml_first(bar_obj, "Voices").text or "") if _xml_first(bar_obj, "Voices") is not None else "").split():
                        try:
                            v_txt.append(int(tok))
                        except ValueError:
                            pass
                    voice_ids = v_txt
                valid_voices = [voices_map[vid] for vid in voice_ids if vid in voices_map and vid >= 0]
                if valid_voices:
                    if is_perc:
                        voice_beats_list = [_parse_voice_beats(v) for v in valid_voices]
                        if len(voice_beats_list) > 1:
                            beats_list = _merge_voice_beats(voice_beats_list)
                        elif voice_beats_list:
                            beats_list = voice_beats_list[0]
                    else:
                        # для гитары берём первый голос, но если он пуст — первый непустой
                        parsed = [_parse_voice_beats(v) for v in valid_voices]
                        non_empty = [pb for pb in parsed if any(rb.notes for rb in pb)]
                        beats_list = non_empty[0] if non_empty else (parsed[0] if parsed else [])

            measures_beats.append(beats_list)

        raw_tracks.append(
            RawTrack(
                index=t_idx,
                name=t_name,
                instrument_role=role,
                program=prog,
                channel_hint=9 if is_perc else (t_idx if t_idx < 9 else t_idx + 1),
                is_percussion=is_perc,
                tuning=tuning,
                capo=capo,
                measures_beats=measures_beats,
            )
        )

    return RawScore(
        title=title,
        artist=artist,
        initial_tempo=initial_tempo,
        headers=raw_headers,
        tracks=raw_tracks,
    )


def _detect_file_kind(path: str) -> str:
    with open(path, "rb") as f:
        head = f.read(64)
    stripped = head.lstrip()
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if stripped.startswith(b"<?xml") or stripped.startswith(b"<"):
        return "xml"
    return "binary"


class _BitReader:
    """Читает биты MSB-first из массива байт (как в BCFZ)."""
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def bit(self) -> int:
        if self.pos >= len(self.data) * 8:
            raise EOFError("truncated BCFZ stream")
        byte = self.data[self.pos // 8]
        b = (byte >> (7 - (self.pos % 8))) & 1
        self.pos += 1
        return b

    def bits(self, n: int) -> int:
        v = 0
        for _ in range(n):
            v = (v << 1) | self.bit()
        return v

    def bits_reversed(self, n: int) -> int:
        v = 0
        for i in range(n):
            v |= self.bit() << i
        return v


def _decompress_bcfz(data: bytes) -> bytes:
    """Распаковка BCFZ (Guitar Pro 6 .gpx) -> BCFS образ."""
    if not data.startswith(b"BCFZ"):
        return data

    if len(data) < 8:
        raise ValueError("BCFZ: слишком короткий заголовок")

    expected = int.from_bytes(data[4:8], "little", signed=True)
    if expected < 0 or expected > (256 << 20):
        raise ValueError(f"BCFZ: неправдоподобный размер {expected}")

    out = bytearray()
    bits = _BitReader(data[8:])

    while len(out) < expected and bits.pos < len(bits.data) * 8:
        try:
            flag = bits.bit()
        except EOFError:
            break

        if flag == 1:
            try:
                word = bits.bits(4)
                offset = bits.bits_reversed(word)
                size = bits.bits_reversed(word)
            except EOFError:
                break
            if offset == 0 or offset > len(out):
                raise ValueError("BCFZ: некорректная обратная ссылка")
            start = len(out) - offset
            for i in range(min(size, offset)):
                out.append(out[start + i])
        else:
            try:
                size = bits.bits_reversed(2)
            except EOFError:
                break
            for _ in range(size):
                try:
                    byte = bits.bits(8)
                except EOFError:
                    break
                out.append(byte & 0xFF)

    del out[expected:]
    return bytes(out)


def _extract_gpif_from_bcfs(bcfs: bytes) -> bytes:
    """Извлекает score.gpif из BCFS образа (после распаковки BCFZ)."""
    if not bcfs.startswith(b"BCFS"):
        raise ValueError("ожидался BCFS-образ после распаковки BCFZ")

    SECTOR = 0x1000
    data = bcfs[4:]  # убираем magic "BCFS", дальше начинается sector 0

    def int_at(off: int) -> int | None:
        if off < 0 or off + 4 > len(data):
            return None
        v = int.from_bytes(data[off:off + 4], "little", signed=True)
        return max(0, v)

    offset = SECTOR
    while offset + SECTOR <= len(data):
        if int_at(offset) == 2:
            name_raw = data[offset + 4:offset + 4 + 127]
            end = name_raw.find(b"\x00")
            if end < 0:
                end = len(name_raw)
            name = name_raw[:end].decode("utf-8", "ignore")
            size = int_at(offset + 0x8C)
            if size is None:
                raise ValueError("BCFS: обрезанная запись файла")

            contents = bytearray()
            pointer = offset + 0x94
            while len(contents) < size:
                block = int_at(pointer)
                if block is None or block == 0:
                    break
                start = block * SECTOR
                chunk = data[start:min(start + SECTOR, len(data))]
                if not chunk:
                    break
                contents.extend(chunk)
                pointer += 4

            del contents[size:]
            if name.lower().endswith(".gpif"):
                return bytes(contents)
        offset += SECTOR

    raise ValueError("BCFS: не найден файл score.gpif")

def _looks_like_legacy_gp(path: str) -> bool:
    try:
        with open(path, "rb") as f:
            head = f.read(64)
        return b"FICHIER GUITAR PRO" in head
    except OSError:
        return False


def load_raw_score(path: str) -> RawScore:
    ext = os.path.splitext(path)[1].lower()

    # GP3/4/5 и переименованные .gtp с заголовком FICHIER GUITAR PRO
    if ext in (".gp3", ".gp4", ".gp5", ".gtp") or _looks_like_legacy_gp(path):
        return _parse_gp345_to_raw(path)

    # GP6/GP7/GP8 и любые ZIP / BCFZ / XML
    if ext in (".gpx", ".gp"):
        return _parse_gpx_gp_to_raw(path)

    with open(path, "rb") as f:
        head = f.read(16)
    if head.startswith(b"BCFZ") or head.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")) or head.lstrip().startswith(b"<"):
        return _parse_gpx_gp_to_raw(path)

    raise ValueError(f"Неподдерживаемый формат табулатуры: {ext}")
class LazySongHandle:
    def __init__(self, raw_score: RawScore, sample_rate: int = 48000) -> None:
        self.raw_score = raw_score
        self._sample_rate = int(sample_rate)
        self._song: Song | None = None

    @property
    def is_expanded(self) -> bool:
        return self._song is not None and self._song.is_expanded

    def get_song(self) -> Song:
        if self._song is None:
            self._song = build_song(self.raw_score, self._sample_rate)
        return self._song

    def rebuild_for_samplerate(self, new_sample_rate: int) -> Song:
        self._sample_rate = int(new_sample_rate)
        self._song = build_song(self.raw_score, self._sample_rate)
        return self._song


def open_gp_file(path: str, sample_rate: int = 48000) -> LazySongHandle:
    raw = load_raw_score(path)
    return LazySongHandle(raw_score=raw, sample_rate=sample_rate)