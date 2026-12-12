"""One sync pass: gather Myzone sessions, Stages rides and intervals.icu activities,
plan with merge.plan(), then apply (or, in dry run, only log) each action."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from . import fitwriter, merge, myzone, stages
from .config import Config
from .intervals import Intervals
from .merge import Action
from .model import Activity, HrSession
from .state import State

log = logging.getLogger(__name__)
# Wait this long after a session ends before acting, so Coros/Strava uploads have arrived first
SETTLE = timedelta(hours=3)


def _key(a: Action) -> str:
    target = a.activity.id if a.activity else (f"stages-{a.ride.source_id}" if a.ride else "new")
    if a.session:
        return f"myzone:{a.session.source_id}:{target}"
    return f"stages:{a.ride.source_id}"


def add_hr(icu: Intervals, a: Action) -> str:
    """Activity with data but no HR (e.g. a Stages FIT): rebuild its original file with
    Myzone HR added and upload it onto the same activity. Nothing is deleted."""
    merged = fitwriter.ride_with_hr(icu.original_file(a.activity.id), a.session)
    icu.replace_file(a.activity.id, f"{a.activity.id}-hr.fit", merged)
    _keep_name_type(icu, a.activity)
    return f"added HR to {a.activity.id}"


def _keep_name_type(icu: Intervals, act: Activity) -> None:
    """A new file can make intervals.icu re-detect the name/type; put the originals back."""
    icu.update(act.id, name=act.name, type=act.type)


def add_hr_manual(icu: Intervals, a: Action) -> str:
    """Manual entry (e.g. Hevy) with no HR: upload a Myzone HR file onto the same activity,
    so it keeps its id, name, description and type."""
    act, s = a.activity, a.session
    fit = fitwriter.hr_only_fit(s, label=act.type or s.activity)
    icu.replace_file(act.id, f"myzone-{s.source_id}.fit", fit)
    _keep_name_type(icu, act)
    return f"added HR to manual entry {act.id}"


def upload_ride(icu: Intervals, ctx, a: Action) -> str:
    """Stages ride (+ Myzone HR if any). Onto the Strava copy if there is one, else new."""
    fit = fitwriter.ride_with_hr(stages.download_fit(ctx, a.ride), a.session)
    name = f"stages-{a.ride.source_id}.fit"
    if a.activity:
        try:
            icu.replace_file(a.activity.id, name, fit)
            _keep_name_type(icu, a.activity)
            return f"replaced data on {a.activity.id} with Stages FIT"
        except requests.HTTPError:
            log.warning("Could not upload onto %s; adding as a new activity instead "
                        "(the old one is left for you to tidy up)", a.activity.id)
    return f"uploaded {icu.upload(name, fit, external_id=f'stages-{a.ride.source_id}')}"


def apply(icu: Intervals, ctx, a: Action) -> str:
    if a.kind == "add_hr":
        return add_hr(icu, a)
    if a.kind == "add_hr_manual":
        return add_hr_manual(icu, a)
    if a.kind == "upload_hr_only":
        s = a.session
        fit = fitwriter.hr_only_fit(s)
        made = icu.upload(f"myzone-{s.source_id}.fit", fit, name=s.activity, external_id=f"myzone-{s.source_id}")
        new_id = made.get("id") or (made.get("activities") or [{}])[0].get("id")
        if new_id:
            icu.update(new_id, name=s.activity, type=fitwriter.icu_type(*fitwriter.sport_for_session(s)))
        return f"uploaded {new_id or made}"
    if a.kind == "upload_ride":
        return upload_ride(icu, ctx, a)
    return "skipped"


def _write_report(cfg: Config, actions: list[Action]) -> None:
    """Also save the plan as a text file (share/myzone_sync/last_run.txt), easy to read or send."""
    try:
        path = Path(cfg.share_dir) / "last_run.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        mode = "DRY RUN (nothing changed)" if cfg.dry_run else "LIVE"
        lines = [f"{datetime.now():%Y-%m-%d %H:%M} {mode}: {len(actions)} actions"]
        lines += [("WOULD " if cfg.dry_run and a.kind != "skip" else "") + a.describe() for a in actions]
        path.write_text("\n".join(lines) + "\n")
    except OSError as e:
        log.warning("Could not write the run report: %s", e)


def run_once(cfg: Config, icu: Intervals, ctx, state: State, today: date | None = None) -> list[Action]:
    today = today or date.today()
    oldest = today - timedelta(days=cfg.backfill_days)
    sessions, rides = [], []
    try:
        sessions = myzone.fetch_sessions(ctx, oldest, today, cfg.myzone_email, cfg.myzone_password)
    except Exception:
        log.exception("Could not read Myzone; carrying on without it")
    if cfg.stages_email:
        try:
            rides = stages.fetch_rides(ctx, oldest, today, cfg.stages_email, cfg.stages_password)
        except Exception:
            log.exception("Could not read Stages Cloud; carrying on without it")
    cutoff = datetime.now(timezone.utc) - SETTLE
    recent = [s for s in sessions if s.end > cutoff] + [r for r in rides if r.end > cutoff]
    if recent:
        log.info("Leaving %d session(s) from the last %s for a later run", len(recent), SETTLE)
    sessions = [s for s in sessions if s.end <= cutoff]
    rides = [r for r in rides if r.end <= cutoff]
    activities = icu.activities(oldest - timedelta(days=1), today + timedelta(days=1))
    log.info("Found %d Myzone sessions, %d Stages rides, %d intervals.icu activities since %s",
             len(sessions), len(rides), len(activities), oldest)

    tt = None
    if cfg.club_id:
        from .timetable import Timetable
        tt = Timetable.load(Path(cfg.data_dir) / "timetable.json", cfg.club_id)
    actions = [a for a in merge.plan(sessions, rides, activities, tt) if not state.is_done(_key(a))]
    for a in actions:
        if a.kind == "skip":
            log.info("SKIP  %s", a.describe())
            if not cfg.dry_run:  # a dry run never writes state
                state.record(_key(a), result="skipped", reason=a.reason)
            continue
        if cfg.dry_run:
            log.info("WOULD %s", a.describe())
            continue
        try:
            result = apply(icu, ctx, a)
            log.info("DONE  %s: %s", a.describe(), result)
            state.record(_key(a), result=result)
        except Exception:
            log.exception("FAILED %s", a.describe())
    if not cfg.dry_run:
        state.save()
    _write_report(cfg, actions)
    log.info("Sync pass done: %d actions. Next run in %d minutes.", len(actions), cfg.poll_interval_minutes)
    return actions
