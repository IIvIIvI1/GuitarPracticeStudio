from __future__ import annotations

import os
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from core.models import Beat, Measure, Note, Song, Technique, Track

PPQ = 960  # Единая сетка тиков на четверть (кратно 480, триолям и 64-м)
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
    repeat_alternative: int = 0  # Битовая маска вольт (1 = 1-я вольта, 2 = 2-я вольта, ...)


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
    """Разворачивает репризы и вольты по битовой маске (контракт Р-2)."""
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

        # Проверка вольт (битовая маска: бит 0 -> 1-й проход, бит 1 -> 2-й проход и т.д.)
        if hdr.repeat_alternative > 0:
            pass_bit = 1 << (pass_num - 1)
            if (hdr.repeat_alternative & pass_bit) == 0:
                idx += 1
                continue

        order.append(idx)

        if hdr.repeat_close > 0:
            if idx not in repeats_left:
                # В GP repeatClose >= 2 означает общее число проходов (в некоторых файлах 1 = 1 повтор)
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
    """Переводит тики в целые сэмплы с накоплением и переносом дробного остатка (Р-1)."""
    safe_bpm = max(20.0, min(400.0, float(tempo_bpm)))
    exact = (float(ticks) / float(PPQ)) * (60.0 / safe_bpm) * float(sample_rate) + remainder_acc
    whole = int(round(exact))
    new_remainder = exact - float(whole)
    return whole, new_remainder


def build_song(raw: RawScore, sample_rate: int) -> Song:
    """Компилирует RawScore в Song со строгим временем в int сэмплах (Р-1, Р-2)."""
    sr = int(sample_rate)
    expanded_indices = expand_measure_indices(raw.headers)

    # 1. Считаем единую временную шкалу тактов в сэмплах с учётом смен темпа на месте (Р-1)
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

    # 2. Собираем дорожки с синхронной длиной в сэмплах
    out_tracks: list[Track] = []
    for r_tr in raw.tracks:
        out_measures: list[Measure] = []
        last_active_notes: dict[int, Note] = {}  # string -> последняя нота для склейки tie

        for exp_idx, (raw_m_idx, hdr, m_start, m_dur, m_tempo) in enumerate(measure_timeline):
            raw_beats = r_tr.measures_beats[raw_m_idx] if raw_m_idx < len(r_tr.measures_beats) else []
            out_beats: list[Beat] = []

            beat_cur_sample = m_start
            beat_rem_acc = 0.0

            for rb in raw_beats:
                b_dur_samples, beat_rem_acc = _ticks_to_samples_accum(
                    rb.duration_ticks, m_tempo, sr, beat_rem_acc
                )
                # Не вылезаем за правую границу такта из-за микроокругления
                if beat_cur_sample + b_dur_samples > m_start + m_dur:
                    b_dur_samples = max(0, (m_start + m_dur) - beat_cur_sample)

                out_notes: list[Note] = []
                for rn in rb.notes:
                    if rn.is_tied and rn.string in last_active_notes:
                        prev_note = last_active_notes[rn.string]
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
                    last_active_notes[rn.string] = note_obj

                # Очищаем активные лиги для струн, которые замолчали на этом бите
                active_strings_now = {rn.string for rn in rb.notes}
                for st_key in list(last_active_notes.keys()):
                    if st_key not in active_strings_now:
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
            )
        )

    return Song(
        title=raw.title,
        artist=raw.artist,
        sample_rate=sr,
        tracks=out_tracks,
        is_expanded=True,
    )
_GP_DURATION_TICKS = {
    1: PPQ * 4,       # Целая (3840)
    2: PPQ * 2,       # Половинная (1920)
    4: PPQ,           # Четверть (960)
    8: PPQ // 2,      # Восьмая (480)
    16: PPQ // 4,     # Шестнадцатая (240)
    32: PPQ // 8,     # Тридцать вторая (120)
    64: PPQ // 16,    # Шестьдесят четвёртая (60)
}


