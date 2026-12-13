"""Decide what to do with each Myzone session and Stages ride. Pure logic, no I/O.

Rules agreed with Phil:
- Coros wins. Any activity that already has heart rate is left alone.
- Myzone heart rate is only ever added where an activity has none; power, cadence and
  everything else is never overwritten.
- Manual entries (e.g. Hevy strength sessions) without HR get Myzone HR too.
- Nothing of Phil's is ever deleted: extra data is uploaded onto the existing activity, which keeps
  its id, name, description, RPE, gear and comments.
- Stages Cloud's FIT is the primary source for cycle classes; a Strava copy is replaced by it.
- A session only Myzone has is created in intervals.icu (with the Stages ride data if
  Stages has a ride at that time).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .fitwriter import tags_for
from .model import Activity, HrSession, RideFile

MIN_OVERLAP = 0.5  # share of the shorter of the two that must overlap to count as a match
UK = ZoneInfo("Europe/London")
CLASS_MIN = timedelta(minutes=20)  # shortest gap a named timetable class can be placed in
CHANGEOVER = timedelta(minutes=20)  # gap between classes treated as moving rooms
TRIM_MINUTES = 30  # belt-on time beyond a named class before the extra is dropped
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
    kind: str  # add_hr | add_hr_manual | upload_ride | upload_hr_only | add_tag | skip
    reason: str
    session: HrSession | None = None
    activity: Activity | None = None
    ride: RideFile | None = None
    created_id: str | None = None
    origin: HrSession | None = None  # the whole Myzone session this decision came from
    tags: list[str] = field(
        default_factory=list
    )  # for add_tag  # set by sync.apply when a new intervals.icu activity is made

    def changes(self) -> str:
        """What the name and type end up as in intervals.icu."""
        from .fitwriter import icu_label, sport_for_session

        if self.kind == "skip":
            return ""
        if self.kind == "upload_hr_only":
            assert self.session is not None
            tags = tags_for(self.session.activity)
            extra = f", tags {', '.join(tags)}" if tags else ""
            return f'new: name "{self.session.activity}", type {icu_label(*sport_for_session(self.session))}{extra}'
        a = self.activity
        if self.kind == "add_tag" and a:
            return f'tags {", ".join(self.tags)} added; name "{a.name or "?"}" and type {a.type or "?"} unchanged'

        if a:
            return f'name "{a.name or "?"}" and type {a.type or "?"} unchanged'
        return "new: Stages ride, name and type from the Stages FIT"

    @property
    def span(self) -> tuple[datetime, datetime]:
        """The time this decision is about: the existing activity's, else the (part of the)
        Myzone session or Stages ride being uploaded."""
        item: Activity | HrSession | RideFile | None
        if self.activity is not None and self.kind in ("add_hr", "add_hr_manual", "add_tag", "skip"):
            item = self.activity
        else:
            item = self.ride if self.kind == "upload_ride" and self.ride else (self.session or self.ride)
        assert item is not None
        return _aware(item.start), _aware(item.end)

    def describe(self) -> str:
        uk = ZoneInfo("Europe/London")
        a, b = self.span
        when = f"{a.astimezone(uk):%a %d %b %H:%M}-{b.astimezone(uk):%H:%M}"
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
        if c and c.minutes and tt._words(s.activity) & tt._words(c.name):
            # The belt stayed on well past the class it names (1 Feb: 2 hours for a 1-hour
            # BodyPump): keep the class, give or take a few minutes, and drop the standing around.
            pad = timedelta(minutes=5)
            a, b = max(s.start, c.start - pad), min(s.end, c.end + pad)
            if (
                (s.end - s.start) - (b - a) >= timedelta(minutes=TRIM_MINUTES)
                and b - a >= c.end - c.start - pad
                and not _active_outside(s, a, b)
            ):
                kept = clip(s, a, b)
                kept.activity, kept.activity_type = s.activity, s.activity_type
                return [
                    Action("upload_hr_only", why + note + f"; trimmed from {s.duration_s // 60} min to the class", kept)
                ]
        return [Action("upload_hr_only", why + note, s)]
    out = []
    parts = tt.title_parts(s.activity)
    used: set[str] = set()
    for start, end, c in segs:
        assert c is not None  # a split always has a class per segment
        piece = clip(s, start, end)
        name = tt.part_for(s.activity, c) or c.label
        piece.activity_type = c.class_type or c.name
        if name in used:
            # Each title part is one class (7 Jul: the 19:30 slot is Yoga, not a second Blaze).
            spare = next((p for p in parts if p not in used and _recognised(p, [])), None)
            if spare:
                name, piece.activity_type = spare, None
        used.add(name)
        piece.activity = name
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


# A ride is never a run: a lone title part only pairs with a lone activity when they could be
# the same thing (8 Dec: "Rhythm (Chania)" is not the 9-minute treadmill run after it). Other
# kinds may pair, since the watch's sport is sometimes picked wrongly (Rhythm as Badminton).
_DISTINCT = {"Ride", "Run", "Swim", "Rowing", "Walk"}


def _compatible(a: str | None, b: str | None) -> bool:
    return a == b or not (a in _DISTINCT and b in _DISTINCT)


def _part_kind(part: str) -> str | None:
    from .fitwriter import icu_type, sport_for

    return _kind(icu_type(*sport_for(part)))


def _title_layout(
    title: str, acts: list[Activity], rides: list[RideFile] | None = None, belt_on: datetime | None = None
):
    """Split the Myzone title into parts and match parts to the matched activities. A part is
    accounted for when it shares a word with an activity's name, or is the same kind of workout
    (a "Southsea Parkrun" part and a Coros run; a "Wattbike ..." part and a TrainerRoad ride).
    Returns (parts, {part index: (start, end)}, {part index: intervals.icu activity})."""
    from . import timetable as tt

    parts = tt.title_parts(title)
    pool: list[tuple[set[str], str | None, datetime, datetime, Activity | None]] = [
        (tt._words(a.name or ""), _kind(a.type), a.start, a.end, a) for a in acts
    ] + [(set(), "Ride", r.start, r.end, None) for r in rides or []]
    matched: dict[int, tuple[datetime, datetime]] = {}
    owners: dict[int, Activity] = {}
    for i, p in enumerate(parts):
        words, kind = tt._words(p), _part_kind(p)
        hit = next((j for j, (w, k, *_) in enumerate(pool) if (words & w) or (kind and kind == k)), None)
        if hit is not None:
            _, _, a, b, obj = pool.pop(hit)  # each activity accounts for one part
            matched[i] = (a, b)
            if obj is not None:
                owners[i] = obj
    free = [i for i in range(len(parts)) if i not in matched]
    if len(free) == 1 and len(pool) == 1 and _compatible(_part_kind(parts[free[0]]), pool[0][1]):
        # One part and one activity left over: they must be the same thing.
        _, _, a, b, obj = pool.pop()
        matched[free[0]] = (a, b)
        if obj is not None:
            owners[free[0]] = obj
    free = [i for i in range(len(parts)) if i not in matched]
    first = min(pool, key=lambda x: x[2]) if pool else None
    # The belt went on just before an unnamed watch recording ("Afternoon Workout"): that
    # recording is the first thing in the title (1 Apr: Blaze; 30 Jan: Spirit).
    if (
        belt_on is not None
        and free
        and first is not None
        and first[1] is None
        and first[4] is not None
        and _aware(first[2]) - _aware(belt_on) < CLASS_MIN
        and (not matched or (free[0] < min(matched) and min(a for a, _ in matched.values()) > first[2]))
    ):
        pool.remove(first)
        matched[free[0]] = (first[2], first[3])
        owners[free[0]] = first[4]
    return parts, matched, owners


def _leftover_parts(title: str, acts: list[Activity], rides: int = 0) -> list[str]:
    """Title parts not accounted for by the matched activities."""
    fake = [RideFile("r", datetime.min.replace(tzinfo=UTC), 0) for _ in range(rides)]
    parts, matched, _ = _title_layout(title, acts, fake)
    return [p for i, p in enumerate(parts) if i not in matched]


def _secs(a0: datetime, a1: datetime, b0: datetime, b1: datetime) -> float:
    return max(0.0, (min(a1, b1) - max(a0, b0)).total_seconds())


def _assign_parts(
    s: HrSession,
    spans: list[tuple[datetime, datetime]],
    parts: list[str],
    matched: dict[int, tuple[datetime, datetime]],
    classes: list,
    reference: list[int],
    z2: int | None,
) -> dict[int, list[int]]:
    """Which unmatched title parts belong to which belt-on gap ({gap index: [part index]}).

    1. A part that names a class on the timetable goes to the gap that class falls in (4 Apr:
       Rhythm and Yoga are after the 09:55 Coros workout, not squeezed in before it). If the
       class falls on a matched activity instead, that activity is the class.
    2. Other parts keep the title's order around the matched activities and the parts placed by
       the timetable, and prefer a gap nothing else has taken that looks like a workout, then
       any free gap, then the longest gap (two classes in one gap are split later).
    Parts that are only comments ("Salted Crisps") never name a gap."""
    from . import timetable as tt

    free = [i for i in range(len(parts)) if i not in matched and _recognised(parts[i], classes)]
    where: dict[int, int] = {}
    placed: dict[int, tuple[datetime, datetime]] = dict(matched)
    for i in free:
        live = "(" in parts[i]  # "Blaze (Sam)" names an instructor: not the on-screen class
        cands = [
            c
            for c in classes
            if tt.title_score(parts[i], c) > 0
            and _secs(c.start, c.end, s.start, s.end) > 0
            and not (live and not c.label.endswith(")"))
        ]
        if not cands:
            continue
        c = max(cands, key=lambda c: (tt.title_score(parts[i], c), _secs(c.start, c.end, s.start, s.end)))
        inside = [_secs(c.start, c.end, a, b) for a, b in spans]
        best = max(range(len(spans)), key=lambda g: inside[g]) if spans else None
        if best is not None and inside[best] >= c.minutes * 60 / 3:
            where[i] = best
            placed[i] = (c.start, c.end)
        elif c.minutes and _secs(c.start, c.end, s.start, s.end) - sum(inside) >= c.minutes * 60 / 2:
            placed[i] = (c.start, c.end)  # the class is (mostly) one of the matched activities
    slack = timedelta(minutes=2)
    lively = {
        g
        for g, (a, b) in enumerate(spans)
        if len(clip(s, a, b).hr) and looks_like_workout(clip(s, a, b), reference, z2)[0]
    }
    last = -1
    for i in free:
        if i in placed:
            continue
        lo = max((e for j, (_, e) in placed.items() if j < i), default=None)
        hi = min((st for j, (st, _) in placed.items() if j > i), default=None)
        if lo is not None and hi is not None and lo > hi + slack:
            cands = list(range(len(spans)))  # title not in time order: any gap will do
        else:
            # none fits: it happened before the belt went on or after it came off
            far = s.start - timedelta(days=1), s.end + timedelta(days=1)
            win = (lo or far[0], hi or far[1])
            cands = [g for g, (a, b) in enumerate(spans) if _secs(a, b, *win) >= MIN_GAP_MINUTES * 60]
        if any(tt._words(parts[i]) & tt._words(c.name) for c in classes):
            # a timetable class (Blaze, Pilates...) doesn't fit in a few spare minutes
            cands = [g for g in cands if spans[g][1] - spans[g][0] >= CLASS_MIN]
        cands = [g for g in cands if g >= last] or cands
        if not cands:
            continue
        taken = set(where.values())
        open_ = [g for g in cands if g not in taken]
        g = min([g for g in open_ if g in lively] or open_ or [max(cands, key=lambda g: spans[g][1] - spans[g][0])])
        where[i] = last = g
    out: dict[int, list[int]] = {}
    for i in sorted(where):
        out.setdefault(where[i], []).append(i)
    return out


def _hr_dip(s: HrSession, lo: datetime, hi: datetime) -> datetime:
    """Lowest 3-minute average HR between lo and hi: the likely changeover between two workouts."""
    base = s.start
    pts = [(base + timedelta(seconds=t), b) for t, b in s.hr if lo <= base + timedelta(seconds=t) <= hi]
    if len(pts) < 3:
        return lo + (hi - lo) / 2
    best = min(range(1, len(pts) - 1), key=lambda i: sum(b for _, b in pts[i - 1 : i + 2]))
    return pts[best][0]


def _split_by_parts(s: HrSession, names: list[str], timetable) -> list[Action]:
    """One workout per title part, in title order. Changeovers come from a timetable class that
    the part names (estimated ones too, since the title names it), else from a dip in HR."""
    from . import timetable as tt

    classes = timetable.classes_on(s.start.date()) if timetable else []
    margin = timedelta(minutes=MIN_GAP_MINUTES)
    found: list = [None] * len(names)
    for i, name in enumerate(names):
        cands = [c for c in classes if tt.title_score(name, c) > 0 and s.start - margin <= c.start < s.end]
        if cands:
            found[i] = max(cands, key=lambda c: tt.title_score(name, c))
    bounds: list[datetime | None] = [None] * (len(names) - 1)
    for i in range(1, len(names)):
        c = found[i]
        if not c:
            continue
        start = c.start
        if i == len(names) - 1 and c.estimated and c.end > s.end + margin:
            # The last class can't run past the belt coming off; a class guessed from another
            # week ends when the belt does (30 Jan: Sound Bath at 19:00, not December's 19:25).
            start = s.end - (c.end - c.start)
        if s.start + margin <= start <= s.end - margin:
            bounds[i - 1] = start
    for i, bd in enumerate(bounds):
        if bd is None:
            before = bounds[i - 1] if i else None
            prev: datetime = before if before is not None else s.start + margin
            if found[i] is not None:
                prev = max(prev, found[i].start + margin)  # not before the class has begun
            nxt: datetime = next((x for x in bounds[i + 1 :] if x is not None), s.end - margin)
            bounds[i] = _hr_dip(s, prev, nxt) if prev < nxt else prev + (nxt - prev) / 2
    first = s.start
    c0 = found[0]
    end0 = next((x for x in bounds if x is not None), s.end)
    if c0 is not None and s.start < c0.start <= s.start + CHANGEOVER and c0.start <= end0 - margin:
        first = c0.start  # the minutes before the first class are the changeover from the last one
    edges = [first, *[bd for bd in bounds if bd is not None], s.end]
    out = []
    if first > s.start:
        lead = clip(s, s.start, first)
        lead.activity = f"{s.activity} (changeover)"
        out.append(
            Action(
                "skip",
                f"changeover before {names[0]!r} starts at {first.astimezone(ZoneInfo('Europe/London')):%H:%M}",
                lead,
            )
        )
    for i, name in enumerate(names):
        seg = clip(s, edges[i], edges[i + 1])
        seg.activity = name
        if seg.duration_s < MIN_GAP_MINUTES * 60:
            out.append(Action("skip", f"only {seg.duration_s // 60} min for {name!r}; too short to be a workout", seg))
            continue
        c = found[i]
        seg.activity_type = (c.class_type or c.name) if c else None
        how = f"timetable: {c.label}{' (estimated)' if c.estimated else ''}" if c else "changeover at HR dip"
        out.append(
            Action(
                "upload_hr_only",
                f"Myzone time outside the matched activities; part {i + 1} of {len(names)} of the title ({how})",
                seg,
            )
        )
    return out


def _hr_stats(hr: list[tuple[int, int]]) -> tuple[int, float]:
    """(median bpm, sample spacing in s)."""
    from .fitwriter import _spacing

    vals = sorted(b for _, b in hr)
    return (vals[len(vals) // 2] if vals else 0), _spacing(hr)


def looks_like_workout(
    part: HrSession, reference: list[int], z2: int | None = None
) -> tuple[bool, str, tuple[datetime, datetime] | None]:
    """Is this stretch of belt-on time a workout, or arriving early, standing around or
    travelling between activities? A workout holds the HR in Phil's intervals.icu Z2 or above
    (z2 = the bottom of Z2) for MIN_GAP_MINUTES in one go (a single dipping sample is allowed).
    Without zones, 80% of the median HR of the matched activities (never below 100 bpm) stands
    in for Z2. Returns (is a workout, figures for the log, the active stretch to keep)."""
    if z2:
        threshold, basis = z2, "Z2"
    else:
        ref = sorted(reference)
        threshold, basis = max(100, round(0.8 * (ref[len(ref) // 2] if ref else 0))), "fallback"
    median, step = _hr_stats(part.hr)
    best: tuple[int, int] | None = None  # (first, last) sample index of the longest run
    first = last = None
    for i, (_, bpm) in enumerate(part.hr):
        up = bpm >= threshold
        dip_ok = not up and first is not None and i + 1 < len(part.hr) and part.hr[i + 1][1] >= threshold
        if up or dip_ok:
            first = i if first is None else first
            last = i
            if best is None or (last - first) > (best[1] - best[0]):
                best = (first, last)
        else:
            first = last = None
    run_min = ((best[1] - best[0] + 1) * step / 60) if best else 0.0
    stats = (
        f"median HR {median}, longest stretch {run_min:.0f} of {part.duration_s // 60} min "
        f"at {threshold}+ bpm ({basis})"
    )
    if not best or run_min < MIN_GAP_MINUTES:
        return False, stats, None
    pad = timedelta(minutes=1)
    a = max(part.start, part.start + timedelta(seconds=part.hr[best[0]][0]) - pad)
    b = min(part.end, part.start + timedelta(seconds=part.hr[best[1]][0] + step) + pad)
    return True, stats, (a, b)


WARMUP_MINUTES = 15


def _next_to(active: tuple[datetime, datetime], covered: list[tuple[datetime, datetime]]) -> str | None:
    """'before' when a short active stretch runs straight into a matched activity: the warm-up
    before the watch was started."""
    a, b = active
    if (b - a).total_seconds() >= WARMUP_MINUTES * 60:
        return None
    near = timedelta(minutes=2)
    if any(abs(b - c0) <= near for c0, _ in covered):
        return "before"
    return None  # straight after one is often a short workout of its own (a 2K row)


IDLE_MINUTES = 30
IDLE_BPM = 90


def _idle(s: HrSession) -> bool:
    """A short Myzone session with a default title ("Workout") and HR near resting: the belt
    was on, but Phil wasn't exercising (30 Jan 19:55: 12 minutes at 56 bpm)."""
    from . import timetable as tt

    if not s.hr or s.duration_s >= IDLE_MINUTES * 60 or not tt._is_generic(s.activity):
        return False
    return sum(b for _, b in s.hr) / len(s.hr) < IDLE_BPM


