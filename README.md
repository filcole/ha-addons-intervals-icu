# Phil's intervals.icu sync add-ons

A Home Assistant app (add-on) repository with two independent add-ons. Add this
repository once in Home Assistant (**Settings > Apps > App store > ⋮ > Repositories**,
paste `https://github.com/filcole/ha-addons-intervals-icu`), then install either or both.

| Add-on | Folder | What it does |
|---|---|---|
| TrainerRoad Dropbox to intervals.icu | `trainerroad_dropbox_intervals/` | Uploads TrainerRoad `.fit` files from Dropbox to intervals.icu. Moved here from `filcole/Trainerroad-Dropbox-to-Intervals.icu`; see its own README. |
| Myzone to intervals.icu sync | `myzone_intervals_sync/` | Adds Myzone heart rate to activities that lack it (e.g. Stages cycle classes) and creates Myzone-only sessions (Blaze, yoga, Pilates). See `myzone_intervals_sync/DOCS.md`. |

Each add-on has its own image, options, state and logs, so a problem in one doesn't stop the other.

## Development

[![CI](https://github.com/filcole/ha-addons-intervals-icu/actions/workflows/ci.yml/badge.svg)](https://github.com/filcole/ha-addons-intervals-icu/actions/workflows/ci.yml)

Changes go through pull requests; CI runs lint, format, type checks, tests and add-on checks.
See [CONTRIBUTING.md](CONTRIBUTING.md).

```
pip install -r requirements-dev.txt
ruff check . && ruff format --check . && pytest
```

Research behind the Myzone design: `docs/research.md`.
