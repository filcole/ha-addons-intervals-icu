"""Remember what has been done, so nothing is uploaded or changed twice."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


class State:
    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict[str, Any] = {"done": {}, "schema": 2}
        if self.path.exists():
            self.data = json.loads(self.path.read_text())
        if self.data.get("schema", 1) < 2:
            # Before 0.7.1 dry runs saved their skips. Nothing has run live yet, so drop them
            # (skips are re-checked every run anyway) and save the cleaned file.
            self.data["done"] = {k: v for k, v in self.data["done"].items() if v.get("result") != "skipped"}
            self.data["schema"] = 2
            self.save()

    def is_done(self, key: str) -> bool:
        return key in self.data["done"]

    def record(self, key: str, **info) -> None:
        self.data["done"][key] = {"at": datetime.now(UTC).isoformat(), **info}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        os.replace(tmp, self.path)