def _fix_cp1251(text: str | None) -> str:
    if not text:
        return ""
    try:
        return text.encode("latin1").decode("cp1251")
    except Exception:
        return text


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
            # Точная целочисленная арифметика для триолей (3 в 2 -> 960 * 2 // 3 = 640 тиков)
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

    # Р-6: осознанный срез GP-таймлайна бенда в одно значение амплитуды для Этапа 0/1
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
                tempo_bpm=None,  # Заполним ниже из MixTableChange внутри тактов
                is_repeat_open=bool(getattr(h, "isRepeatOpen", False)),
                repeat_close=int(getattr(h, "repeatClose", 0) or 0),
                repeat_alternative=int(getattr(h, "repeatAlternative", 0) or 0),
            )
        )

    raw_tracks: list[RawTrack] = []
    for t_idx, tr in enumerate(getattr(gp_song, "tracks", []) or []):
        t_name = _fix_cp1251(getattr(tr, "name", "")) or f"Track {t_idx + 1}"
        ch_obj = getattr(tr, "channel", None)
        ch_num = int(getattr(ch_obj, "channel", t_idx) or t_idx)
        gm_prog = int(getattr(ch_obj, "instrument", 25) or 25)

        is_perc = bool(getattr(tr, "isPercussionTrack", False)) or (ch_num == 9)
        strings = getattr(tr, "strings", []) or []
        tuning = [int(getattr(s, "value", 40) or 40) for s in strings] or list(STANDARD_TUNING)
        capo = int(getattr(tr, "offset", 0) or 0)
        role = _detect_instrument_role(t_name, is_perc, len(strings), gm_prog)

        measures_beats: list[list[RawBeat]] = []
        gp_measures = getattr(tr, "measures", []) or []

        for m_idx, m in enumerate(gp_measures):
            voices = getattr(m, "voices", []) or []
            beats_list: list[RawBeat] = []

            # Проверяем смену темпа во всех голосах такта (Р-1)
            for v in voices:
                for b in getattr(v, "beats", []) or []:
                    eff_b = getattr(b, "effect", None)
                    mix = getattr(eff_b, "mixTableChange", None) if eff_b else None
                    tempo_chg = getattr(mix, "tempo", None) if mix else None
                    if tempo_chg is not None and m_idx < len(raw_headers):
                        new_bpm = float(getattr(tempo_chg, "value", 0) or 0)
                        if new_bpm > 0:
                            raw_headers[m_idx].tempo_bpm = new_bpm

            # Основной голос (voice 0) для формирования сетки такта
            if voices:
                offset_ticks = 0
                for b in getattr(voices[0], "beats", []) or []:
                    dur_ticks = _gp_beat_ticks(b)
                    b_status = getattr(getattr(b, "status", None), "name", "")
                    is_rest = b_status == "rest"

                    raw_notes: list[RawNote] = []
                    if not is_rest:
                        for n in getattr(b, "notes", []) or []:
                            st = int(getattr(n, "string", 1) or 1)
                            fr = int(getattr(n, "value", 0) or 0)
                            vel = int(getattr(n, "velocity", 95) or 95)
                            if not (1 <= st <= 7) or not (0 <= fr <= 30):
                                continue
                            tech, bend_semi, is_tied = _gp_extract_note_effects(n)
                            raw_notes.append(
                                RawNote(
                                    string=st,
                                    fret=fr,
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

            measures_beats.append(beats_list)

        raw_tracks.append(
            RawTrack(
                index=t_idx,
                name=t_name,
                instrument_role=role,
                program=gm_prog,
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
    return [c for c in el if c.tag.lower() == low]


def _xml_first(el, name: str):
    k = _xml_kids(el, name)
    return k[0] if k else None


def _xml_by_id(el, name: str) -> dict[int, ET.Element]:
    out: dict[int, ET.Element] = {}
    for c in _xml_kids(el, name):
        try:
            out[int(c.get("id"))] = c
        except (TypeError, ValueError):
            pass
    return out


def _xml_ids_from(container, name: str) -> list[int]:
    out: list[int] = []
    if container is None:
        return out
    for e in _xml_kids(container, name):
        txt = (e.text or "").strip()
        if txt:
            for tok in txt.split():
                try:
                    out.append(int(tok))
                except ValueError:
                    pass
            continue
        aid = e.get("id")
        if aid:
            try:
                out.append(int(aid))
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
        for tag in ("Value", "Int", "Float", "Fret", "String", "Bitset", "Number"):
            el = _xml_first(p, tag)
            if el is not None and (el.text or "").strip():
                return el.text.strip()
        for sub in p.iter():
            if sub is not p and (sub.text or "").strip():
                return sub.text.strip()
    return None
def _parse_gpx_gp_to_raw(path: str) -> RawScore:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        xml_name = next((n for n in names if n.lower().endswith("score.gpif")), None)
        if xml_name is None:
            xml_name = next((n for n in names if n.lower().endswith("score.gpx")), None)
        if xml_name is None:
            raise ValueError(f"В архиве {os.path.basename(path)} не найден score.gpif / score.gpx")
        root = ET.fromstring(_strip_ns(zf.read(xml_name).decode("utf-8", "ignore")))

    score_el = _xml_first(root, "Score") or root

    def _sec(name: str):
        el = _xml_first(root, name)
        return el if el is not None else _xml_first(score_el, name)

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

    bars_map = _xml_by_id(_sec("Bars"), "Bar")
    voices_map = _xml_by_id(_sec("Voices"), "Voice")
    beats_map = _xml_by_id(_sec("Beats"), "Beat")
    notes_map = _xml_by_id(_sec("Notes"), "Note")
    rhythms_map = _xml_by_id(_sec("Rhythms"), "Rhythm")

    master_track = _xml_first(root, "MasterTrack") or _xml_first(score_el, "MasterTrack")
    tracks_xml = _xml_kids(_xml_first(master_track, "Tracks"), "Track") if master_track is not None else []
    if not tracks_xml:
        tracks_xml = _xml_kids(_sec("Tracks"), "Track")

    master_bars = _xml_kids(_sec("MasterBars"), "MasterBar")
    tempo_by_bar: dict[int, float] = {}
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
                        b_idx = int((bar_el.text or "0").strip())
                        bpm_val = float((val_el.text or "120").strip().split()[0])
                        if bpm_val > 0:
                            tempo_by_bar[b_idx] = bpm_val
                    except ValueError:
                        pass

    initial_tempo = tempo_by_bar.get(0, 120.0)
    raw_headers: list[RawMeasureHeader] = []
    for m_idx, mb in enumerate(master_bars):
        num, den = 4, 4
        time_el = _xml_first(mb, "Time")
        if time_el is not None and "/" in (time_el.text or ""):
            parts = (time_el.text or "4/4").strip().split("/")
            try:
                num, den = int(parts[0]), int(parts[1])
            except ValueError:
                num, den = 4, 4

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

        raw_headers.append(
            RawMeasureHeader(
                index=m_idx,
                time_sig=(num, den),
                tempo_bpm=tempo_by_bar.get(m_idx),
                is_repeat_open=rep_open,
                repeat_close=rep_close,
                repeat_alternative=rep_alt,
            )
        )
    raw_tracks: list[RawTrack] = []
    for t_idx, tr_el in enumerate(tracks_xml):
        name_el = _xml_first(tr_el, "Name")
        t_name = (name_el.text or "").strip() if name_el is not None else f"Track {t_idx + 1}"
        role = _detect_instrument_role(t_name, False, 6, 25)
        is_perc = role == "drums"

        measures_beats: list[list[RawBeat]] = []
        for mb in master_bars:
            bars_el = _xml_first(mb, "Bars")
            bar_obj = None
            if bars_el is not None:
                bar_ids = (bars_el.text or "").strip().split()
                if t_idx < len(bar_ids):
                    try:
                        bar_obj = bars_map.get(int(bar_ids[t_idx]))
                    except ValueError:
                        bar_obj = None

            beats_list: list[RawBeat] = []
            if bar_obj is not None:
                voice_ids = _xml_ids_from(_xml_first(bar_obj, "Voices"), "Voice")
                valid_voices = [voices_map[vid] for vid in voice_ids if vid in voices_map and vid >= 0]
                if valid_voices:
                    offset_ticks = 0
                    for bid in _xml_ids_from(_xml_first(valid_voices[0], "Beats"), "Beat"):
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
                            st_s = _xml_prop_val(props, "String")
                            fr_s = _xml_prop_val(props, "Fret")
                            try:
                                st_i = int(st_s) + 1
                                fr_i = int(fr_s)
                            except (TypeError, ValueError):
                                continue
                            if not (1 <= st_i <= 7) or not (0 <= fr_i <= 30):
                                continue

                            tie_el = _xml_first(n_el, "Tie")
                            is_tied = tie_el is not None and (tie_el.get("destination") or "").lower() == "true"
                            tech = Technique.DEAD_NOTE if _xml_prop_val(props, "Muted") == "1" else Technique.NONE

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

                        beats_list.append(
                            RawBeat(
                                offset_ticks=offset_ticks,
                                duration_ticks=dur_ticks,
                                notes=raw_notes,
                                is_rest=(len(raw_notes) == 0),
                            )
                        )
                        offset_ticks += dur_ticks

            measures_beats.append(beats_list)

        raw_tracks.append(
            RawTrack(
                index=t_idx,
                name=t_name,
                instrument_role=role,
                program=25,
                channel_hint=9 if is_perc else (t_idx if t_idx < 9 else t_idx + 1),
                is_percussion=is_perc,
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


def load_raw_score(path: str) -> RawScore:
    """Читает любой поддерживаемый формат (.gp3/.gp4/.gp5/.gpx/.gp) в RawScore без блокирующего разворота."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".gp3", ".gp4", ".gp5"):
        return _parse_gp345_to_raw(path)
    if ext in (".gpx", ".gp"):
        return _parse_gpx_gp_to_raw(path)
    raise ValueError(f"Неподдерживаемый формат табулатуры: {ext}")


class LazySongHandle:
    """Контейнер ленивого разворота аранжировки (контракт Р-2) и дешёвого пересчёта SR (Р-1)."""

    def __init__(self, raw_score: RawScore, sample_rate: int = 48000) -> None:
        self.raw_score = raw_score
        self._sample_rate = int(sample_rate)
        self._song: Song | None = None

    @property
    def is_expanded(self) -> bool:
        return self._song is not None and self._song.is_expanded

    def get_song(self) -> Song:
        """Возвращает развёрнутую Song; при первом вызове перед Play выполняет build_song()."""
        if self._song is None:
            self._song = build_song(self.raw_score, self._sample_rate)
        return self._song

    def rebuild_for_samplerate(self, new_sample_rate: int) -> Song:
        """Пересчитывает позиции сэмплов при смене аудиоустройства (44100 <-> 48000) без чтения диска."""
        self._sample_rate = int(new_sample_rate)
        self._song = build_song(self.raw_score, self._sample_rate)
        return self._song


def open_gp_file(path: str, sample_rate: int = 48000) -> LazySongHandle:
    """Мгновенно открывает табулатуру (Этап А), откладывая разворот до первого Play (Р-2)."""
    raw = load_raw_score(path)
    return LazySongHandle(raw_score=raw, sample_rate=sample_rate)
