"""Myzone sessions with heart rate, from moves.myzone.org.

The site's Activity Report page has a CSV download (one block per move with per-minute HR),
parsed by myzone_csv. What's still to map from a discovery run is the report page's URL
and how it picks the date range, so fetch_sessions() can request the CSV directly.
"""
from __future__ import annotations

from datetime import date

from . import myzone_csv
from .model import HrSession

LOGIN_URL = "https://moves.myzone.org/"
DISCOVERY_PAGES = ["https://moves.myzone.org/user"]
DISCOVERY_CLICKS = ("Activity Report", "Report", "CSV")


def fetch_sessions(ctx, oldest: date, newest: date) -> list[HrSession]:
    raise NotImplementedError("Myzone report URL not mapped yet: run the add-on once with discovery on")


def parse_csv(text: str, tz: str = "Europe/London") -> list[HrSession]:
    return myzone_csv.parse(text, tz)