def _active_outside(s: HrSession, a: datetime, b: datetime) -> bool:
    """Is there real effort in the session outside [a, b)? Then a class time guessed from another
    week is not trusted to trim it (26 Mar: BodyPump at a different time from December's)."""
    inside = sorted(bpm for _, bpm in clip(s, a, b).hr)
    for lo, hi in ((s.start, a), (b, s.end)):
        if (hi - lo).total_seconds() >= MIN_GAP_MINUTES * 60:
            piece = clip(s, lo, hi)
            if piece.hr and looks_like_workout(piece, inside)[0]:
                return True
    return False


def _carve_classes(
    s: HrSession, parts: list[str], matched: dict, owners: dict, classes: list, actions: list[Action]
) -> list[Action]:
    """A Hevy entry left running across a class (14 Jan: "Weights ..., Yoga (Sarah)" with one
    95-minute Hevy entry): a title part naming a timetable class that sits inside the manual
    entry's time becomes its own workout, and the manual entry only gets the HR around it."""
    from . import timetable as tt

    out: list[Action] = []
    manual = [a for i, a in owners.items() if a.is_manual]
    for i, p in enumerate(parts):
        if i in matched or not manual:
            continue
        live = "(" in p
        named = [c for c in classes if tt._words(p) & tt._words(c.name) and not (live and not c.label.endswith(")"))]
        for c in named:
            act = next((m for m in manual if _secs(c.start, c.end, _aware(m.start), _aware(m.end)) > 0), None)
            if act is None:
                continue
            w0 = max(c.start, _aware(act.start), s.start)
            w1 = min(c.end, _aware(act.end), s.end)
            if w1 - w0 < max(CLASS_MIN, (c.end - c.start) / 2):
                continue
            piece = clip(s, w0, w1)
            piece.activity = p
            out.append(
                Action("upload_hr_only", f"class inside the time of manual entry {act.id}; timetable: {c.label}", piece)
            )
            matched[i] = (w0, w1)
            # the manual entry keeps the HR on the longer side of the class
            before, after = (_aware(act.start), w0), (w1, _aware(act.end))
            keep = max(before, after, key=lambda w: w[1] - w[0])
            for x in actions:
                if x.kind == "add_hr_manual" and x.activity is act:
                    x.session = clip(s, *keep)
                    x.reason += (
                        f"; HR {keep[0].astimezone(UK):%H:%M}-{keep[1].astimezone(UK):%H:%M} only ({p} is separate)"
                    )
            break
    return out


