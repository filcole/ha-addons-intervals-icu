"""Entry point: run a sync, then sleep for the poll interval. Sync logic lands in step 2."""
import logging
import time

from . import config

log = logging.getLogger("myzone_sync")


def run_once(cfg: config.Config) -> None:
    log.info("Sync run (dry_run=%s, backfill_days=%s): not implemented yet",
             cfg.dry_run, cfg.backfill_days)


def main() -> None:
    cfg = config.load()
    logging.basicConfig(level=cfg.log_level.upper(),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    while True:
        try:
            run_once(cfg)
        except Exception:  # keep the app alive across transient failures
            log.exception("Sync run failed")
        time.sleep(cfg.poll_interval_minutes * 60)


if __name__ == "__main__":
    main()
