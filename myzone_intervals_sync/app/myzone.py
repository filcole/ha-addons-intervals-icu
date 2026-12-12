"""Myzone (myzonemoves.com) sessions with heart rate, via the website.

The data endpoints are mapped from a discovery run; until then fetch_sessions() raises
NotImplementedError and the sync skips Myzone with a clear log message.
"""
from __future__ import annotations

from datetime import date

from .model import HrSession

LOGIN_URL = "https://www.myzonemoves.com/"
DISCOVERY_PAGES = ["https://www.myzonemoves.com/", "https://www.myzonemoves.com/moves/"]


def fetch_sessions(ctx, oldest: date, newest: date) -> list[HrSession]:
    raise NotImplementedError("Myzone endpoints not mapped yet: run the add-on once with discovery on")
