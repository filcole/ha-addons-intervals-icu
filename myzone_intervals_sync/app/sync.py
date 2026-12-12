"""One sync pass: gather Myzone sessions, Stages rides and intervals.icu activities,
plan with merge.plan(), then apply (or, in dry run, only log) each action."""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

import requests

from . import fitwriter, merge, myzone, stages
from .config import Config
from .intervals import Intervals
from .merge import Action
from .model import Activity, HrSession
from .state import State

log = logging.getLogger(__name__)


def _key(a: Action) -> str:
    if a.session:
        return f"myzone:{a.session.source_id}"
    return f"stages:{a.ride.source_id}"


def hr_for_times(session: HrSession, act: Activity, times: list[float]) -> list[int | None]:
    shift = (act.start - session.start).total_seconds()
    return [fitwriter.hr_at(session.hr, t + shift) for t in times]


def add_hr(icu: Intervals, a: Action) -> str:
    times = icu.streams(a.activity.id, "time").get("time") or []
    if not times:
        raise RuntimeError(f"{a.activity.id} has no time stream")
    hr = hr_for_times(a.session, a.activity, times)
    if not any(hr):
        return "no Myzone HR overlaps this activity; nothing added"
    r = icu.put_streams(a.activity.id, [{"type": "heartrate", "data": hr}])
    if r.ok:
        return f"added HR to {a.activity.id}"
    if r.status_code not in (401, 402, 403):
        icu._check(r)
    # Stream editing not allowed on this account: rebuild the original file with HR and swap it in.
    log.info("Stream update refused (%s); re-uploading %s with HR instead", r.status_code, a.activity.id)
    merged = fitwriter.ride_with_hr(icu.original_file(a.activity.id), a.session)
    res = icu.upload(f"{a.activity.id}-hr.fit", merged, external_id=f"myzone-hr-{a.activity.id}")
    icu.delete(a.activity.id)
    return f"re-uploaded {a.activity.id} with HR: {res}"


def add_hr_manual(icu: Intervals, a: Action) -> str:
    """Manual entries have no streams. Try adding time + HR streams in place (keeps any logged
    sets); if refused, upload an HR file carrying the same name, description and type, then
    remove the manual entry."""
    act, s = a.activity, a.session
    times = list(range(0, max(act.duration_s, 1)))
    hr = hr_for_times(s, act, times)
    if not any(hr):
        return "no Myzone HR overlaps this entry; nothing added"
    r = icu.put_streams(act.id, [{"type": "time", "data": times}, {"type": "heartrate", "data": hr}])
    if r.ok:
        return f"added HR to manual entry {act.id}"
    log.info("Stream update on manual entry refused (%s); replacing %s with an HR file", r.status_code, act.id)
    fit = fitwriter.hr_only_fit(s, label=act.type or s.activity)
    res = icu.upload(f"myzone-{s.source_id}.fit", fit, name=act.name, external_id=f"myzone-{s.source_id}")
    new_ids = [x.get("id") for x in (res.get("activities") or [])] if isinstance(res, dict) else []
    for nid in new_ids:
        icu.update(nid, {k: v for k, v in (("description", act.description), ("type", act.type)) if v})
    if new_ids:
        icu.delete(act.id)
        return f"replaced manual entry {act.id} with {new_ids}"
    return f"uploaded HR file but kept manual entry {act.id}: {res}"


def apply(icu: Intervals, ctx, a: Action) -> str:
    if a.kind == "add_hr":
        return add_hr(icu, a)
    if a.kind == "add_hr_manual":
        return add_hr_manual(icu, a)
    if a.kind == "upload_hr_only":
        fit = fitwriter.hr_only_fit(a.session)
        return f"uploaded {icu.upload(f'myzone-{a.session.source_id}.fit', fit, name=a.session.activity, external_id=f'myzone-{a.session.source_id}')}"
    if a.kind == "upload_ride":
        fit = fitwriter.ride_with_hr(stages.download_fit(ctx, a.ride), a.session)
        res = icu.upload(f"stages-{a.ride.source_id}.fit", fit, external_id=f"stages-{a.ride.source_id}")
        if a.activity and a.activity.is_strava_stub:
            try:
                icu.delete(a.activity.id)
            except requests.HTTPError:
                log.warning("Could not remove Strava copy %s; delete it by hand", a.activity.id)
        return f"uploaded {res}"
    return "skipped"


def run_once(cfg: Config, icu: Intervals, ctx, state: State, today: date | None = None) -> list[Action]:
    today = today or date.today()
    oldest = today - timedelta(days=cfg.backfill_days)
    sessions, rides = [], []
    try:
        sessions = myzone.fetch_sessions(ctx, oldest, today)
    except NotImplementedError as e:
        log.warning("%s", e)
    if cfg.stages_email:
        try:
            rides = stages.fetch_rides(ctx, oldest, today)
        except NotImplementedError as e:
            log.warning("%s", e)
    activities = icu.activities(oldest - timedelta(days=1), today + timedelta(days=1))

    actions = [a for a in merge.plan(sessions, rides, activities) if not state.is_done(_key(a))]
    for a in actions:
        if a.kind == "skip":
            log.info("SKIP  %s", a.describe())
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
    state.save()
    return actions
