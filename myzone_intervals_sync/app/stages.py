"""Stages Cloud (stagescloud.com) class rides, exported as FIT files.

As with Myzone, the endpoints come from a discovery run.
"""
from __future__ import annotations

from datetime import date

from .model import RideFile

LOGIN_URL = "https://www.stagescloud.com/"
DISCOVERY_PAGES = ["https://www.stagescloud.com/home/"]


def fetch_rides(ctx, oldest: date, newest: date) -> list[RideFile]:
    raise NotImplementedError("Stages Cloud endpoints not mapped yet: run the add-on once with discovery on")


def download_fit(ctx, ride: RideFile) -> bytes:
    raise NotImplementedError
