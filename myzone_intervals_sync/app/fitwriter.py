"""Write FIT files: HR-only sessions from Myzone, and Stages rides with Myzone HR added."""

from __future__ import annotations

import io
import itertools
import re
from datetime import UTC, datetime, timedelta

import fitdecode
from fit_tool.fit_file_builder import FitFileBuilder
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.messages.event_message import EventMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.profile_type import Event, EventType, FileType, Manufacturer, Sport, SubSport

from .model import HrSession

# Myzone activity label (lower case, substring) -> FIT sport / sub-sport
SPORTS = [
    ("meditation", Sport.MEDITATION, SubSport.GENERIC),
    ("sound bath", Sport.MEDITATION, SubSport.GENERIC),
    ("aqua", Sport.SWIMMING, SubSport.GENERIC),
    ("gym floor", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("indoor cycling", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("rhythm", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("cycl", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("spin", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("yoga", Sport.TRAINING, SubSport.YOGA),
    ("pilates", Sport.TRAINING, SubSport.PILATES),
    ("reformer", Sport.TRAINING, SubSport.PILATES),
    ("spirit", Sport.TRAINING, SubSport.YOGA),
    ("holistic", Sport.TRAINING, SubSport.YOGA),
    ("ign1te", Sport.HIIT, SubSport.HIIT),
    ("hyrox", Sport.TRAINING, SubSport.CARDIO_TRAINING),  # Phil: Hyrox is Crossfit
    ("total body", Sport.HIIT, SubSport.HIIT),
    ("strength", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("cyclone", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("wattbike", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("bodypump", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("pump", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("kettlebell", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("pt", Sport.TRAINING, SubSport.STRENGTH_TRAINING),  # personal training with Tom
    ("circuit", Sport.HIIT, SubSport.HIIT),
    ("blaze", Sport.HIIT, SubSport.HIIT),
    ("hiit", Sport.HIIT, SubSport.HIIT),
    ("weighttraining", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("weight", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("strength", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("row", Sport.ROWING, SubSport.INDOOR_ROWING),
    ("walk", Sport.WALKING, SubSport.GENERIC),
    ("tread", Sport.RUNNING, SubSport.INDOOR_RUNNING),  # a modifier: see _WEAK
    ("run", Sport.RUNNING, SubSport.GENERIC),
    ("sprint", Sport.RUNNING, SubSport.GENERIC),
    ("stride", Sport.RUNNING, SubSport.GENERIC),
    ("swim", Sport.SWIMMING, SubSport.GENERIC),
]


def _key_re(key: str) -> re.Pattern[str]:
    # Keywords match anywhere ("Parkrun", "6xStrides"), except very short ones such as "pt",
    # which must be a whole word ("empty legs" is not PT).
    return re.compile(rf"\b{re.escape(key)}\b" if len(key) <= 2 else re.escape(key))


_KEYS = [(_key_re(k), sport, sub) for k, sport, sub in SPORTS]


# Words that only qualify another: "Tread" says a run or walk was indoors, and SPIRIT is the
# brand for a family of classes ("SPIRIT Sound Bath" is a sound bath). Used only when alone.
_WEAK = {"tread", "spirit"}


def sport_for(label: str) -> tuple[Sport, SubSport]:
    """The sport the label names first: "Fresh Bodypump, no cyclone before!" is BodyPump and
    "PT Tom: squats, run lunges" is PT."""
    low = (label or "").lower()
    hits = [(m.start(), i) for i, (rx, _, _) in enumerate(_KEYS) if (m := rx.search(low))]
    strong = [h for h in hits if SPORTS[h[1]][0] not in _WEAK]
    if not hits:
        return Sport.TRAINING, SubSport.GENERIC
    _, sport, sub = _KEYS[min(strong or hits)[1]]
    if sport == Sport.RUNNING and any(SPORTS[i][0] == "tread" for _, i in hits):
        sub = SubSport.INDOOR_RUNNING
    return sport, sub


def _ms(dt: datetime) -> int:
    return round(dt.timestamp() * 1000)


def _spacing(samples: list[tuple[int, int]]) -> float:
    gaps = sorted(b[0] - a[0] for a, b in itertools.pairwise(samples) if b[0] > a[0])
    return float(gaps[len(gaps) // 2]) if gaps else 60.0


def hr_at(samples: list[tuple[int, int]], offset_s: float, spacing: float | None = None) -> int | None:
    """Heart rate at offset_s seconds into a session.

    Myzone's CSV gives one value per minute, stamped HH:MM, and that value is the average over
    the minute that starts then (checked against a second-by-second recording of the same belt:
    0.4 bpm mean difference, no clock offset). So each value belongs at the middle of its
    minute, and the seconds in between are interpolated in a straight line. Before the first
    middle and after the last one the value is held to the edge of its minute. Missing minutes
    are left empty rather than bridged.
    """
    if not samples:
        return None
    step = spacing or _spacing(samples)
    half = step / 2
    if offset_s < samples[0][0] or offset_s > samples[-1][0] + step:
        return None
    prev = None
    for t, bpm in samples:
        c = t + half
        if c > offset_s:
            if prev is None:
                return bpm  # first half of the first minute
            pt, pv = prev
            pc = pt + half
            if t - pt > step * 1.5:  # a gap in the recording
                if offset_s < pt + step:
                    return pv
                return bpm if offset_s >= t else None
            return round(pv + (bpm - pv) * (offset_s - pc) / (c - pc))
        prev = (t, bpm)
    return samples[-1][1]  # second half of the last minute


def _wrap(builder: FitFileBuilder, start: datetime, end: datetime, sport: Sport, sub: SubSport, hrs: list[int]) -> None:
    elapsed = (end - start).total_seconds()
    lap = LapMessage()
    lap.timestamp = _ms(end)
    lap.start_time = _ms(start)
    lap.total_elapsed_time = elapsed
    lap.total_timer_time = elapsed
    sess = SessionMessage()
    sess.timestamp = _ms(end)
    sess.start_time = _ms(start)
    sess.total_elapsed_time = elapsed
    sess.total_timer_time = elapsed
    sess.sport = sport
    sess.sub_sport = sub
    if hrs:
        sess.avg_heart_rate = round(sum(hrs) / len(hrs))
        sess.max_heart_rate = max(hrs)
    stop = EventMessage()
    stop.event = Event.TIMER
    stop.event_type = EventType.STOP_ALL
    stop.timestamp = _ms(end)
    act = ActivityMessage()
    act.timestamp = _ms(end)
    act.num_sessions = 1
    act.total_timer_time = elapsed
    builder.add_all([stop, lap, sess, act])


def _header(builder: FitFileBuilder, start: datetime) -> None:
    fid = FileIdMessage()
    fid.type = FileType.ACTIVITY
    fid.manufacturer = Manufacturer.DEVELOPMENT.value
    fid.product = 0
    fid.time_created = _ms(start)
    fid.serial_number = 0x4D5A
    ev = EventMessage()
    ev.event = Event.TIMER
    ev.event_type = EventType.START
    ev.timestamp = _ms(start)
    builder.add_all([fid, ev])


def sport_for_session(s: HrSession, label: str | None = None) -> tuple[Sport, SubSport]:
    """First of: explicit label, the move's name (e.g. "Blaze (Demi)"), Myzone's activity type."""
    for text in (label, s.activity, s.activity_type):
        if text:
            sport, sub = sport_for(text)
            if (sport, sub) != (Sport.TRAINING, SubSport.GENERIC):
                return sport, sub
    return Sport.TRAINING, SubSport.GENERIC


def hr_streams(s: HrSession, start: datetime, seconds: int) -> list[dict]:
    """intervals.icu streams for an activity starting at `start`: a time stream (seconds from
    its start) and Myzone heart rate at each second, None where Myzone has no reading."""
    spacing = _spacing(s.hr)
    offset = (start - s.start).total_seconds()
    hr = [hr_at(s.hr, offset + t, spacing) for t in range(seconds)]
    return [{"type": "time", "data": list(range(seconds))}, {"type": "heartrate", "data": hr}]


def hr_only_fit(s: HrSession, label: str | None = None) -> bytes:
    sport, sub = sport_for_session(s, label)
    b = FitFileBuilder(auto_define=True, min_string_size=50)
    _header(b, s.start)
    hrs = []
    for t in range(0, s.duration_s + 1):
        bpm = hr_at(s.hr, t)
        if bpm is None:
            continue
        r = RecordMessage()
        r.timestamp = _ms(s.start + timedelta(seconds=t))
        r.heart_rate = bpm
        b.add(r)
        hrs.append(bpm)
    _wrap(b, s.start, s.end, sport, sub, hrs)
    return b.build().to_bytes()


RECORD_FIELDS = ("power", "cadence", "speed", "distance", "heart_rate")


def read_records(fit: bytes) -> list[dict]:
    out = []
    with fitdecode.FitReader(io.BytesIO(fit)) as reader:
        for frame in reader:
            if isinstance(frame, fitdecode.FitDataMessage) and frame.name == "record":
                row = {"timestamp": frame.get_value("timestamp", fallback=None)}
                for f in RECORD_FIELDS:
                    row[f] = frame.get_value(f, fallback=None)
                if row["timestamp"]:
                    out.append(row)
    return out


# FIT sport/sub-sport -> the intervals.icu activity type the add-on sets on new workouts
ICU_TYPES = {
    (Sport.CYCLING, SubSport.INDOOR_CYCLING): "Ride",  # plus trainer=true: intervals.icu's indoor ride
    (Sport.CYCLING, None): "Ride",
    (Sport.TRAINING, SubSport.YOGA): "Yoga",
    (Sport.TRAINING, SubSport.CARDIO_TRAINING): "Crossfit",
    (Sport.TRAINING, SubSport.PILATES): "Pilates",
    (Sport.TRAINING, SubSport.STRENGTH_TRAINING): "WeightTraining",
    (Sport.HIIT, None): "HighIntensityIntervalTraining",
    (Sport.ROWING, None): "Rowing",
    (Sport.RUNNING, None): "Run",
    (Sport.SWIMMING, None): "Swim",
    (Sport.WALKING, None): "Walk",
    (Sport.MEDITATION, None): "Other",
}


# Myzone title keyword -> intervals.icu tag
TAGS = {"hyrox": "Hyrox"}


def tags_for(text: str | None) -> list[str]:
    low = (text or "").lower()
    return [tag for key, tag in TAGS.items() if key in low]


def icu_type(sport: Sport, sub: SubSport) -> str:
    return ICU_TYPES.get((sport, sub)) or ICU_TYPES.get((sport, None)) or "Workout"


def icu_fields(sport: Sport, sub: SubSport) -> dict:
    """Fields to set on a new intervals.icu activity: its type, and the indoor (trainer) flag,
    which also makes intervals.icu use the indoor FTP."""
    out: dict[str, str | bool] = {"type": icu_type(sport, sub)}
    if sub in (SubSport.INDOOR_CYCLING, SubSport.INDOOR_ROWING, SubSport.INDOOR_RUNNING):
        out["trainer"] = True
    return out


def icu_label(sport: Sport, sub: SubSport) -> str:
    f = icu_fields(sport, sub)
    return f["type"] + (" (indoor)" if f.get("trainer") else "")


def read_sport(fit: bytes) -> tuple[Sport, SubSport]:
    """Sport/sub-sport from a FIT's session message, so a rebuilt file keeps the original's."""
    try:
        with fitdecode.FitReader(io.BytesIO(fit)) as reader:
            for frame in reader:
                if isinstance(frame, fitdecode.FitDataMessage) and frame.name in ("session", "sport"):
                    sp = frame.get_value("sport", fallback=None)
                    sub = frame.get_value("sub_sport", fallback=None)
                    if isinstance(sp, str):
                        return Sport[sp.upper()], SubSport[(sub or "generic").upper()]
    except Exception:
        pass
    return Sport.CYCLING, SubSport.INDOOR_CYCLING


def ride_with_hr(fit: bytes, s: HrSession | None) -> bytes:
    """The original FIT with Myzone HR filled in on records that have none.

    Every message and field of the original (power, cadence, speed, distance, laps, zones,
    device info...) is written back unchanged; only heart_rate is added. If the file can't be
    round-tripped this way, fall back to rebuilding it from its records."""
    try:
        return _add_hr_in_place(fit, s)
    except Exception as e:
        import logging

        logging.getLogger(__name__).warning("FIT round trip failed (%s); rebuilding from records", e)
        return _rebuild_with_hr(fit, s)


def _add_hr_in_place(fit: bytes, s: HrSession | None) -> bytes:
    from fit_tool.data_message import DataMessage
    from fit_tool.fit_file import FitFile

    ff = FitFile.from_bytes(fit)
    b = FitFileBuilder(auto_define=True, min_string_size=50)
    step = _spacing(s.hr) if s and s.hr else None
    start_ms = _ms(s.start) if s else 0
    n = 0
    for rec in ff.records:
        m = rec.message
        if not isinstance(m, DataMessage):
            continue  # definitions are re-made by the builder
        if s is not None and isinstance(m, RecordMessage) and m.timestamp and not m.heart_rate:
            bpm = hr_at(s.hr, (m.timestamp - start_ms) / 1000, step)
            if bpm is not None:
                m = _with_hr(m, bpm)
                n += 1
        b.add(m)
    return b.build().to_bytes()


def _with_hr(m: RecordMessage, bpm: int) -> RecordMessage:
    """Set heart_rate; if the file's record definition has no HR field, copy the record into a
    fresh one (same fields and values) that can take it."""
    try:
        m.heart_rate = bpm
        return m
    except Exception:
        r = RecordMessage()
        for f in m.fields:
            v = f.get_value()
            if v is not None and isinstance(getattr(type(r), f.name, None), property):
                setattr(r, f.name, v)
        r.heart_rate = bpm
        return r


def _rebuild_with_hr(fit: bytes, s: HrSession | None) -> bytes:
    rows = read_records(fit)
    if not rows:
        raise ValueError("Stages FIT has no records")
    start = rows[0]["timestamp"].astimezone(UTC)
    end = rows[-1]["timestamp"].astimezone(UTC)
    b = FitFileBuilder(auto_define=True, min_string_size=50)
    _header(b, start)
    hrs = []
    for row in rows:
        r = RecordMessage()
        r.timestamp = _ms(row["timestamp"])
        for f in ("power", "cadence", "speed", "distance"):
            if row[f] is not None:
                setattr(r, f, row[f])
        bpm = row["heart_rate"]
        if bpm is None and s is not None:
            bpm = hr_at(s.hr, (row["timestamp"] - s.start).total_seconds())
        if bpm is not None:
            r.heart_rate = bpm
            hrs.append(bpm)
        b.add(r)
    _wrap(b, start, end, *read_sport(fit), hrs)
    return b.build().to_bytes()