def _recognised(name: str, classes: list) -> bool:
    """Does a title part name a workout (a sport keyword or a class on the timetable), rather
    than being a comment like "Salted Crisps" or a name like "Rick"?"""
    from . import timetable as tt
    from .fitwriter import sport_for

    if sport_for(name) != sport_for(""):
        return True
    return any(tt.title_score(name, c) > 0 for c in classes)


def localise(sessions: list[HrSession], activities: list[Activity], home: str = "Europe/London") -> list[HrSession]:
    """Myzone gives wall-clock times in whatever zone the phone was in, but they are read as UK
    time. On a day abroad (every intervals.icu activity that day was recorded at one other UTC
    offset, or the days either side were) re-read the session at that offset (Venice, 25 Oct:
    otherwise the marathon's last hour looks like an extra workout)."""
    from dataclasses import replace
    from datetime import timezone
    from zoneinfo import ZoneInfo

    uk = ZoneInfo(home)
    days: dict = {}
    for a in activities:
        start = _aware(a.start)
        off = a.utc_offset
        if a.timezone:
            try:
                off = start.astimezone(ZoneInfo(a.timezone)).utcoffset()
            except Exception:
                pass
        home_off = start.astimezone(uk).utcoffset() or timedelta(0)
        if off is None:
            off = home_off
        away = off != home_off
        day = (start.astimezone(UTC) + off).date()
        days.setdefault(day, set()).add(off if away else None)

    def offset(day) -> timedelta | None:
        z = days.get(day)
        if z is None:
            before, after = days.get(day - timedelta(days=1)), days.get(day + timedelta(days=1))
            z = before if before and before == after else None
        return next(iter(z)) if z and len(z) == 1 and None not in z else None

    out = []
    for s in sessions:
        off = offset(s.start.date())
        out.append(replace(s, start=s.start.replace(tzinfo=timezone(off))) if off is not None else s)
    return out


