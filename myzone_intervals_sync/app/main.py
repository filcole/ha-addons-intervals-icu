"""Entry point: discovery mode, or a sync every poll_interval_minutes."""
from __future__ import annotations

import logging
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from . import browser, myzone, stages
from .config import Config
from .intervals import Intervals
from .state import State
from .sync import run_once

log = logging.getLogger("myzone_sync")


def run_discovery(cfg: Config) -> None:
    out = Path(cfg.share_dir) / "discovery"
    jobs = []
    if cfg.myzone_email:
        jobs.append(("myzone", myzone.LOGIN_URL, cfg.myzone_email, cfg.myzone_password,
                     myzone.DISCOVERY_PAGES, myzone.DISCOVERY_CLICKS))
    if cfg.stages_email:
        jobs.append(("stages", stages.LOGIN_URL, cfg.stages_email, cfg.stages_password,
                     stages.DISCOVERY_PAGES, ("Workouts", "History")))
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


def main() -> None:
    print(f"Myzone to intervals.icu sync {_version()}: starting", flush=True)
    cfg = Config.load()
    # Same setup as the TrainerRoad add-on, whose INFO lines show up in Home Assistant:
    # stdout, line by line, replacing any handler set up earlier.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=getattr(logging, cfg.log_level.upper(), logging.INFO),
                        handlers=[handler], force=True)
    log.info("Myzone to intervals.icu sync version %s starting (discovery=%s)", _version(), cfg.discovery)
    if cfg.discovery:
        run_discovery(cfg)
        if not Path("/data/options.json").exists():
            return  # run by hand outside Home Assistant: just exit
        log.info("Turn discovery off and restart the add-on to start syncing.")
        while True:
            time.sleep(3600)
    icu = Intervals(cfg.intervals_athlete_id, cfg.intervals_api_key)
    log.info("Sync mode: dry_run=%s, backfill_from=%s, recheck_days=%s, every %s min",
             cfg.dry_run, cfg.backfill_from or f"{cfg.backfill_days} days ago", cfg.recheck_days,
             cfg.poll_interval_minutes)
    while True:
        try:
            with browser.browser(Path(cfg.data_dir) / "browser-state.json") as ctx:
                run_once(cfg, icu, ctx, State(cfg.state_file))
        except Exception:  # keep the add-on alive across transient failures
            log.exception("Sync run failed")
        time.sleep(cfg.poll_interval_minutes * 60)


if __name__ == "__main__":
    main()
