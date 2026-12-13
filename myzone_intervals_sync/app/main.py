"""Entry point: discovery mode, or a sync every poll_interval_minutes, plus on-demand syncs
asked for by Home Assistant through the add-on's stdin (hassio.addon_stdin)."""

from __future__ import annotations

import json
import logging
import os
import queue
import signal
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import browser, myzone, stages
from .config import Config
from .intervals import Intervals
from .state import State
from .sync import SETTLE, _span, run_once

log = logging.getLogger("myzone_sync")


def run_discovery(cfg: Config) -> None:
    out = Path(cfg.share_dir) / "discovery"
    jobs: list[tuple] = []
    if cfg.myzone_email:
        jobs.append(
            (
                "myzone",
                myzone.LOGIN_URL,
                cfg.myzone_email,
                cfg.myzone_password,
                myzone.DISCOVERY_PAGES,
                myzone.DISCOVERY_CLICKS,
            )
        )
    if cfg.stages_email:
        jobs.append(
            (
                "stages",
                stages.LOGIN_URL,
                cfg.stages_email,
                cfg.stages_password,
                stages.DISCOVERY_PAGES,
                ("Workouts", "History"),
            )
        )
    with browser.browser(Path(cfg.data_dir) / "browser-state.json") as ctx:
        for name, url, email, password, pages, clicks in jobs:
            log.info("Discovery for %s: starting", name)
            try:  # one site failing must not stop the other
                browser.discover(ctx, name, url, email, password, pages, out, click_texts=clicks)
            except Exception:
                log.exception("Discovery for %s failed", name)
    log.info("Discovery finished. Send the files in %s to Claude.", out)


def _version() -> str:
    try:
        for line in (Path(__file__).resolve().parents[1] / "config.yaml").read_text().splitlines():
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "unknown"


# Other people's libraries chatter at DEBUG ("Starting new HTTPS connection", "Using selector"),
# which floods the Home Assistant log viewer. They only show warnings, whatever log_level is.
NOISY = ("urllib3", "asyncio", "requests", "charset_normalizer", "playwright")


def quiet_libraries() -> None:
    for name in NOISY:
        logging.getLogger(name).setLevel(logging.WARNING)


def exit_on_sigterm() -> None:
    """Home Assistant stops an add-on by sending SIGTERM. Python runs as PID 1 in the container
    (init: false), and PID 1 ignores SIGTERM unless it sets a handler, so Docker had to kill it
    after its timeout and Home Assistant reported the stop as an error. Exit cleanly instead;
    SystemExit unwinds through the browser's context manager, so Chromium is closed too."""

    def _stop(signum: int, _frame: object) -> None:
        log.info("Stopping (%s from Home Assistant)", signal.Signals(signum).name)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)


