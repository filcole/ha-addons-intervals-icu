"""Myzone sessions with heart rate, from moves.myzone.org (mapped from a browser recording, Dec 2026).

After signing in (session cookie), two calls give everything:
- GET /sessioncsv/movesbyrangecsv.php?start=YYYY-MM-DD&end=YYYY-MM-DD
    The Activity Report CSV: one block per move with per-minute heart rate (parsed by myzone_csv).
- GET /sessioncalls/movesbyrange/?start=...&end=...&act=-1
    JSON list of moves with "sStart" and "activityType" (e.g. "Indoor Cycling"), used to pick
    the sport for sessions that only Myzone has.
"""

from __future__ import annotations

import json
import logging
from datetime import date

from . import browser, myzone_csv
from .model import HrSession

log = logging.getLogger(__name__)
BASE = "https://moves.myzone.org"
LOGIN_URL = f"{BASE}/"
DISCOVERY_PAGES = [f"{BASE}/user/"]
DISCOVERY_CLICKS = ("Activity Report", "Report", "CSV")


def _signed_in(ctx) -> bool:
    """Signed in only if the move calendar comes back as JSON with a list of days."""
    today = date.today()
    try:
        r = ctx.request.get(f"{BASE}/sessioncalls/movecalendar/?year={today.year}&month={today.month}", max_redirects=0)
        return r.ok and isinstance(json.loads(r.text()).get("data"), list)
    except Exception:
        return False


def sign_in(ctx, email: str, password: str, force: bool = False) -> None:
    if force:
        ctx.clear_cookies()
        log.info("Myzone: signing in again")
    elif _signed_in(ctx):
        return
    page = ctx.new_page()
    try:
        browser.login(page, LOGIN_URL, email, password)
    except Exception as e:
        # Older login call used by the site (form fields e, p, r)
        log.info("Myzone: form sign-in failed (%s); trying the direct login call", str(e).splitlines()[0])
        ctx.request.post(f"{BASE}/calls/login/", form={"e": email, "p": password, "r": "0"})
    finally:
        page.close()
    if not _signed_in(ctx):
        raise RuntimeError("Myzone sign-in did not work; check the email and password")
    log.info("Myzone: signed in")


def fetch_sessions(
    ctx, oldest: date, newest: date, email: str = "", password: str = "", tz: str = "Europe/London"
) -> list[HrSession]:
    sign_in(ctx, email, password)
    q = {"start": oldest.isoformat(), "end": newest.isoformat()}
    for attempt in (1, 2):
        csv = ctx.request.get(f"{BASE}/sessioncsv/movesbyrangecsv.php", params=q)
        if not csv.ok:
            raise RuntimeError(f"Myzone CSV download failed: {csv.status}")
        text = csv.text()
        sessions = myzone_csv.parse(text, tz)
        moves = _moves(ctx, q)
        listed = len(moves.get("data") or [])
        if sessions or not (listed or _looks_wrong(text)):
            break
        # Myzone lists moves but the CSV has none (or isn't a CSV): the session cookie has
        # gone stale for the CSV download. Sign in afresh and try once more.
        log.warning(
            "Myzone: CSV for %s..%s gave no sessions but %d moves are listed (%d bytes, %s, starts %r)",
            oldest,
            newest,
            listed,
            len(text),
            csv.headers.get("content-type", "?"),
            text[:40],
        )
        if attempt == 1:
            sign_in(ctx, email, password, force=True)
    else:
        if listed:
            raise RuntimeError("Myzone CSV download keeps coming back empty; see the warning above")
        sessions = []  # nothing listed either: just no sessions in this range
    try:
        types = {m.get("sStart", "")[:16].replace(" ", "T"): m.get("activityType") for m in moves.get("data") or []}
        for s in sessions:
            s.activity_type = types.get(s.source_id)
    except Exception as e:  # the type is a nice-to-have
        log.warning("Myzone: could not read activity types (%s)", e)
    log.info("Myzone: %d sessions between %s and %s", len(sessions), oldest, newest)
    return sessions


def _moves(ctx, q: dict) -> dict:
    try:
        body = ctx.request.get(f"{BASE}/sessioncalls/movesbyrange/", params={**q, "act": "-1"}).json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


def _looks_wrong(text: str) -> bool:
    """Non-empty and not the Activity Report CSV (e.g. a sign-in page)."""
    t = text.lstrip("\ufeff ").lower()
    return bool(t) and not t.startswith("start,end")


def parse_csv(text: str, tz: str = "Europe/London") -> list[HrSession]:
    return myzone_csv.parse(text, tz)
