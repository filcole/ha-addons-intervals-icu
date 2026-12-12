"""David Lloyd class timetable, used to name and split Myzone-only sessions.

Mapped from a browser recording of davidlloyd.co.uk/clubs/port-solent/timetable (Dec 2026):
GET https://mobile-app-back.davidlloyd.co.uk/clubs/{club}/sessions/timetable
    -> {"sessionsDetails": [{date "YYYY-MM-DD", startTime "HH:MM", duration (min), name,
        instructorNames [..], classTypeId, ...}], ...}   (today onwards, ~12 weeks)
GET https://mobile-app-back.davidlloyd.co.uk/class-types -> {"classTypes": [{classTypeId, classTypeName}]}

The API only returns upcoming classes, so every fetch is cached in /data. Past days use the
cache, or, before the cache existed, the same weekday's classes from the nearest week we
know about (classes repeat weekly), marked as estimated.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

log = logging.getLogger(__name__)
API = "https://mobile-app-back.davidlloyd.co.uk"
PORT_SOLENT = 53
HEADERS = {
    "Accept": "application/json",
    "Origin": "https://www.davidlloyd.co.uk",
    "Referer": "https://www.davidlloyd.co.uk/",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36",
}


@dataclass
class ClassSlot:
    start: datetime
    minutes: int
    name: str
    instructors: list[str]
    class_type: str = ""
    estimated: bool = False

    @property
    def end(self) -> datetime:
        return self.start + timedelta(minutes=self.minutes)

    @property
    def label(self) -> str:
        first = self.instructors[0].split()[0] if self.instructors else ""
        return f"{self.name} ({first})" if first and first.lower() != "virtual" else self.name


class Timetable:
    def __init__(self, cache: dict[str, list[dict]], tz: str = "Europe/London"):
        self.cache = cache  # date -> raw class dicts
        self.zone = ZoneInfo(tz)

    @classmethod
    def load(
        cls, path: Path, club: int = PORT_SOLENT, tz: str = "Europe/London", http: requests.Session | None = None
    ) -> Timetable:
        cache: dict[str, list[dict]] = json.loads(path.read_text()) if path.exists() else {}
        try:
            http = http or requests.Session()
            types = {}
            try:
                r = http.get(f"{API}/class-types", headers=HEADERS, timeout=30)
                types = {c["classTypeId"]: c["classTypeName"] for c in r.json().get("classTypes", [])}
            except Exception:
                pass
            r = http.get(f"{API}/clubs/{club}/sessions/timetable", headers=HEADERS, timeout=60)
            r.raise_for_status()
            fresh: dict[str, list[dict]] = {}
            for s in r.json().get("sessionsDetails", []):
                if s.get("status", "active") != "active" or s.get("isJunior") or s.get("isClubEvent"):
                    continue
                if 0 <= int(s.get("minAge") or -1) < 14:
                    continue  # children's and family sessions
                fresh.setdefault(s["date"], []).append(
                    {
                        "start": s["startTime"],
                        "minutes": int(s.get("duration") or 0),
                        "name": s["name"],
                        "instructors": s.get("instructorNames") or [],
                        "type": types.get(s.get("classTypeId"), ""),
                    }
                )
            cache.update(fresh)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(cache))
            log.info("Timetable: %d days cached (%d fetched)", len(cache), len(fresh))
        except Exception as e:
            log.warning("Timetable: could not fetch (%s); using %d cached days", e, len(cache))
        return cls(cache, tz)

    def classes_on(self, day: date) -> list[ClassSlot]:
        key, estimated = day.isoformat(), False
        if key not in self.cache:
            # nearest known date on the same weekday
            same = [d for d in self.cache if date.fromisoformat(d).weekday() == day.weekday()]
            if not same:
                return []
            key = min(same, key=lambda d: abs((date.fromisoformat(d) - day).days))
            estimated = True
        out = []
        for c in self.cache[key]:
            h, m = map(int, c["start"].split(":"))
            start = datetime(day.year, day.month, day.day, h, m, tzinfo=self.zone)
            out.append(ClassSlot(start, c["minutes"], c["name"], c["instructors"], c.get("type", ""), estimated))
        return sorted(out, key=lambda c: c.start)


WORD = re.compile(r"[a-z0-9]+")
STOP = {"on", "screen", "virtual", "the", "and", "class", "with", "a"}


def _words(text: str) -> set[str]:
    return {w for w in WORD.findall((text or "").lower().replace("®", "")) if w not in STOP and len(w) > 1}


def title_score(title: str, c: ClassSlot) -> float:
    """How well a Myzone title like "Blaze (Demi)" names a class: shared words, instructor bonus."""
    t = _words(title)
    if not t:
        return 0.0
    score = len(t & _words(c.name)) / max(1, len(_words(c.name)))
    names = {w for n in c.instructors for w in _words(n)}
    if t & names:
        score += 0.5
    if "virtual" in c.name.lower() or "on screen" in c.name.lower():
        score -= 0.1  # a live class is the likelier one when both fit
    return score


PARTS = re.compile(r"\s*(?:,|\+|&|/|;|\bthen\b|\bplus\b|\band\b)\s*", re.I)


def title_parts(title: str) -> list[str]:
    """ "Cyclone (Kelly), BodyPump (Yuliya)" -> ["Cyclone (Kelly)", "BodyPump (Yuliya)"]."""
    return [p.strip() for p in PARTS.split(title or "") if p and p.strip()]


def part_for(title: str, c: ClassSlot) -> str | None:
    """The part of a multi-class Myzone title that names this class, if any. A part that only
    repeats the class name ("Cyclone") gives way to the timetable label, which adds the instructor."""
    scored = [(title_score(p, c), p) for p in title_parts(title)]
    scored = [x for x in scored if x[0] > 0]
    if not scored:
        return None
    part = max(scored, key=lambda x: x[0])[1]
    return part if _words(part) - _words(c.name) else c.label


GENERIC = {"move", "workout", "session", "class", "classes", "gym", "exercise", "training"}


def _is_generic(title: str) -> bool:
    """Empty or Myzone-default titles, where the timetable alone has to decide."""
    words = _words(title)
    return not words or words <= GENERIC | {"morning", "afternoon", "evening", "lunch", "night"}


def split(
    start: datetime, end: datetime, title: str, classes: list[ClassSlot]
) -> list[tuple[datetime, datetime, ClassSlot | None]]:
    """Split a Myzone session [start, end) into classes it covers.

    Picks classes at least half inside the session (and 10+ minutes of it), preferring the ones
    the title names, never two that overlap. One class, or none, gives the whole session back.
    Segment boundaries are the class start times; the first starts at the session start and
    the last runs to the session end.
    """
    # A past day's classes are only guessed from another week, so they only count when the
    # Myzone title names them (stops "PT - Tom" turning into whatever class was on that slot).
    classes = [c for c in classes if not c.estimated or title_score(title, c) > 0]

    def inside(c):
        return (min(end, c.end) - max(start, c.start)).total_seconds() / 60

    cands = [c for c in classes if inside(c) >= max(10, c.minutes * 0.5)]
    cands.sort(key=lambda c: (-title_score(title, c), -inside(c)))
    chosen: list[ClassSlot] = []
    for c in cands:
        if all(c.end <= o.start or c.start >= o.end for o in chosen):
            chosen.append(c)
    chosen.sort(key=lambda c: c.start)
    named = [c for c in chosen if title_score(title, c) > 0]
    # Splitting needs two different parts of the title to name classes; one part such as
    # "BodyPump (Yuliya)" can score on two classes (name and instructor) but is one workout.
    if len({part_for(title, c) for c in named}) < 2:
        named = named[:1]
    generic = not any(title_score(title, c) > 0 for c in classes) and _is_generic(title)
    if len(chosen) <= 1 or not (len(named) >= 2 or generic):
        # One class, or a title that names a single thing: keep the session whole.
        best = named[0] if len(named) == 1 else (chosen[0] if len(chosen) == 1 else None)
        return [(start, end, best)]
    segs: list[tuple[datetime, datetime, ClassSlot | None]] = []
    for i, c in enumerate(chosen):
        s = start if i == 0 else c.start
        e = chosen[i + 1].start if i + 1 < len(chosen) else end
        segs.append((s, e, c))
    return segs
