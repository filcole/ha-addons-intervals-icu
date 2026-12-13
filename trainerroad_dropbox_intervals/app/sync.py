"""Sync TrainerRoad .fit files from Dropbox to intervals.icu.

Lists a Dropbox folder, downloads any .fit file not seen before and uploads it
to intervals.icu. State is kept in a JSON file so nothing is uploaded twice.
On the very first run only files from the last N days (default 7) are
uploaded; older files are recorded as skipped.

sync_once() does one pass and is safe to call from a poll loop now, or from a
Dropbox webhook handler later.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import tempfile
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

log = logging.getLogger("tr-sync")

DROPBOX_TOKEN_URL = "https://api.dropboxapi.com/oauth2/token"
DROPBOX_LIST_URL = "https://api.dropboxapi.com/2/files/list_folder"
DROPBOX_CONTINUE_URL = "https://api.dropboxapi.com/2/files/list_folder/continue"
DROPBOX_DOWNLOAD_URL = "https://content.dropboxapi.com/2/files/download"
DROPBOX_LATEST_CURSOR_URL = "https://api.dropboxapi.com/2/files/list_folder/get_latest_cursor"
DROPBOX_LONGPOLL_URL = "https://notify.dropboxapi.com/2/files/list_folder/longpoll"
LONGPOLL_MAX_SECONDS = 300  # Dropbox allows 480, but its gateway sometimes 504s on long waits
INTERVALS_BASE = "https://intervals.icu/api/v1"

FIT_SUFFIXES = (".fit", ".fit.gz")
MAX_ATTEMPTS = 5
TIMEOUT = 60


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------


@dataclass
class Config:
    intervals_athlete_id: str
    intervals_api_key: str
    dropbox_app_key: str
    dropbox_app_secret: str
    dropbox_refresh_token: str
    dropbox_folder: str = "/Apps/TrainerRoad"
    poll_interval_hours: float = 6.0
    backfill_days: int = 7
    realtime: bool = True
    state_file: str = "/data/state.json"
    log_level: str = "INFO"

    @classmethod
    def load(cls, options_path: str | None = None) -> Config:
        """Load from a Home Assistant options.json if present, else env vars."""
        data: dict[str, Any] = {}
        path = options_path or os.environ.get("OPTIONS_FILE", "/data/options.json")
        if path and Path(path).is_file():
            data = json.loads(Path(path).read_text())
        env_map = {
            "intervals_athlete_id": "INTERVALS_ATHLETE_ID",
            "intervals_api_key": "INTERVALS_API_KEY",
            "dropbox_app_key": "DROPBOX_APP_KEY",
            "dropbox_app_secret": "DROPBOX_APP_SECRET",
            "dropbox_refresh_token": "DROPBOX_REFRESH_TOKEN",
            "dropbox_folder": "DROPBOX_FOLDER",
            "poll_interval_hours": "POLL_INTERVAL_HOURS",
            "backfill_days": "BACKFILL_DAYS",
            "realtime": "REALTIME",
            "state_file": "STATE_FILE",
            "log_level": "LOG_LEVEL",
        }
        for key, env in env_map.items():
            if env in os.environ and os.environ[env] != "":
                data[key] = os.environ[env]
        missing = [
            k
            for k in (
                "intervals_athlete_id",
                "intervals_api_key",
                "dropbox_app_key",
                "dropbox_app_secret",
                "dropbox_refresh_token",
            )
            if not data.get(k)
        ]
        if missing:
            raise SystemExit(f"Missing required settings: {', '.join(missing)}")
        cfg = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        cfg.poll_interval_hours = float(cfg.poll_interval_hours)
        cfg.backfill_days = int(cfg.backfill_days)
        if isinstance(cfg.realtime, str):
            cfg.realtime = cfg.realtime.strip().lower() in ("1", "true", "yes", "on")
        folder = cfg.dropbox_folder.strip().rstrip("/")
        cfg.dropbox_folder = "" if folder in ("", "/") else (folder if folder.startswith("/") else "/" + folder)
        return cfg


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------


class State:
    """JSON state: which Dropbox files have been handled.

    files: {dropbox_id: {path, content_hash, status, attempts, ...}}
    status is one of: uploaded, skipped_backfill, failed.
    A file is also treated as done if its content_hash matches a file already
    uploaded (handles TrainerRoad re-saving the same ride under a new id).
    """

    def __init__(self, path: str):
        self.path = Path(path)
        self.data: dict[str, Any] = {"initialised": False, "files": {}}
        if self.path.is_file():
            self.data = json.loads(self.path.read_text())
            self.data.setdefault("files", {})
            self.data.setdefault("initialised", False)

    @property
    def initialised(self) -> bool:
        return bool(self.data.get("initialised"))

    @initialised.setter
    def initialised(self, value: bool) -> None:
        self.data["initialised"] = value

    @property
    def files(self) -> dict[str, dict[str, Any]]:
        return self.data["files"]

    def is_done(self, file_id: str, content_hash: str | None) -> bool:
        rec = self.files.get(file_id)
        if rec and rec.get("status") in ("uploaded", "skipped_backfill", "failed"):
            return True
        if content_hash:
            for r in self.files.values():
                if r.get("content_hash") == content_hash and r.get("status") == "uploaded":
                    return True
        return False

    def record(self, file_id: str, **fields: Any) -> None:
        rec = self.files.setdefault(file_id, {})
        rec.update(fields)
        rec["updated_at"] = _now().isoformat()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".state-", suffix=".json")
        with os.fdopen(fd, "w") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------
# Dropbox
# --------------------------------------------------------------------------


class CursorReset(Exception):
    """The Dropbox cursor is no longer valid; get a new one."""


class Dropbox:
    def __init__(self, app_key: str, app_secret: str, refresh_token: str, session: requests.Session | None = None):
        self.app_key = app_key
        self.app_secret = app_secret
        self.refresh_token = refresh_token
        self.http = session or requests.Session()
        self._token: str | None = None
        self._token_expiry = 0.0

    def _access_token(self) -> str:
        if self._token and time.time() < self._token_expiry - 60:
            return self._token
        r = self.http.post(
            DROPBOX_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            },
            auth=(self.app_key, self.app_secret),
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Dropbox token refresh failed: {r.status_code} {r.text}")
        body = r.json()
        self._token = body["access_token"]
        self._token_expiry = time.time() + int(body.get("expires_in", 14400))
        return self._token

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._access_token()}"}

    def list_files(self, folder: str) -> list[dict[str, Any]]:
        """All file entries under folder (recursive)."""
        r = self.http.post(
            DROPBOX_LIST_URL,
            headers=self._headers(),
            json={
                "path": folder,
                "recursive": True,
                "limit": 2000,
            },
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Dropbox list_folder failed for '{folder}': {r.status_code} {r.text}")
        body = r.json()
        entries = list(body.get("entries", []))
        while body.get("has_more"):
            r = self.http.post(
                DROPBOX_CONTINUE_URL, headers=self._headers(), json={"cursor": body["cursor"]}, timeout=TIMEOUT
            )
            if r.status_code != 200:
                raise RuntimeError(f"Dropbox list_folder/continue failed: {r.status_code} {r.text}")
            body = r.json()
            entries.extend(body.get("entries", []))
        return [e for e in entries if e.get(".tag") == "file"]

    def latest_cursor(self, folder: str) -> str:
        r = self.http.post(
            DROPBOX_LATEST_CURSOR_URL,
            headers=self._headers(),
            json={
                "path": folder,
                "recursive": True,
            },
            timeout=TIMEOUT,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Dropbox get_latest_cursor failed: {r.status_code} {r.text}")
        return r.json()["cursor"]

    def longpoll(self, cursor: str, timeout: int) -> dict[str, Any]:
        """Block until the folder changes or timeout (30-480s). No auth needed.

        Returns {"changes": bool, "backoff": int?}. Raises CursorReset if the
        cursor has expired.
        """
        timeout = max(30, min(LONGPOLL_MAX_SECONDS, int(timeout)))
        r = self.http.post(DROPBOX_LONGPOLL_URL, json={"cursor": cursor, "timeout": timeout}, timeout=timeout + 90)
        if r.status_code == 409 and "reset" in r.text:
            raise CursorReset(r.text)
        if r.status_code in (502, 503, 504):
            # Dropbox's gateway gave up waiting; nothing is wrong, just poll again.
            log.debug("Dropbox longpoll returned %s; polling again", r.status_code)
            return {"changes": False, "backoff": 5}
        if r.status_code != 200:
            raise RuntimeError(f"Dropbox longpoll failed: {r.status_code} {r.text}")
        return r.json()

    def download(self, file_id: str) -> bytes:
        headers = self._headers()
        headers["Dropbox-API-Arg"] = json.dumps({"path": file_id})
        r = self.http.post(DROPBOX_DOWNLOAD_URL, headers=headers, timeout=TIMEOUT)
        if r.status_code != 200:
            raise RuntimeError(f"Dropbox download failed for {file_id}: {r.status_code} {r.text}")
        return r.content


# --------------------------------------------------------------------------
# intervals.icu
# --------------------------------------------------------------------------


class Intervals:
    def __init__(self, athlete_id: str, api_key: str, session: requests.Session | None = None):
        self.athlete_id = athlete_id
        self.auth = ("API_KEY", api_key)
        self.http = session or requests.Session()

    def upload(self, filename: str, content: bytes) -> requests.Response:
        url = f"{INTERVALS_BASE}/athlete/{self.athlete_id}/activities"
        return self.http.post(
            url, auth=self.auth, files={"file": (filename, content, "application/octet-stream")}, timeout=TIMEOUT
        )


# --------------------------------------------------------------------------
# Sync
# --------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _is_fit(entry: dict[str, Any]) -> bool:
    return entry.get("name", "").lower().endswith(FIT_SUFFIXES)


def _file_time(entry: dict[str, Any]) -> datetime | None:
    # client_modified is when TrainerRoad wrote the file; fall back to server time.
    return _parse_time(entry.get("client_modified")) or _parse_time(entry.get("server_modified"))


def _summarise(resp: requests.Response) -> Any:
    try:
        return resp.json()
    except ValueError:
        return resp.text[:2000]


def sync_once(
    cfg: Config, dropbox: Dropbox, intervals: Intervals, state: State, dry_run: bool = False
) -> dict[str, int]:
    """One pass over the Dropbox folder. Returns counts by outcome."""
    counts = {"uploaded": 0, "skipped_backfill": 0, "already_done": 0, "errors": 0}
    entries = sorted(
        (e for e in dropbox.list_files(cfg.dropbox_folder) if _is_fit(e)),
        key=lambda e: _file_time(e) or datetime.min.replace(tzinfo=UTC),
    )
    log.info("Found %d .fit files in Dropbox folder '%s'", len(entries), cfg.dropbox_folder or "/")

    first_run = not state.initialised
    cutoff = _now() - timedelta(days=cfg.backfill_days)
    if first_run:
        log.info(
            "First run: backfilling files since %s, older files are marked skipped",
            cutoff.isoformat(timespec="minutes"),
        )

    for e in entries:
        fid, path, chash = e["id"], e.get("path_display", e["name"]), e.get("content_hash")
        if state.is_done(fid, chash):
            counts["already_done"] += 1
            continue

        ftime = _file_time(e)
        if first_run and ftime and ftime < cutoff:
            state.record(fid, path=path, content_hash=chash, status="skipped_backfill", file_time=ftime.isoformat())
            counts["skipped_backfill"] += 1
            continue

        if dry_run:
            log.info("[dry-run] would upload %s (%s)", path, ftime)
            counts["uploaded"] += 1
            continue

        attempts = int(state.files.get(fid, {}).get("attempts", 0)) + 1
        try:
            content = dropbox.download(fid)
            resp = intervals.upload(e["name"], content)
            body = _summarise(resp)
            if resp.ok:
                # The response shows the activity id(s); if intervals.icu treated it
                # as a duplicate of the Strava copy this is where it shows up.
                log.info("Uploaded %s -> HTTP %s: %s", path, resp.status_code, json.dumps(body))
                state.record(
                    fid,
                    path=path,
                    content_hash=chash,
                    status="uploaded",
                    attempts=attempts,
                    file_time=ftime.isoformat() if ftime else None,
                    http_status=resp.status_code,
                    response=body,
                )
                counts["uploaded"] += 1
            else:
                log.error(
                    "Upload of %s failed (attempt %d) -> HTTP %s: %s",
                    path,
                    attempts,
                    resp.status_code,
                    json.dumps(body),
                )
                status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
                state.record(
                    fid,
                    path=path,
                    content_hash=chash,
                    status=status,
                    attempts=attempts,
                    http_status=resp.status_code,
                    response=body,
                )
                counts["errors"] += 1
        except Exception as exc:  # network errors etc.; retry next pass
            log.exception("Error handling %s (attempt %d): %s", path, attempts, exc)
            status = "failed" if attempts >= MAX_ATTEMPTS else "pending"
            state.record(fid, path=path, content_hash=chash, status=status, attempts=attempts, error=str(exc))
            counts["errors"] += 1
        state.save()  # save after each file so a crash never causes a re-upload

    if not dry_run:
        state.initialised = True
        state.data["last_sync"] = _now().isoformat()
        state.save()
    log.info("Sync done: %s", counts)
    return counts


def version() -> str:
    """The add-on version from config.yaml (copied next to this file in the image, one folder up in the repo)."""
    here = Path(__file__).resolve().parent
    for path in (here / "config.yaml", here.parent / "config.yaml"):
        try:
            for line in path.read_text().splitlines():
                if line.startswith("version:"):
                    return line.split(":", 1)[1].strip().strip('"')
        except OSError:
            continue
    return "unknown"


def main(argv: Iterable[str] | None = None) -> int:
    print(f"TrainerRoad Dropbox to intervals.icu sync {version()}: starting", flush=True)
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--once", action="store_true", help="run a single sync and exit")
    p.add_argument("--dry-run", action="store_true", help="list what would upload; change nothing")
    p.add_argument("--options", help="path to options.json (default /data/options.json)")
    args = p.parse_args(list(argv) if argv is not None else None)

    cfg = Config.load(args.options)
    logging.basicConfig(
        level=getattr(logging, str(cfg.log_level).upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    log.info("TrainerRoad Dropbox to intervals.icu sync version %s starting", version())

    dropbox = Dropbox(cfg.dropbox_app_key, cfg.dropbox_app_secret, cfg.dropbox_refresh_token)
    intervals = Intervals(cfg.intervals_athlete_id, cfg.intervals_api_key)

    def run_sync() -> bool:
        try:
            sync_once(cfg, dropbox, intervals, State(cfg.state_file), dry_run=args.dry_run)
            return True
        except Exception:
            log.exception("Sync pass failed; will retry")
            return False

    if args.once or args.dry_run:
        return 0 if run_sync() else 1

    if cfg.realtime:
        watch(cfg, dropbox, run_sync)
    else:
        while True:
            run_sync()
            log.info("Sleeping %.1f hours", cfg.poll_interval_hours)
            time.sleep(cfg.poll_interval_hours * 3600)
    return 0


def watch(cfg: Config, dropbox: Dropbox, run_sync, settle_seconds: int = 10, max_loops: int | None = None) -> None:
    """Sync whenever Dropbox reports a change, plus a full sync every poll interval.

    Uses Dropbox long-polling, so no inbound connection or public URL is needed.
    The cursor is taken *before* each sync so changes made during a sync are
    picked up on the next round.
    """
    interval = cfg.poll_interval_hours * 3600
    cursor: str | None = None
    next_full = 0.0  # sync immediately on start
    loops = 0
    log.info("Watching Dropbox for changes (full sync every %.1f hours)", cfg.poll_interval_hours)
    while max_loops is None or loops < max_loops:
        loops += 1
        try:
            if time.time() >= next_full:
                cursor = dropbox.latest_cursor(cfg.dropbox_folder)
                run_sync()
                next_full = time.time() + interval
                continue
            if cursor is None:
                cursor = dropbox.latest_cursor(cfg.dropbox_folder)
            res = dropbox.longpoll(cursor, int(next_full - time.time()))
            if res.get("changes"):
                log.info("Dropbox change detected; syncing in %ds", settle_seconds)
                time.sleep(settle_seconds)
                cursor = dropbox.latest_cursor(cfg.dropbox_folder)
                run_sync()
            if res.get("backoff"):
                time.sleep(int(res["backoff"]))
        except CursorReset:
            log.warning("Dropbox cursor expired; doing a full sync")
            cursor, next_full = None, 0.0
        except Exception:
            log.exception("Watch loop error; retrying in 60s")
            cursor = None
            time.sleep(60)


def exit_on_sigterm() -> None:
    """Home Assistant stops an add-on with SIGTERM. Python is PID 1 in the container (init: false,
    run.sh execs it), and PID 1 ignores SIGTERM without a handler, so Docker had to kill it and
    Home Assistant reported the stop as an error. Exit cleanly instead."""

    def _stop(signum: int, _frame: object) -> None:
        log.info("Stopping (%s from Home Assistant)", signal.Signals(signum).name)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)


if __name__ == "__main__":
    exit_on_sigterm()
    sys.exit(main())
