"""Remember what has been done, so nothing is uploaded or changed twice."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path


class State:
    def __init__(self, path: str):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {"done": {}}

    def is_done(self, key: str) -> bool:
        return key in self.data["done"]

    def record(self, key: str, **info) -> None:
        self.data["done"][key] = {"at": datetime.now(timezone.utc).isoformat(), **info}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.replace(tmp, self.path)
