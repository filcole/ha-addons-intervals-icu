"""Parse Myzone's Activity Report CSV (moves.myzone.org/sessioncsv/movesbyrangecsv.php).

Layout: for each move, a header row starting "Start,End", one summary row, a blank line,
then "Time,hr" and one heart-rate row per minute in local time, then a blank line.

The summary row isn't safely quoted: a move name with a comma spills into extra columns.
So columns are found from the ends instead of by fixed index: start and end are the first
two, the date is the first YYYY-MM-DD field, duration (minutes) is 6 before the date, and
the name is everything between End and the belt number (9 before the date).
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .model import HrSession

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_FMT = ("%I:%M %p", "%H:%M")
# Myzone adds the Blaze class it linked a move to, in capitals, e.g. "Yoga (Sarah) (BLAZE 45)";
# it is not part of Phil's title (and would make "Yoga" look like a Blaze class). Myzone also
# cuts long titles short, so the closing bracket may be missing.
BLAZE_TAG = re.compile(r"\s*\(BLAZE(?: [A-Z0-9]+)*\)?\s*$")


def clean_title(title: str) -> str:
    title = (title or "").strip()
    cleaned = BLAZE_TAG.sub("", title).strip()
    return cleaned or ("Blaze" if title else "")  # a move with only the tag was a Blaze class


def _time(date: str, value: str, zone) -> datetime:
    for fmt in TIME_FMT:
        try:
            return datetime.strptime(f"{date} {value.strip()}", f"%Y-%m-%d {fmt}").replace(tzinfo=zone)
        except ValueError:
            pass
    raise ValueError(f"Unrecognised Myzone time {value!r}")


def parse_summary(row: list[str], zone) -> HrSession | None:
    d = next((i for i, v in enumerate(row) if DATE.match(v.strip())), None)
    if d is None or d < 9:
        return None
    date = row[d].strip()
    start, end = _time(date, row[0], zone), _time(date, row[1], zone)
    if end < start:  # crossed midnight
        end += timedelta(days=1)
    try:
        minutes = int(float(row[d - 6] or 0))
    except ValueError:
        minutes = 0
    name = clean_title(",".join(row[2 : d - 8]))
    duration = max(minutes * 60, int((end - start).total_seconds()))
    return HrSession(source_id=start.strftime("%Y-%m-%dT%H:%M"), start=start, duration_s=duration, activity=name)


def parse(text: str, tz: str = "Europe/London") -> list[HrSession]:
    zone = ZoneInfo(tz)
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    sessions: list[HrSession] = []
    current: HrSession | None = None
    i = 0
    while i < len(rows):
        row = rows[i]
        if row[:2] == ["Start", "End"] and i + 1 < len(rows):
            current = parse_summary(rows[i + 1], zone)
            if current:
                sessions.append(current)
            i += 2
            continue
        if row[:2] == ["Time", "hr"] and current:
            i += 1
            while i < len(rows) and rows[i] and rows[i][0][:1].isdigit():
                try:
                    t = datetime.strptime(rows[i][0].strip(), "%Y-%m-%d %H:%M").replace(tzinfo=zone)
                    if len(rows[i]) > 1 and rows[i][1].strip():
                        current.hr.append((int((t - current.start).total_seconds()), int(float(rows[i][1]))))
                except ValueError:
                    pass
                i += 1
            continue
        i += 1
    return sessions