def plan(
    sessions: list[HrSession],
    rides: list[RideFile],
    activities: list[Activity],
    timetable=None,
    z2: int | None = None,
) -> list[Action]:
    actions: list[Action] = []
    used_rides: set[str] = set()
    sessions = localise(sessions, activities)

    for s in sorted(sessions, key=lambda x: x.start):
        acts = matches(s.start, s.end, activities)
        free_rides = [r for r in rides if r.source_id not in used_rides]
        sess_rides = matches(s.start, s.end, free_rides)
        if not acts and not sess_rides:
            if not s.hr:
                actions.append(Action("skip", "Myzone session has no HR samples", s))
            elif _idle(s):
                avg = round(sum(b for _, b in s.hr) / len(s.hr))
                actions.append(
                    Action(
                        "skip",
                        f"untitled, under {IDLE_MINUTES} min with average HR {avg} (below {IDLE_BPM}): "
                        "belt on, not a workout",
                        s,
                    )
                )
            else:
                actions.extend(_myzone_only(s, timetable))
            continue
        lone_rides: list[RideFile] = []  # Stages rides that are not already an intervals.icu activity
        for act in sorted(acts, key=lambda a: a.start):
            ride = best_match(act.start, act.end, [r for r in sess_rides if r.source_id not in used_rides])
            if ride:
                used_rides.add(ride.source_id)
            actions.append(_for_activity(s, act, ride))
        for ride in sess_rides:
            if ride.source_id not in used_rides:
                used_rides.add(ride.source_id)
                lone_rides.append(ride)
                actions.append(Action("upload_ride", "not in intervals.icu; Stages FIT + Myzone HR", s, None, ride))
        # Belt left on before/after/between the matched activities: those minutes are another
        # class or workout nobody else recorded, so they become their own HR-only workouts.
        covered = [(i.start, i.end) for i in [*acts, *sess_rides]]
        # A Stages ride that is the same class as an intervals.icu activity must not count twice,
        # or it soaks up a title part (2 Jan: the Cyclone ride took "Pilates (Louise)").
        parts, matched, owners = _title_layout(s.activity, acts, lone_rides, s.start)
        # Tags from Phil's own title words (e.g. Hyrox) go onto the activity that part matched;
        # its name and type stay as they are.
        for i, act in owners.items():
            new_tags = [tg for tg in tags_for(parts[i]) if tg not in act.tags]
            if new_tags:
                actions.append(Action("add_tag", f"Myzone title says {parts[i]!r}", s, act, tags=new_tags))
        classes = timetable.classes_on(s.start.date()) if timetable else []
        actions.extend(_carve_classes(s, parts, matched, owners, classes, actions))
        reference = [b for w0, w1 in covered for _, b in clip(s, w0, w1).hr]
        spans = [
            (a, b)
            for a, b in gaps(s.start, s.end, covered)
            if (b - a).total_seconds() >= MIN_GAP_MINUTES * 60 and len(clip(s, a, b).hr) >= MIN_GAP_SAMPLES
        ]
        named = _assign_parts(s, spans, parts, matched, classes, reference, z2)
        for g, (a, b) in enumerate(spans):
            part = clip(s, a, b)
            names = [parts[i] for i in named.get(g, [])]
            if names:
                # The title names another workout besides the matched activities: that's this
                # gap, one workout per part, in the order they're written.
                if len(names) == 1:
                    part.activity = names[0]
                    actions.extend(_myzone_only(part, timetable, "Myzone time outside the matched activities"))
                else:
                    actions.extend(_split_by_parts(part, names, timetable))
                continue
            # Nothing left in the title names a workout (only comments, if anything), so this is
            # probably arriving early, waiting or travelling. Only keep it if the HR says workout.
            ok, stats, active = looks_like_workout(part, reference, z2)
            if not ok or active is None:
                part.activity = f"{s.activity} (between activities)"
                actions.append(Action("skip", f"belt-on time outside the activities, not a workout: {stats}", part))
                continue
            beside = _next_to(active, covered)
            if beside:
                # 6 Oct: the 9 minutes before the watch was started are the class's warm-up.
                part.activity = f"{s.activity} (warm-up {beside} a matched activity)"
                actions.append(Action("skip", f"belt-on time just {beside} a matched activity: {stats}", part))
                continue
            kept = clip(s, *active)
            kept.activity = ""
            actions.extend(_myzone_only(kept, timetable, f"unnamed Myzone time that looks like a workout: {stats}"))

    for r in rides:
        if r.source_id in used_rides:
            continue
        act = best_match(r.start, r.end, activities)
        if act and not act.is_strava_stub:
            continue  # already in intervals.icu; nothing to add without Myzone HR
        actions.append(Action("upload_ride", "Stages ride with no Myzone session", None, act, r))
    by_id = {s.source_id: s for s in sessions}
    for a in actions:
        if a.session is not None:
            a.origin = by_id.get(a.session.source_id.split("@")[0])
    # Keep each Myzone session's decisions together, in start-time order within it.
    group: dict[int, int] = {}
    for a in actions:
        group.setdefault(id(a.origin), len(group))
    actions.sort(key=lambda a: (group[id(a.origin)], a.span[0]))
    return actions
