"""Myzone sessions with heart rate, from moves.myzone.org (mapped from a browser recording, Dec 2026).

After signing in (session cookie), two calls give everything:
- GET /sessioncsv/movesbyrangecsv.php?start=YYYY-MM-DD&end=YYYY-MM-DD
    The Activity Report CSV: one block per move with per-minute heart rate (parsed by myzone_csv).
- GET /sessioncalls/movesbyrange/?start=...&end=...&act=-1
    JSON list of moves with "sStart" and "activityType" (e.g. "Indoor Cycling"), used to pick
    the sport for sessions that only Myzone has.
"""
from __future__ import annotations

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
    r = ctx.request.get(f"{BASE}/sessioncalls/movecalendar/?year=2026&month=1", max_redirects=0)
    return r.ok and r.headers.get("content-type", "").startswith(("application/json", "text/html")) \
        and r.text().lstrip().startswith("{")


def sign_in(ctx, email: str, password: str) -> None:
    if _signed_in(ctx):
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


def fetch_sessions(ctx, oldest: date, newest: date, email: str = "", password: str = "",
                   tz: str = "Europe/London") -> list[HrSession]:
    sign_in(ctx, email, password)
    q = {"start": oldest.isoformat(), "end": newest.isoformat()}
    csv = ctx.request.get(f"{BASE}/sessioncsv/movesbyrangecsv.php", params=q)
    if not csv.ok:
        raise RuntimeError(f"Myzone CSV download failed: {csv.status}")
    sessions = myzone_csv.parse(csv.text(), tz)
    try:
        moves = ctx.request.get(f"{BASE}/sessioncalls/movesbyrange/", params={**q, "act": "-1"}).json()
        types = {m.get("sStart", "")[:16].replace(" ", "T"): m.get("activityType") for m in moves.get("data") or []}
        for s in sessions:
            s.activity_type = types.get(s.source_id)
    except Exception as e:  # the type is a nice-to-have
        log.warning("Myzone: could not read activity types (%s)", e)
    log.info("Myzone: %d sessions between %s and %s", len(sessions), oldest, newest)
    return sessions


def parse_csv(text: str, tz: str = "Europe/London") -> list[HrSession]:
    return myzone_csv.parse(text, tz)
