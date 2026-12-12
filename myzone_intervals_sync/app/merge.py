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


def plan(sessions: list[HrSession], rides: list[RideFile], activities: list[Activity]) -> list[Action]:
    actions: list[Action] = []
    used_rides: set[str] = set()

    for s in sorted(sessions, key=lambda x: x.start):
        act = best_match(s.start, s.end, activities)
        ride = best_match(s.start, s.end, [r for r in rides if r.source_id not in used_rides])
        if ride:
            used_rides.add(ride.source_id)

        if act and act.has_hr:
            actions.append(Action("skip", f"{act.source or 'existing'} activity already has HR", s, act))
        elif act and act.has_streams:
            actions.append(Action("add_hr", "activity has no HR; adding Myzone HR only", s, act))
        elif act and act.is_manual:
            actions.append(Action("add_hr_manual", "manual entry (e.g. Hevy) has no HR; adding Myzone HR", s, act))
        elif act and act.is_strava_stub and ride:
            actions.append(Action("upload_ride", "replace Strava copy with Stages FIT + Myzone HR", s, act, ride))
        elif act:
            actions.append(Action("skip", f"{act.source or 'existing'} activity has no data streams to add HR to", s, act))
        elif ride:
            actions.append(Action("upload_ride", "not in intervals.icu; Stages FIT + Myzone HR", s, None, ride))
        elif not s.hr:
            actions.append(Action("skip", "Myzone session has no HR samples", s))
        else:
            actions.append(Action("upload_hr_only", "only Myzone has this session", s))

    for r in rides:
        if r.source_id in used_rides:
            continue
        act = best_match(r.start, r.end, activities)
        if act and not act.is_strava_stub:
            continue  # already in intervals.icu; nothing to add without Myzone HR
        actions.append(Action("upload_ride", "Stages ride with no Myzone session", None, act, r))
    return actions
