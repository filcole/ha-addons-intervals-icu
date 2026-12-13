"""One sync pass: gather Myzone sessions, Stages rides and intervals.icu activities,
plan with merge.plan(), then apply (or, in dry run, only log) each action."""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import requests

from . import fitwriter, merge, myzone, stages
from .config import Config
from .intervals import Intervals
from .merge import Action
from .model import Activity, HrSession, RideFile
from .state import State

log = logging.getLogger(__name__)
# Wait this long after a session ends before acting, so Coros/Strava uploads have arrived first
SETTLE = timedelta(hours=3)
# Phil may (re)name a Myzone session for up to this long afterwards. Sessions still carrying
# Myzone's generic default title wait this long; workouts already created follow a rename.
RENAME_WINDOW = timedelta(hours=48)


def _span(t: timedelta) -> str:
    m = int(t.total_seconds() // 60)
    return f"{m // 60} h" if m and m % 60 == 0 else f"{m} min"


def _key(a: Action) -> str:
    if a.kind == "add_tag" and a.activity:
        return f"tag:{a.activity.id}:{','.join(a.tags)}"
    target = a.activity.id if a.activity else (f"stages-{a.ride.source_id}" if a.ride else "new")
    if a.session:
        return f"myzone:{a.session.source_id}:{target}"
    assert a.ride is not None
    return f"stages:{a.ride.source_id}"


def add_hr(icu: Intervals, a: Action) -> str:
    """Activity with data but no HR (e.g. a Stages FIT): rebuild its original file with
    Myzone HR added and upload it onto the same activity. Nothing is deleted."""
    assert a.activity is not None
    merged = fitwriter.ride_with_hr(icu.original_file(a.activity.id), a.session)
    icu.replace_file(a.activity.id, f"{a.activity.id}-hr.fit", merged)
    _keep_name_type(icu, a.activity)
    return f"added HR to {a.activity.id}"


def _keep_name_type(icu: Intervals, act: Activity) -> None:
    """A new file can make intervals.icu re-detect the name/type; put the originals back."""
    icu.update(act.id, name=act.name, type=act.type)


def add_hr_manual(icu: Intervals, a: Action) -> str:
    """Manual entry (e.g. Hevy) with no HR. It has no file to upload onto (intervals.icu says
    "Activity has no original file to replace"), so the Myzone HR goes in as data streams on
    the same activity: it keeps its id, name, description, type and sets. Nothing is deleted."""
    act, s = a.activity, a.session
    assert act is not None and s is not None
    try:
        icu.put_streams(act.id, fitwriter.hr_streams(s, act.start, act.duration_s))
    except requests.HTTPError as e:
        code = e.response.status_code if e.response is not None else 0
        if code in (401, 402, 403):
            # Writing streams is an intervals.icu supporter feature: don't retry every hour.
            log.warning("intervals.icu would not take HR streams for %s (%s); left as it is", act.id, code)
            return f"not added: intervals.icu refused HR streams ({code})"
        raise
    _keep_name_type(icu, act)
    return f"added HR streams to manual entry {act.id}"


def upload_ride(icu: Intervals, ctx, a: Action) -> str:
    """Stages ride (+ Myzone HR if any). Onto the Strava copy if there is one, else new."""
    assert a.ride is not None
    fit = fitwriter.ride_with_hr(stages.download_fit(ctx, a.ride), a.session)
    name = f"stages-{a.ride.source_id}.fit"
    if a.activity:
        try:
            icu.replace_file(a.activity.id, name, fit)
            _keep_name_type(icu, a.activity)
            return f"replaced data on {a.activity.id} with Stages FIT"
        except requests.HTTPError:
            log.warning(
                "Could not upload onto %s; adding as a new activity instead (the old one is left for you to tidy up)",
                a.activity.id,
            )
    return f"uploaded {icu.upload(name, fit, external_id=f'stages-{a.ride.source_id}')}"


def apply(icu: Intervals, ctx, a: Action) -> str:
    if a.kind == "add_hr":
        return add_hr(icu, a)
    if a.kind == "add_hr_manual":
        return add_hr_manual(icu, a)
    if a.kind == "upload_hr_only":
        s = a.session
        assert s is not None
        fit = fitwriter.hr_only_fit(s)
        made = icu.upload(f"myzone-{s.source_id}.fit", fit, name=s.activity, external_id=f"myzone-{s.source_id}")
        new_id = made.get("id") or (made.get("activities") or [{}])[0].get("id")
        if new_id:
            icu.update(
                new_id,
                name=s.activity,
                tags=fitwriter.tags_for(s.activity),
                **fitwriter.icu_fields(*fitwriter.sport_for_session(s)),
            )
            a.created_id = str(new_id)
        return f"uploaded {new_id or made}"
    if a.kind == "upload_ride":
        return upload_ride(icu, ctx, a)
    if a.kind == "add_tag" and a.activity:
        icu.update(a.activity.id, tags=sorted({*a.activity.tags, *a.tags}))
        return f"tagged {a.activity.id} {', '.join(a.tags)}"
    return "skipped"


def session_header(s: HrSession) -> str:
    """The original Myzone session, as a heading for the decisions made about it."""
    from zoneinfo import ZoneInfo

    uk = ZoneInfo("Europe/London")
    a, b = s.start.astimezone(uk), s.end.astimezone(uk)
    bpm = [v for _, v in s.hr]
    hr = f"avg HR {round(sum(bpm) / len(bpm))}, max {max(bpm)}" if bpm else "no HR"
    kind = f" [{s.activity_type}]" if s.activity_type else ""
    return f'MYZONE {a:%a %d %b %H:%M}-{b:%H:%M} "{s.activity}"{kind}: {s.duration_s // 60} min, {hr}'


def _report_lines(cfg: Config, actions: list[Action], results: dict[int, str] | None = None) -> list[str]:
    """Each Myzone session as a heading, with what happens to it indented underneath."""
    lines: list[str] = []
    last = None
    for a in actions:
        if a.origin is not None and a.origin is not last:
            lines.append(session_header(a.origin))
        last = a.origin
        verb = "SKIP " if a.kind == "skip" else ("WOULD" if cfg.dry_run else "DONE ")
        line = f"{verb} {a.describe()}"
        if results and id(a) in results:
            line += f": {results[id(a)]}"
        lines.append(("    " if a.origin is not None else "") + line)
    return lines


def _write_report(cfg: Config, actions: list[Action], results: dict[int, str] | None = None) -> None:
    """Also save the plan as a text file (share/myzone_sync/last_run.txt), easy to read or send."""
    try:
        path = Path(cfg.share_dir) / "last_run.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "DRY RUN (nothing changed)" if cfg.dry_run else "LIVE"
        lines = [f"{datetime.now():%Y-%m-%d %H:%M} {mode}: {len(actions)} actions"]
        lines += _report_lines(cfg, actions, results)
        path.write_text("\n".join(lines) + "\n")
    except OSError as e:
        log.warning("Could not write the run report: %s", e)


MAX_TRIES = 3


def _base(key: str) -> str:
    """myzone:2026-12-10T17:58@1845:new -> 2026-12-10T17:58 (the Myzone session it came from)."""
    return key.split(":", 1)[1].rsplit(":", 1)[0].split("@")[0] if key.startswith("myzone:") else key


def _window(cfg: Config, state: State, today: date) -> tuple[date, bool]:
    """(oldest day to look at, whether this is the one-off backfill)."""
    try:
        start = date.fromisoformat(cfg.backfill_from.strip()) if cfg.backfill_from else None
    except ValueError:
        log.warning("backfill_from %r is not a YYYY-MM-DD date; using backfill_days", cfg.backfill_from)
        start = None
    start = start or today - timedelta(days=cfg.backfill_days)
    done = state.data.get("backfilled_from")
    if done and date.fromisoformat(done) <= start:
        oldest = max(start, today - timedelta(days=cfg.recheck_days))
        retry = state.data.get("retry_from")  # an older day whose changes failed last time
        if retry:
            oldest = max(start, min(oldest, date.fromisoformat(retry)))
        return oldest, False
    return start, True


def _myzone_sessions(cfg: Config, ctx, oldest: date, newest: date, problems: list | None = None) -> list[HrSession]:
    """Myzone sessions in month-sized requests, so a year's backfill is not one huge download."""
    out, day, failed = [], oldest, 0
    while day <= newest:
        end = min(newest, day + timedelta(days=30))
        try:
            out += myzone.fetch_sessions(ctx, day, end, cfg.myzone_email, cfg.myzone_password)
        except Exception as e:  # one bad month shouldn't lose the rest
            failed += 1
            if problems is not None:
                problems.append((day, end))
            log.warning("Myzone: could not read %s..%s (%s)", day, end, e)
        day = end + timedelta(days=1)
    if failed and not out:
        raise RuntimeError(f"Myzone: all {failed} downloads failed")
    unique: dict[str, HrSession] = {}
    for s in out:
        unique.setdefault(s.source_id, s)  # first of each source_id, in order
    return list(unique.values())


def _follow_rename(cfg: Config, icu: Intervals, state: State, a: Action, now: datetime) -> bool:
    """A workout this add-on created whose Myzone title changed within RENAME_WINDOW: update its
    name and type to match. Returns True if the action was handled here."""
    from .fitwriter import icu_fields, sport_for_session

    s = a.session
    assert s is not None
    done = state.data["done"].get(_key(a))
    if not done or not done.get("activity_id") or s.end < now - RENAME_WINDOW:
        return bool(done)
    fields = {"name": s.activity, **icu_fields(*sport_for_session(s))}
    if done.get("name") == fields["name"] and done.get("type") == fields["type"]:
        return True
    if cfg.dry_run:
        log.info("WOULD RENAME %s -> %s (Myzone title changed)", done["activity_id"], fields)
        return True
    try:
        icu.update(done["activity_id"], **fields)
        done.update(name=fields["name"], type=fields["type"])
        log.info("RENAMED %s -> %s (Myzone title changed)", done["activity_id"], fields)
    except Exception:
        log.exception("Could not rename %s", done["activity_id"])
    return True


def _id_order(activity_id: str) -> int | None:
    """intervals.icu numbers activities in the order they arrive ("i221928331"). Strava stubs
    carry Strava's own number instead, which can't be compared."""
    return int(activity_id[1:]) if activity_id[:1] == "i" and activity_id[1:].isdigit() else None


def _touched(icu: Intervals, aid: str, done: dict) -> str | None:
    """Why the add-on's own workout must be kept (someone has changed it), or None if it is
    exactly as the add-on left it. Anything that can't be checked counts as touched."""
    from .fitwriter import tags_for

    try:
        a = icu.activity(aid)
        comments = icu.messages(aid)
    except Exception as e:
        return f"could not check it ({e})"
    if done.get("name") and a.get("name") != done["name"]:
        return f'renamed to "{a.get("name")}"'
    if done.get("type") and a.get("type") != done["type"]:
        return f"type changed to {a.get('type')}"
    if a.get("icu_rpe") or a.get("session_rpe"):
        return "RPE added"
    if a.get("feel"):
        return "feel added"
    if (a.get("description") or "").strip():
        return "description added"
    ours = {*tags_for(done.get("name")), *(done.get("tags") or [])}
    extra = set(a.get("tags") or []) - ours
    if extra:
        return f"tags added ({', '.join(sorted(extra))})"
    if comments:
        return "comments added"
    return None


def replace_late_duplicates(
    cfg: Config, icu: Intervals, state: State, activities: list[Activity], now: datetime
) -> list[Activity]:
    """A workout this add-on uploaded (Myzone was all intervals.icu had then) that something
    else has since turned up for: a late Coros sync, a manual entry, Concept2, Hevy, Strava...

    Within RENAME_WINDOW of the session, if nobody has touched the add-on's workout it is
    deleted and its state entry dropped, so this run's plan treats the session as if the late
    activity had been there all along (Myzone HR goes onto it if it has none; Coros wins if it
    has). A touched workout is kept, and Home Assistant is told about the pair.
    Returns the activities still in intervals.icu."""
    from .notify import notify

    by_id = {a.id: a for a in activities}
    own = {
        v["activity_id"]: (k, v)
        for k, v in state.data["done"].items()
        if v.get("activity_id") and k.startswith("myzone:")
    }
    # Stages rides etc. the add-on uploaded itself are never a "late arrival"
    made = {m for v in state.data["done"].values() for m in re.findall(r"uploaded (i\d+)", str(v.get("result", "")))}
    gone: set[str] = set()
    for aid, (key, done) in own.items():
        mine = by_id.get(aid)
        order = _id_order(aid)
        if mine is None or order is None or mine.end < now - RENAME_WINDOW:
            continue
        if aid in state.data.get("kept_duplicates", {}):
            continue  # already reported to Home Assistant; it's Phil's call now
        late = [
            o
            for o in activities
            if o.id not in own
            and o.id not in made
            and o.id not in gone
            and (_id_order(o.id) or 0) > order  # arrived after the add-on's upload
            and merge.overlap_ratio(mine.start, mine.end, o.start, o.end) >= merge.MIN_OVERLAP
        ]
        if not late:
            continue
        what = ", ".join(f'{o.source or "?"} {o.id} "{o.name or ""}"' for o in late)
        why = _touched(icu, aid, done)
        if why:
            seen = state.data.setdefault("kept_duplicates", {})
            if aid not in seen:
                log.warning('KEEP  %s "%s" although %s arrived later: %s', aid, mine.name, what, why)
                if not cfg.dry_run:
                    notify(
                        "Myzone sync: possible duplicate",
                        f'"{mine.name}" ({mine.start:%a %d %b %H:%M}, {aid}) was uploaded from Myzone, then '
                        f"{what} arrived for the same time. It was kept because it was {why}. "
                        "Delete whichever you don't want in intervals.icu.",
                        f"myzone_dup_{aid}",
                    )
                    seen[aid] = {"late": [o.id for o in late], "why": why}
                    state.save()
            continue
        if cfg.dry_run:
            log.info('WOULD REPLACE %s "%s" (uploaded from Myzone) with later %s', aid, mine.name, what)
            continue
        try:
            icu.delete(aid)
        except Exception:
            log.exception("Could not delete %s; leaving both", aid)
            continue
        gone.add(aid)
        del state.data["done"][key]
        state.data.setdefault("replaced", {})[aid] = {"at": now.isoformat(), "late": [o.id for o in late]}
        state.save()
        log.info('REPLACED %s "%s" (uploaded from Myzone, untouched) with later %s', aid, mine.name, what)
    return [a for a in activities if a.id not in gone]


def run_once(
    cfg: Config,
    icu: Intervals,
    ctx,
    state: State,
    today: date | None = None,
    now: datetime | None = None,
    settle: timedelta = SETTLE,
) -> list[Action]:
    """One sync pass. settle: how long after a session ends before it is acted on (SETTLE for
    scheduled runs; an on-demand run from Home Assistant usually passes 0)."""
    from .timetable import _is_generic

    today = today or date.today()
    now = now or datetime.now(UTC)
    oldest, backfill = _window(cfg, state, today)
    log.info("%s from %s to %s", "Backfill" if backfill else "Checking", oldest, today)
    sessions, rides, ok = [], [], True
    try:
        problems: list = []
        sessions = _myzone_sessions(cfg, ctx, oldest, today, problems)
        if problems:
            ok = False  # retry the backfill next run for the months that failed
        if not sessions and (today - oldest).days > 14:
            ok = False  # weeks with nothing at all is a fetch problem, not a quiet spell
            log.warning("Myzone returned no sessions for %s..%s; the backfill will be retried", oldest, today)
    except Exception:
        ok = False
        log.exception("Could not read Myzone; carrying on without it")
    if cfg.stages_email:
        try:
            rides = stages.fetch_rides(ctx, oldest, today, cfg.stages_email, cfg.stages_password)
        except Exception:
            ok = False
            log.exception("Could not read Stages Cloud; carrying on without it")
    cutoff = now - settle
    # A session still called "Move"/"Workout" etc. may be named later: give it the full window.
    waiting: list[HrSession | RideFile] = [
        s for s in sessions if s.end > cutoff or (_is_generic(s.activity) and s.end > now - RENAME_WINDOW)
    ]
    waiting += [r for r in rides if r.end > cutoff]
    if waiting:
        log.info(
            "Leaving %d recent session(s) for a later run (%s settle; 48 h if still unnamed)",
            len(waiting),
            _span(settle),
        )
    sessions = [s for s in sessions if s not in waiting]
    rides = [r for r in rides if r.end <= cutoff]
    activities = icu.activities(oldest - timedelta(days=1), today + timedelta(days=1))
    activities = replace_late_duplicates(cfg, icu, state, activities, now)
    log.info(
        "Found %d Myzone sessions, %d Stages rides, %d intervals.icu activities since %s",
        len(sessions),
        len(rides),
        len(activities),
        oldest,
    )

    tt = None
    if cfg.club_id:
        from .timetable import Timetable

        tt = Timetable.load(Path(cfg.data_dir) / "timetable.json", cfg.club_id)
    uploaded = {_base(k) for k, v in state.data["done"].items() if k.endswith(":new") and v.get("result") != "skipped"}
    actions = []
    z2 = None
    try:
        z2 = icu.z2_floor()
        log.info("HR Z2 starts at %s bpm (intervals.icu zones)", z2)
    except Exception as e:
        log.warning("Could not read HR zones from intervals.icu (%s); using a fallback threshold", e)
    for a in merge.plan(sessions, rides, activities, tt, z2):
        if a.kind == "upload_hr_only" and _follow_rename(cfg, icu, state, a, now):
            continue
        if state.is_done(_key(a)):
            continue
        if a.kind == "upload_hr_only" and _base(_key(a)) in uploaded:
            log.info(
                "SKIP  %s (already uploaded; a later title change split it differently, "
                "so it is left as it is rather than adding duplicates)",
                a.describe(),
            )
            continue
        actions.append(a)
    results: dict[int, str] = {}
    last = None
    for a in actions:
        if a.origin is not None and a.origin is not last:
            log.info("%s", session_header(a.origin))
        last = a.origin
        pad = "    " if a.origin is not None else ""
        if a.kind == "skip":
            log.info("%sSKIP  %s", pad, a.describe())
            if not cfg.dry_run:  # a dry run never writes state
                state.record(_key(a), result="skipped", reason=a.reason)
            continue
        if cfg.dry_run:
            log.info("%sWOULD %s", pad, a.describe())
            continue
        try:
            result = apply(icu, ctx, a)
            results[id(a)] = result
            log.info("%sDONE  %s: %s", pad, a.describe(), result)
            extra = {}
            if a.created_id and a.session:
                from .fitwriter import icu_fields, sport_for_session, tags_for

                extra = {
                    "activity_id": a.created_id,
                    "name": a.session.activity,
                    "type": icu_fields(*sport_for_session(a.session))["type"],
                    "tags": tags_for(a.session.activity),
                }
            state.record(_key(a), result=result, **extra)
            state.data.get("failures", {}).pop(_key(a), None)
            state.save()  # so a restart part-way through never repeats what is already done
        except Exception:
            results[id(a)] = "FAILED"
            log.exception("%sFAILED %s", pad, a.describe())
            fails = state.data.setdefault("failures", {})
            fails[_key(a)] = fails.get(_key(a), 0) + 1
            if fails[_key(a)] >= MAX_TRIES:
                # don't keep looking months back every hour for something that can't be done
                log.warning("%sGiving up on %s after %d tries", pad, _key(a), MAX_TRIES)
                state.record(_key(a), result=f"gave up after {MAX_TRIES} tries")
                results[id(a)] = "GAVE UP"
            state.save()
    if not cfg.dry_run:
        failed = [a for a in actions if results.get(id(a)) == "FAILED"]
        if failed:
            first = min(a.span[0].astimezone(merge.UK).date() for a in failed)
            state.data["retry_from"] = first.isoformat()
            log.warning("%d changes failed; the next run looks back to %s to retry them", len(failed), first)
        else:
            state.data.pop("retry_from", None)
        if backfill and ok:
            state.data["backfilled_from"] = oldest.isoformat()
            log.info(
                "Backfill from %s complete; from now on each run checks the last %d days", oldest, cfg.recheck_days
            )
        state.save()
    _write_report(cfg, actions, results)
    log.info("Sync pass done: %d actions. Next run in %d minutes.", len(actions), cfg.poll_interval_minutes)
    return actions
