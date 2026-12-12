"""Load app options written by the Supervisor to /data/options.json."""
import json
from dataclasses import dataclass
from pathlib import Path

OPTIONS_PATH = Path("/data/options.json")


@dataclass(frozen=True)
class Config:
    myzone_email: str
    myzone_password: str
    intervals_athlete_id: str
    intervals_api_key: str
    poll_interval_minutes: int = 60
    backfill_days: int = 30
    dry_run: bool = True
    log_level: str = "info"


def load(path: Path = OPTIONS_PATH) -> Config:
    data = json.loads(path.read_text())
    return Config(**{k: v for k, v in data.items() if k in Config.__dataclass_fields__})
