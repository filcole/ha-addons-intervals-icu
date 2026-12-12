"""Decide what to do with each Myzone session and Stages ride. Pure logic, no I/O.

Rules agreed with Phil:
- Coros wins. Any activity that already has heart rate is left alone.
- Myzone heart rate is only ever added where an activity has none; power, cadence and
  everything else is never overwritten.
- Manual entries (e.g. Hevy strength sessions) without HR get Myzone HR too.
- Nothing is ever deleted: extra data is uploaded onto the existing activity, which keeps
  its id, name, description, RPE, gear and comments.
- Stages Cloud's FIT is the primary source for cycle classes; a Strava copy is replaced by it.
- A session only Myzone has is created in intervals.icu (with the Stages ride data if
  Stages has a ride at that time).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .model import Activity, HrSession, RideFile

MIN_OVERLAP = 0.5  # share of the shorter of the two that must overlap to count as a match


def overlap_ratio(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> float:
    inter = (min(a_end, b_end) - max(a_start, b_start)).total_seconds()
    shorter = min((a_end - a_start).total_seconds(), (b_end - b_start).total_seconds())
    if inter <= 0 or shorter <= 0:
        return 0.0
    return inter / shorter


def best_match(start: datetime, end: datetime, items: list, min_overlap: float = MIN_OVERLAP):
    scored = [(overlap_ratio(start, end, i.start, i.end), i) for i in items]
    scored = [s for s in scored if s[0] >= min_overlap]
    return max(scored, key=lambda s: s[0])[1] if scored else None


@dataclass
class Action:
    kind: str                  # add_hr | add_hr_manual | upload_ride | upload_hr_only | skip
    reason: str
    session: HrSession | None = None
    activity: Activity | None = None
    ride: RideFile | None = None

    def describe(self) -> str:
        when = (self.session or self.ride or self.activity).start.strftime("%a %d %b %H:%M")
        what = self.session.activity if self.session else "Stages ride"
        target = f" -> {self.activity.id}" if self.activity else ""
        return f"{when} {what}: {self.kind}{target} ({self.reason})"


def matches(start: datetime, end: datetime, items: list, min_overlap: float = MIN_OVERLAP) -> list:
    """Every item that overlaps enough. A belt left on across back-to-back classes gives one long
    Myzone session that fully covers several activities, so all of them count."""
    return [i for i in items if overlap_ratio(start, end, i.start, i.end) >= min_overlap]


def clip(s: HrSession, start: datetime, end: datetime) -> HrSession:
    """The part of a Myzone session between start and end, re-based to start."""
    shift = int((start - s.start).total_seconds())
    hr = [(t - shift, bpm) for t, bpm in s.hr if 0 <= t - shift <= (end - start).total_seconds()]
    return HrSession(f"{s.source_id}@{start:%H%M}", start, int((end - start).total_seconds()),
                     s.activity, hr, s.activity_type)


def _for_activity(s: HrSession, act: Activity, ride: RideFile | None) -> Action:
    if act.is_strava_stub and ride:
        return Action("upload_ride", "replace Strava copy with Stages FIT + Myzone HR", s, act, ride)
    if act.has_hr:
        return Action("skip", f"{act.source or 'existing'} activity already has HR", s, act)
    if act.has_streams:
        return Action("add_hr", "activity has no HR; adding Myzone HR only", s, act)
    if act.is_manual:
        return Action("add_hr_manual", "manual entry (e.g. Hevy) has no HR; adding Myzone HR",
                      clip(s, act.start, act.end), act)
    return Action("skip", f"{act.source or 'existing'} activity has no data streams to add HR to", s, act)


def _myzone_only(s: HrSession, timetable) -> list[Action]:
    """Upload a session only Myzone has; split it per class when the timetable shows the belt
    stayed on across back-to-back classes. The Myzone title wins for naming when it fits."""
    if timetable is None:
        return [Action("upload_hr_only", "only Myzone has this session", s)]
    from . import timetable as tt
    segs = tt.split(s.start, s.end, s.activity, timetable.classes_on(s.start.date()))
    if len(segs) == 1:
        c = segs[0][2]
        if c and tt.title_score(s.activity, c) <= 0 and not s.activity.strip():
            s.activity = c.label
        if c and not s.activity_type:
            s.activity_type = c.class_type or c.name
        note = f"; timetable: {c.label}{' (estimated)' if c and c.estimated else ''}" if c else ""
        return [Action("upload_hr_only", "only Myzone has this session" + note, s)]
    out = []
    for start, end, c in segs:
        part = clip(s, start, end)
        part.source_id = f"{s.source_id}@{start:%H%M}"
        named = tt.title_score(s.activity, c) > 0 and len([1 for _, _, o in segs if tt.title_score(s.activity, o) > 0]) == 1
        part.activity = s.activity if named else c.label
        part.activity_type = c.class_type or c.name
        est = " (estimated timetable)" if c.estimated else ""
        out.append(Action("upload_hr_only", f"only Myzone has this; split by timetable into {len(segs)} classes{est}", part))
    return out


def plan(sessions: list[HrSession], rides: list[RideFile], activities: list[Activity],
         timetable=None) -> list[Action]:
    actions: list[Action] = []
    used_rides: set[str] = set()

    for s in sorted(sessions, key=lambda x: x.start):
        acts = matches(s.start, s.end, activities)
        free_rides = [r for r in rides if r.source_id not in used_rides]
        sess_rides = matches(s.start, s.end, free_rides)
        if not acts and not sess_rides:
            if not s.hr:
                actions.append(Action("skip", "Myzone session has no HR samples", s))
            else:
                actions.extend(_myzone_only(s, timetable))
            continue
        for act in sorted(acts, key=lambda a: a.start):
            ride = best_match(act.start, act.end, [r for r in sess_rides if r.source_id not in used_rides])
            if ride:
                used_rides.add(ride.source_id)
            actions.append(_for_activity(s, act, ride))
        for ride in sess_rides:
            if ride.source_id not in used_rides:
                used_rides.add(ride.source_id)
                actions.append(Action("upload_ride", "not in intervals.icu; Stages FIT + Myzone HR", s, None, ride))

    for r in rides:
        if r.source_id in used_rides:
            continue
        act = best_match(r.start, r.end, activities)
        if act and not act.is_strava_stub:
            continue  # already in intervals.icu; nothing to add without Myzone HR
        actions.append(Action("upload_ride", "Stages ride with no Myzone session", None, act, r))
    return actions
