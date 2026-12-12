"""Write FIT files: HR-only sessions from Myzone, and Stages rides with Myzone HR added."""
from __future__ import annotations

import io
from datetime import datetime, timedelta, timezone

import fitdecode
from fit_tool.fit_file_builder import FitFileBuilder
from fit_tool.profile.messages.activity_message import ActivityMessage
from fit_tool.profile.messages.event_message import EventMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.lap_message import LapMessage
from fit_tool.profile.messages.record_message import RecordMessage
from fit_tool.profile.messages.session_message import SessionMessage
from fit_tool.profile.profile_type import (Event, EventType, FileType, Manufacturer, Sport,
                                           SubSport)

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
    ("total body", Sport.HIIT, SubSport.HIIT),
    ("strength", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("cyclone", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("wattbike", Sport.CYCLING, SubSport.INDOOR_CYCLING),
    ("bodypump", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("pump", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("kettlebell", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("circuit", Sport.HIIT, SubSport.HIIT),
    ("blaze", Sport.HIIT, SubSport.HIIT),
    ("hiit", Sport.HIIT, SubSport.HIIT),
    ("weighttraining", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("weight", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("strength", Sport.TRAINING, SubSport.STRENGTH_TRAINING),
    ("row", Sport.ROWING, SubSport.INDOOR_ROWING),
    ("run", Sport.RUNNING, SubSport.INDOOR_RUNNING),
    ("swim", Sport.SWIMMING, SubSport.GENERIC),
]


def sport_for(label: str) -> tuple[Sport, SubSport]:
    low = (label or "").lower()
    for key, sport, sub in SPORTS:
        if key in low:
            return sport, sub
    return Sport.TRAINING, SubSport.GENERIC


def _ms(dt: datetime) -> int:
    return round(dt.timestamp() * 1000)


def hr_at(samples: list[tuple[int, int]], offset_s: float) -> int | None:
    """Nearest-earlier HR sample, held for up to 90 s (Myzone CSV gives one per minute)."""
    best = None
    for t, bpm in samples:
        if t <= offset_s:
            best = (t, bpm)
        else:
            break
    if best and offset_s - best[0] <= 90:
        return best[1]
    return None


def _wrap(builder: FitFileBuilder, start: datetime, end: datetime, sport: Sport, sub: SubSport,
          hrs: list[int]) -> None:
    elapsed = (end - start).total_seconds()
    lap = LapMessage()
    lap.timestamp = _ms(end); lap.start_time = _ms(start)
    lap.total_elapsed_time = elapsed; lap.total_timer_time = elapsed
    sess = SessionMessage()
    sess.timestamp = _ms(end); sess.start_time = _ms(start)
    sess.total_elapsed_time = elapsed; sess.total_timer_time = elapsed
    sess.sport = sport; sess.sub_sport = sub
    if hrs:
        sess.avg_heart_rate = round(sum(hrs) / len(hrs)); sess.max_heart_rate = max(hrs)
    stop = EventMessage(); stop.event = Event.TIMER; stop.event_type = EventType.STOP_ALL
    stop.timestamp = _ms(end)
    act = ActivityMessage(); act.timestamp = _ms(end); act.num_sessions = 1
    act.total_timer_time = elapsed
    builder.add_all([stop, lap, sess, act])


def _header(builder: FitFileBuilder, start: datetime) -> None:
    fid = FileIdMessage()
    fid.type = FileType.ACTIVITY; fid.manufacturer = Manufacturer.DEVELOPMENT.value
    fid.product = 0; fid.time_created = _ms(start); fid.serial_number = 0x4D5A
    ev = EventMessage(); ev.event = Event.TIMER; ev.event_type = EventType.START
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


def hr_only_fit(s: HrSession, label: str | None = None) -> bytes:
    sport, sub = sport_for_session(s, label)
    b = FitFileBuilder(auto_define=True, min_string_size=50)
    _header(b, s.start)
    hrs = []
    for t in range(0, s.duration_s + 1):
        bpm = hr_at(s.hr, t)
        if bpm is None:
            continue
        r = RecordMessage(); r.timestamp = _ms(s.start + timedelta(seconds=t)); r.heart_rate = bpm
        b.add(r); hrs.append(bpm)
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
    (Sport.TRAINING, SubSport.PILATES): "Pilates",
    (Sport.TRAINING, SubSport.STRENGTH_TRAINING): "WeightTraining",
    (Sport.HIIT, None): "HighIntensityIntervalTraining",
    (Sport.ROWING, None): "Rowing",
    (Sport.RUNNING, None): "Run",
    (Sport.SWIMMING, None): "Swim",
    (Sport.MEDITATION, None): "Other",
}


def icu_type(sport: Sport, sub: SubSport) -> str:
    return ICU_TYPES.get((sport, sub)) or ICU_TYPES.get((sport, None)) or "Workout"


def icu_fields(sport: Sport, sub: SubSport) -> dict:
    """Fields to set on a new intervals.icu activity: its type, and the indoor (trainer) flag,
    which also makes intervals.icu use the indoor FTP."""
    out = {"type": icu_type(sport, sub)}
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
    """Rebuild a Stages FIT with Myzone HR filled in wherever the ride has none.
    Power, cadence, speed and distance are copied as they are."""
    rows = read_records(fit)
    if not rows:
        raise ValueError("Stages FIT has no records")
    start = rows[0]["timestamp"].astimezone(timezone.utc)
    end = rows[-1]["timestamp"].astimezone(timezone.utc)
    b = FitFileBuilder(auto_define=True, min_string_size=50)
    _header(b, start)
    hrs = []
    for row in rows:
        r = RecordMessage(); r.timestamp = _ms(row["timestamp"])
        for f in ("power", "cadence", "speed", "distance"):
            if row[f] is not None:
                setattr(r, f, row[f])
        bpm = row["heart_rate"]
        if bpm is None and s is not None:
            bpm = hr_at(s.hr, (row["timestamp"] - s.start).total_seconds())
        if bpm is not None:
            r.heart_rate = bpm; hrs.append(bpm)
        b.add(r)
    _wrap(b, start, end, *read_sport(fit), hrs)
    return b.build().to_bytes()
