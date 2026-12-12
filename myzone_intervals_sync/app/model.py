"""Plain data types shared by the sources, the matcher and the writers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class HrSession:
    """A session recorded by Myzone: when it was, what it was, and its heart rate."""

    source_id: str
    start: datetime  # timezone-aware
    duration_s: int
    activity: str  # Myzone's own label, e.g. "Cycling", "Blaze", "Yoga"
    hr: list[tuple[int, int]] = field(default_factory=list)  # (seconds from start, bpm)
    activity_type: str | None = None  # Myzone's category, e.g. "Indoor Cycling"

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)


@dataclass
class RideFile:
    """A ride exported from Stages Cloud as a FIT file."""

    source_id: str
    start: datetime
    duration_s: int
    fit: bytes | None = None  # downloaded lazily

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)


@dataclass
class Activity:
    """The parts of an intervals.icu activity the matcher needs."""

    id: str
    start: datetime
    duration_s: int
    type: str | None
    source: str | None  # COROS, UPLOAD, STRAVA, MANUAL, CONCEPT2 ...
    device: str | None
    has_hr: bool
    has_streams: bool  # False for manual entries and Strava stubs
    name: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)
    timezone: str | None = None  # where it was recorded, e.g. "Europe/Rome", when given
    utc_offset: timedelta | None = None  # start_date_local - start_date, when both are given

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.duration_s)

    @property
    def is_manual(self) -> bool:
        return (self.source or "").upper() == "MANUAL"

    @property
    def is_strava_stub(self) -> bool:
        return (self.source or "").upper() == "STRAVA"
