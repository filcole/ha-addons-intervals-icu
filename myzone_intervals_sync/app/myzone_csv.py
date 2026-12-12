"""Parse Myzone's Activity Report CSV (moves.myzone.org > Activity Report > CSV download).

Layout: for each move, a header row starting "Start,End", one summary row, a blank line,
then "Time,hr" and one heart-rate row per minute in local time, then a blank line.
Summary columns used: 0 start ("8:05 PM"), 1 end, 2 move name, 5 duration (minutes), 11 date.
"""
from __future__ import annotations

import csv
import io
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .model import HrSession


def parse(text: str, tz: str = "Europe/London") -> list[HrSession]:
    zone = ZoneInfo(tz)
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    sessions: list[HrSession] = []
    i = 0
    while i < len(rows):
        row = rows[i]
        if row[:2] == ["Start", "End"] and i + 1 < len(rows):
            s = rows[i + 1]
            start = datetime.strptime(f"{s[11]} {s[0]}", "%Y-%m-%d %I:%M %p").replace(tzinfo=zone)
            end = datetime.strptime(f"{s[11]} {s[1]}", "%Y-%m-%d %I:%M %p").replace(tzinfo=zone)
            if end < start:  # crossed midnight
                end += timedelta(days=1)
            duration = max(int(float(s[5] or 0)) * 60, int((end - start).total_seconds()))
            session = HrSession(source_id=start.strftime("%Y-%m-%dT%H:%M"), start=start,
                                duration_s=duration, activity=s[2].strip())
            sessions.append(session)
            i += 2
            continue
        if row[:2] == ["Time", "hr"] and sessions:
            i += 1
            while i < len(rows) and rows[i] and rows[i][0][:1].isdigit():
                t = datetime.strptime(rows[i][0], "%Y-%m-%d %H:%M").replace(tzinfo=zone)
                if rows[i][1].strip():
                    sessions[-1].hr.append((int((t - sessions[-1].start).total_seconds()),
                                            int(float(rows[i][1]))))
                i += 1
            continue
        i += 1
    return sessions
