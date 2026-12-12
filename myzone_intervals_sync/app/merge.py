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
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .model import Activity, HrSession, RideFile

MIN_OVERLAP = 0.5  # share of the shorter of the two that must overlap to count as a match
MIN_GAP_MINUTES = 7  # belt-on time outside the matched activities worth a look (a 2K row is ~8 min)
MIN_GAP_SAMPLES = 5


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def overlap_ratio(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> float:
    a_start, a_end, b_start, b_end = map(_aware, (a_start, a_end, b_start, b_end))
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
    kind: str  # add_hr | add_hr_manual | upload_ride | upload_hr_only | skip
    reason: str
    session: HrSession | None = None
    activity: Activity | None = None
    ride: RideFile | None = None
    created_id: str | None = None  # set by sync.apply when a new intervals.icu activity is made

    def changes(self) -> str:
        """What the name and type end up as in intervals.icu."""
        from .fitwriter import icu_label, sport_for_session

        if self.kind == "skip":
            return ""
        if self.kind == "upload_hr_only":
            assert self.session is not None
            return f'new: name "{self.session.activity}", type {icu_label(*sport_for_session(self.session))}'
        a = self.activity
        if a:
            return f'name "{a.name or "?"}" and type {a.type or "?"} unchanged'
        return "new: Stages ride, name and type from the Stages FIT"

    def describe(self) -> str:
        item = self.session or self.ride or self.activity
        assert item is not None
        uk = ZoneInfo("Europe/London")
        start = _aware(item.start).astimezone(uk)
        when = start.strftime("%a %d %b %H:%M")
        if self.kind == "upload_hr_only" or (self.kind == "upload_ride" and not self.activity):
            when += f"-{_aware(item.end).astimezone(uk):%H:%M}"  # a new activity: show its span
        what = self.session.activity if self.session else "Stages ride"
        target = f" -> {self.activity.id}" if self.activity else ""
        ch = self.changes()
        return f"{when} {what}: {self.kind}{target} ({self.reason})" + (f" [{ch}]" if ch else "")


def matches(start: datetime, end: datetime, items: list, min_overlap: float = MIN_OVERLAP) -> list:
    """Every item that overlaps enough. A belt left on across back-to-back classes gives one long
    Myzone session that fully covers several activities, so all of them count."""
    return [i for i in items if overlap_ratio(start, end, i.start, i.end) >= min_overlap]


def clip(s: HrSession, start: datetime, end: datetime) -> HrSession:
    """The part of a Myzone session between start and end, re-based to start."""
    shift = int((start - s.start).total_seconds())
    hr = [(t - shift, bpm) for t, bpm in s.hr if 0 <= t - shift <= (end - start).total_seconds()]
    return HrSession(
        f"{s.source_id}@{start:%H%M}", start, int((end - start).total_seconds()), s.activity, hr, s.activity_type
    )


def _for_activity(s: HrSession, act: Activity, ride: RideFile | None) -> Action:
    if act.is_strava_stub and ride:
        return Action("upload_ride", "replace Strava copy with Stages FIT + Myzone HR", s, act, ride)
    if act.has_hr:
        return Action("skip", f"{act.source or 'existing'} activity already has HR", s, act)
    if act.has_streams:
        return Action("add_hr", "activity has no HR; adding Myzone HR only", s, act)
    if act.is_manual:
        return Action(
            "add_hr_manual", "manual entry (e.g. Hevy) has no HR; adding Myzone HR", clip(s, act.start, act.end), act
        )
    return Action("skip", f"{act.source or 'existing'} activity has no data streams to add HR to", s, act)


def _myzone_only(s: HrSession, timetable, why: str = "only Myzone has this session") -> list[Action]:
    """Upload a session only Myzone has; split it per class when the timetable shows the belt
    stayed on across back-to-back classes. The Myzone title wins for naming when it fits."""
    if timetable is None:
        if not s.activity.strip():
            s.activity = "Myzone workout"
        return [Action("upload_hr_only", why, s)]
    from . import timetable as tt

    segs = tt.split(s.start, s.end, s.activity, timetable.classes_on(s.start.date()))
    if len(segs) == 1:
        c = segs[0][2]
        if c:
            part = tt.part_for(s.activity, c)
            if part:
                s.activity = part
            elif tt._is_generic(s.activity) and not c.estimated:
                s.activity = c.label
            if not s.activity_type:
                s.activity_type = c.class_type or c.name
        if not s.activity.strip():
            s.activity = "Myzone workout"
        note = f"; timetable: {c.label}{' (estimated)' if c and c.estimated else ''}" if c else ""
        return [Action("upload_hr_only", why + note, s)]
    out = []
    for start, end, c in segs:
        assert c is not None  # a split always has a class per segment
        piece = clip(s, start, end)
        piece.activity = tt.part_for(s.activity, c) or c.label
        piece.activity_type = c.class_type or c.name
        est = " (estimated timetable)" if c.estimated else ""
        out.append(Action("upload_hr_only", f"{why}; split by timetable into {len(segs)} classes{est}", piece))
    return out


def gaps(start: datetime, end: datetime, covered: list[tuple[datetime, datetime]]):
    """Parts of [start, end) outside every covered window."""
    out, cur = [], start
    for a, b in sorted(covered):
        if a > cur:
            out.append((cur, min(a, end)))
        cur = max(cur, b)
    if cur < end:
        out.append((cur, end))
    return [(a, b) for a, b in out if b > a]


# intervals.icu types that count as the same kind of workout when matching title parts
_KIND = {
    "VirtualRide": "Ride",
    "GravelRide": "Ride",
    "MountainBikeRide": "Ride",
    "VirtualRun": "Run",
    "TrailRun": "Run",
    "VirtualRow": "Rowing",
    "OpenWaterSwim": "Swim",
}


def _kind(icu_type: str | None) -> str | None:
    if not icu_type or icu_type in ("Workout", "Other"):
        return None
    return _KIND.get(icu_type, icu_type)


def _part_kind(part: str) -> str | None:
    from .fitwriter import icu_type, sport_for

    return _kind(icu_type(*sport_for(part)))


def _leftover_parts(title: str, acts: list[Activity], rides: int = 0) -> list[str]:
    """Title parts not accounted for by the matched activities. A part is accounted for when it
    shares a word with an activity's name, or is the same kind of workout as one (a "Southsea
    Parkrun" part and a Coros run; a "Wattbike ..." part and a TrainerRoad ride)."""
    from . import timetable as tt

    parts = tt.title_parts(title)
    pool = [(tt._words(a.name or ""), _kind(a.type)) for a in acts] + [(set(), "Ride")] * rides
    rest = []
    for p in parts:
        words, kind = tt._words(p), _part_kind(p)
        hit = next((i for i, (w, k) in enumerate(pool) if (words & w) or (kind and kind == k)), None)
        if hit is None:
            rest.append(p)
        else:
            pool.pop(hit)  # each activity accounts for one part
    return rest


def _hr_stats(hr: list[tuple[int, int]]) -> tuple[int, float]:
    """(median bpm, sample spacing in s)."""
    from .fitwriter import _spacing

    vals = sorted(b for _, b in hr)
    return (vals[len(vals) // 2] if vals else 0), _spacing(hr)


def looks_like_workout(part: HrSession, reference: list[int], z2: int | None = None) -> tuple[bool, str]:
    """Is this stretch of belt-on time a workout, or arriving early, standing around or
    travelling between activities? A workout keeps the HR in Phil's intervals.icu Z2 or above
    (z2 = the bottom of Z2) for at least MIN_GAP_MINUTES. Without zones, 80% of the median HR
    of the matched activities (never below 100 bpm) stands in for Z2."""
    if z2:
        threshold, basis = z2, "Z2"
    else:
        ref = sorted(reference)
        threshold, basis = max(100, round(0.8 * (ref[len(ref) // 2] if ref else 0))), "fallback"
    median, step = _hr_stats(part.hr)
    minutes_up = sum(1 for _, b in part.hr if b >= threshold) * step / 60
    stats = f"median HR {median}, {minutes_up:.0f} of {part.duration_s // 60} min at {threshold}+ bpm ({basis})"
    return minutes_up >= MIN_GAP_MINUTES, stats


def plan(
    sessions: list[HrSession],
    rides: list[RideFile],
    activities: list[Activity],
    timetable=None,
    z2: int | None = None,
) -> list[Action]:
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
        # Belt left on before/after/between the matched activities: those minutes are another
        # class or workout nobody else recorded, so they become their own HR-only workouts.
        covered = [(i.start, i.end) for i in [*acts, *sess_rides]]
        rest = _leftover_parts(s.activity, acts, len(sess_rides))
        reference = [b for w0, w1 in covered for _, b in clip(s, w0, w1).hr]
        for a, b in gaps(s.start, s.end, covered):
            if (b - a).total_seconds() < MIN_GAP_MINUTES * 60:
                continue
            part = clip(s, a, b)
            if len(part.hr) < MIN_GAP_SAMPLES:
                continue
            if rest:
                # The title names something besides the matched activities: that's this gap.
                part.activity = ", ".join(rest)
                actions.extend(_myzone_only(part, timetable, "Myzone time outside the matched activities"))
                continue
            # Every part of the title is already an activity, so this is probably arriving
            # early, waiting or travelling between them. Only keep it if the HR says workout.
            ok, stats = looks_like_workout(part, reference, z2)
            if not ok:
                part.activity = f"{s.activity} (between activities)"
                actions.append(Action("skip", f"belt-on time outside the activities, not a workout: {stats}", part))
                continue
            part.activity = ""
            actions.extend(_myzone_only(part, timetable, f"unnamed Myzone time that looks like a workout: {stats}"))

    for r in rides:
        if r.source_id in used_rides:
            continue
        act = best_match(r.start, r.end, activities)
        if act and not act.is_strava_stub:
            continue  # already in intervals.icu; nothing to add without Myzone HR
        actions.append(Action("upload_ride", "Stages ride with no Myzone session", None, act, r))
    return actions
