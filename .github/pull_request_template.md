## What and why

<!-- What does this change, and why? Link any issue. -->

## Add-ons touched

- [ ] Myzone to intervals.icu sync: version bumped in `config.yaml` and `CHANGELOG.md` entry added
- [ ] TrainerRoad Dropbox to intervals.icu: version bumped in `config.yaml` and `CHANGELOG.md` entry added
- [ ] Docs or tooling only (no version bump needed)

## Checks

- [ ] Tests added or updated for the change
- [ ] `ruff check .`, `ruff format --check .` and `pytest` pass locally
- [ ] No real personal data (HAR files, CSV/FIT exports, tokens) is committed
- [ ] Never deletes intervals.icu activities (updates go onto the existing activity), except the Myzone add-on's own untouched late duplicates

## How it was tested

<!-- Unit tests, a dry run on Home Assistant, etc. -->
