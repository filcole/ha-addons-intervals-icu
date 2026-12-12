"""Load options: /data/options.json under Home Assistant, environment variables elsewhere."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, fields
from pathlib import Path

OPTIONS_PATH = Path("/data/options.json")


@dataclass(frozen=True)
class Config:
    myzone_email: str = ""
    myzone_password: str = ""
    stages_email: str = ""
    stages_password: str = ""
    intervals_athlete_id: str = ""
    intervals_api_key: str = ""
    poll_interval_minutes: int = 60
    backfill_days: int = 30
    backfill_from: str = "2026-01-01"  # one-off backfill start; overrides backfill_days when set
    quiet_hours: str = "00:00-05:50"  # local time; no runs then (Myzone belt not worn)
    timezone: str = "Europe/London"
    recheck_days: int = 3  # after the backfill, each run only looks back this far
    dry_run: bool = True
    discovery: bool = False
    club_id: int = 53  # David Lloyd club for the class timetable (53 = Port Solent; 0 = off)
    log_level: str = "info"
    data_dir: str = "/data"
    state_file: str = "/data/state.json"
    share_dir: str = "/share/myzone_sync"

    @classmethod
    def load(cls, path: Path = OPTIONS_PATH) -> Config:
        data: dict = json.loads(path.read_text()) if path.exists() else {}
        for f in fields(cls):
            env = os.environ.get(f.name.upper())
            if env is not None and f.name not in data:
                data[f.name] = (
                    env.lower() in ("1", "true", "yes") if f.type == "bool" else (int(env) if f.type == "int" else env)
                )
        return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
