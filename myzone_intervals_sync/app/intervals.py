"""intervals.icu API client (basic auth with the athlete's API key)."""

from __future__ import annotations

import gzip
import logging
from datetime import UTC, date, datetime

import requests

from .model import Activity

BASE = "https://intervals.icu/api/v1"
log = logging.getLogger(__name__)


def _dt(value: str, local_zone: str | None = None) -> datetime:
    """intervals.icu times: start_date is UTC ("...Z"); start_date_local has no zone."""
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        from zoneinfo import ZoneInfo

        dt = dt.replace(tzinfo=ZoneInfo(local_zone) if local_zone else UTC)
    return dt


def parse_activity(a: dict) -> Activity | None:
    offset = None
    if a.get("start_date"):
        start = _dt(a["start_date"])
        if a.get("start_date_local"):
            local = datetime.fromisoformat(a["start_date_local"].replace("Z", ""))
            offset = local.replace(tzinfo=None) - start.astimezone(UTC).replace(tzinfo=None)
    elif a.get("start_date_local"):  # some entries (e.g. manual ones) only have local time
        start = _dt(a["start_date_local"], a.get("timezone") or "Europe/London")
    else:
        return None
    source = a.get("source")
    streams = a.get("stream_types") or []
    duration = a.get("elapsed_time") or a.get("moving_time") or 0
    return Activity(
        id=str(a["id"]),
        start=start,
        duration_s=int(duration),
        type=a.get("type"),
        source=source,
        device=a.get("device_name"),
        has_hr=bool(a.get("average_heartrate") or a.get("icu_average_hr") or "heartrate" in streams),
        has_streams=(source or "").upper() not in ("MANUAL", "STRAVA") and duration > 0,
        name=a.get("name"),
        tags=list(a.get("tags") or []),
        timezone=a.get("timezone"),
        utc_offset=offset,
        description=a.get("description"),
    )


class Intervals:
    def __init__(self, athlete_id: str, api_key: str, session: requests.Session | None = None):
        self.athlete_id = athlete_id
        self.http = session or requests.Session()
        self.http.auth = ("API_KEY", api_key)

    def _check(self, r: requests.Response) -> requests.Response:
        if r.status_code >= 400:
            log.error("intervals.icu %s %s -> %s %s", r.request.method, r.url, r.status_code, r.text[:300])
        r.raise_for_status()
        return r

    def z2_floor(self) -> int | None:
        """Bottom of heart-rate Z2 from the athlete's intervals.icu sport settings: Z1's upper
        bound + 1. Uses the first sport that has HR zones (Run before Ride if both do)."""
        r = self._check(self.http.get(f"{BASE}/athlete/{self.athlete_id}"))
        settings = [s for s in r.json().get("sportSettings") or [] if s.get("hr_zones")]
        settings.sort(key=lambda s: 0 if "Run" in (s.get("types") or []) else 1)
        return int(settings[0]["hr_zones"][0]) + 1 if settings else None

    def activities(self, oldest: date, newest: date) -> list[Activity]:
        r = self._check(
            self.http.get(
                f"{BASE}/athlete/{self.athlete_id}/activities",
                params={"oldest": oldest.isoformat(), "newest": newest.isoformat()},
            )
        )
        return [a for a in (parse_activity(x) for x in r.json()) if a]

    def streams(self, activity_id: str, types: str = "time") -> dict[str, list]:
        r = self._check(self.http.get(f"{BASE}/activity/{activity_id}/streams", params={"types": types}))
        return {s["type"]: s.get("data") or [] for s in r.json()}

    def original_file(self, activity_id: str) -> bytes:
        r = self._check(self.http.get(f"{BASE}/activity/{activity_id}/file"))
        data = r.content
        return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data

    def upload(self, filename: str, content: bytes, name: str | None = None, external_id: str | None = None) -> dict:
        params = {k: v for k, v in (("name", name), ("external_id", external_id)) if v}
        r = self._check(
            self.http.post(
                f"{BASE}/athlete/{self.athlete_id}/activities", params=params, files={"file": (filename, content)}
            )
        )
        return r.json()

    def update(self, activity_id: str, **fields) -> dict:
        """PUT /activity/{id}: set fields such as name and type. Never deletes anything."""
        fields = {k: v for k, v in fields.items() if v}
        if not fields:
            return {}
        r = self._check(self.http.put(f"{BASE}/activity/{activity_id}", json=fields))
        return r.json() if r.content else {}

    def put_streams(self, activity_id: str, streams: list[dict]) -> None:
        """PUT /activity/{id}/streams: set data streams (same JSON shape as GET .../streams) on an
        activity that has no file, e.g. a manual or Hevy entry. Nothing is deleted."""
        self._check(self.http.put(f"{BASE}/activity/{activity_id}/streams", json=streams))

    def activity(self, activity_id: str) -> dict:
        """GET /activity/{id}: the full activity, including RPE, feel and description."""
        return self._check(self.http.get(f"{BASE}/activity/{activity_id}")).json()

    def messages(self, activity_id: str) -> list:
        """GET /activity/{id}/messages: comments on the activity."""
        return self._check(self.http.get(f"{BASE}/activity/{activity_id}/messages")).json() or []

    def delete(self, activity_id: str) -> None:
        """DELETE /activity/{id}. Only ever called on a workout this add-on created itself, that
        nobody has touched, once the same session has turned up from elsewhere (sync.py)."""
        self._check(self.http.delete(f"{BASE}/activity/{activity_id}"))

    def replace_file(self, activity_id: str, filename: str, content: bytes) -> dict:
        """Upload a new file onto an existing activity (POST /activity/{id}/file).
        The activity keeps its id, name, RPE, gear, comments and edited intervals."""
        r = self._check(self.http.post(f"{BASE}/activity/{activity_id}/file", files={"file": (filename, content)}))
        return r.json() if r.content else {}