def main() -> None:
    exit_on_sigterm()
    print(f"Myzone to intervals.icu sync {_version()}: starting", flush=True)
    cfg = Config.load()
    # Same setup as the TrainerRoad add-on, whose INFO lines show up in Home Assistant:
    # stdout, line by line, replacing any handler set up earlier.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO), handlers=[handler], force=True)
    quiet_libraries()
    log.info("Myzone to intervals.icu sync version %s starting (discovery=%s)", _version(), cfg.discovery)
    if cfg.discovery:
        run_discovery(cfg)
        if not Path("/data/options.json").exists():
            return  # run by hand outside Home Assistant: just exit
        log.info("Turn discovery off and restart the add-on to start syncing.")
        while True:
            time.sleep(3600)
    icu = Intervals(cfg.intervals_athlete_id, cfg.intervals_api_key)
    log.info(
        "Sync mode: dry_run=%s, backfill_from=%s, recheck_days=%s, every %s min",
        cfg.dry_run,
        cfg.backfill_from or f"{cfg.backfill_days} days ago",
        cfg.recheck_days,
        cfg.poll_interval_minutes,
    )
    triggers = Triggers()
    triggers.start()
    next_run = time.monotonic()  # first scheduled run straight away (after quiet hours)
    while True:
        request = triggers.wait(max(0.0, next_run - time.monotonic()))
        if request is None:  # the scheduled run is due
            wait = quiet_wait(cfg.quiet_hours, datetime.now(ZoneInfo(cfg.timezone)))
            if wait:
                log.info(
                    "Quiet hours (%s): next run at %s",
                    cfg.quiet_hours,
                    (datetime.now(ZoneInfo(cfg.timezone)) + wait).strftime("%H:%M"),
                )
                next_run = time.monotonic() + wait.total_seconds()
                continue  # an on-demand request still wakes it up
            settle = SETTLE
        else:  # asked for: runs even in quiet hours
            settle = request.settle
            log.info("On-demand sync requested from Home Assistant (settle %s)", _span(settle))
        try:
            with browser.browser(Path(cfg.data_dir) / "browser-state.json") as ctx:
                run_once(cfg, icu, ctx, State(cfg.state_file), settle=settle)
        except Exception:  # keep the add-on alive across transient failures
            log.exception("Sync run failed")
        next_run = time.monotonic() + cfg.poll_interval_minutes * 60


class Request:
    """An on-demand sync. settle: how long after a session ends before it is acted on."""

    def __init__(self, settle: timedelta = timedelta(0)):
        self.settle = settle

    def __repr__(self) -> str:
        return f"Request(settle={self.settle})"


def parse_request(raw: bytes) -> Request | None:
    """What hassio.addon_stdin sent. Any input asks for a sync now; a JSON object may set
    settle_minutes (default 0). Blank input is ignored."""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        data = text
    if isinstance(data, dict):
        try:
            mins = max(0, int(data.get("settle_minutes", 0)))
        except (TypeError, ValueError):
            log.warning("On-demand sync: ignoring settle_minutes=%r (not a number)", data.get("settle_minutes"))
            mins = 0
        return Request(timedelta(minutes=mins))
    return Request()


class Triggers:
    """Reads stdin in a background thread. Home Assistant writes to it with the
    hassio.addon_stdin action (config.yaml: stdin: true). Outside Home Assistant, typing a line
    such as "sync" in the terminal does the same."""

    def __init__(self, fd: int = 0):
        self.fd = fd
        self.q: queue.Queue[Request] = queue.Queue()

    def start(self) -> None:
        threading.Thread(target=self._read, name="stdin-triggers", daemon=True).start()

    def _read(self) -> None:
        while True:
            try:
                raw = os.read(self.fd, 65536)
            except OSError:
                return
            if not raw:  # no stdin attached (EOF): scheduled runs only
                return
            req = parse_request(raw)
            if req is not None:
                self.q.put(req)

    def wait(self, timeout: float) -> Request | None:
        """The next on-demand request, or None once timeout seconds pass without one.
        Requests that pile up while a sync runs become one run (the shortest settle wins)."""
        try:
            req = self.q.get(timeout=timeout) if timeout > 0 else self.q.get_nowait()
        except queue.Empty:
            return None
        while True:
            try:
                more = self.q.get_nowait()
            except queue.Empty:
                return req
            if more.settle < req.settle:
                req = more


def quiet_wait(spec: str, now: datetime) -> timedelta | None:
    """Time left until quiet hours ("00:00-05:50", local time) end, or None outside them.
    A range like "23:00-06:00" wraps past midnight."""
    try:
        a, b = [datetime.strptime(x.strip(), "%H:%M").time() for x in (spec or "").split("-")]
    except ValueError:
        return None
    t = now.time()
    inside = a <= t < b if a <= b else (t >= a or t < b)
    if not inside:
        return None
    end = now.replace(hour=b.hour, minute=b.minute, second=0, microsecond=0)
    if end <= now:
        end += timedelta(days=1)
    return end - now


if __name__ == "__main__":
    main()
