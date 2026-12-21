# Contributing

All changes go through a pull request into `main`. `main` is protected: no direct pushes,
and a PR can only merge once every CI check passes.

## Workflow

1. Branch from the latest `main` (for example `feature/stages-retry` or `fix/empty-csv`).
2. Make the change, with tests.
3. If you changed anything in an add-on folder other than Markdown docs or requirements files, **bump its version**
   in `config.yaml` and add a `## X.Y.Z` entry at the top of its `CHANGELOG.md`.
   Home Assistant only rebuilds an add-on when its version changes.
4. Run the checks locally (below), push the branch and open a PR. Fill in the template.
5. Merge once CI is green. Squash merge keeps `main` to one commit per change.
6. In Home Assistant: **Settings > Add-ons > Add-on Store > ⋮ > Check for updates**, then
   update the add-on.

## Running the checks locally

```sh
python3.12 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

ruff check .                 # lint (ruff check --fix . fixes most things)
ruff format .                # format
pytest                       # tests for both add-ons
(cd myzone_intervals_sync && mypy --config-file ../pyproject.toml app)
(cd trainerroad_dropbox_intervals/app && mypy --config-file ../../pyproject.toml sync.py)
python tools/check_addons.py --base origin/main   # version bump + CHANGELOG
```

## What CI checks

| Check            | What it runs                                                          |
|------------------|-----------------------------------------------------------------------|
| Lint and format  | `ruff check` and `ruff format --check` (config in `pyproject.toml`)   |
| Type check       | `mypy` on each add-on and `tools/`                                    |
| Tests            | `pytest` (both add-ons, under `tests/`)                               |
| Add-on checks    | `tools/check_addons.py` (version bump, CHANGELOG, config sanity) and the Home Assistant add-on linter |

## House rules

- Never commit real personal data: HAR captures, Myzone CSVs, FIT files, tokens, `options.json`
  or `state.json`. Test fixtures under `tests/**/data/` must be synthetic.
- The sync never deletes your intervals.icu activities, with two exceptions. If `strava_copy` is
  set to `delete` (it is not by default), the TrainerRoad add-on deletes the Strava copy of a ride
  it uploaded, once the upload is there with its power data. And a heart-rate-only
  workout the Myzone add-on created itself, untouched, that a late activity (Coros, manual
  entry...) has since turned up for, within 48 hours, is deleted. Updates are file uploads onto the existing
  activity, keeping its id, name, RPE, gear and comments.
- Dependabot opens monthly grouped PRs for GitHub Actions, pip and Docker. A change that only
  touches `requirements*.txt` needs no version bump: it is picked up when the add-on's next
  version is released. A Dockerfile change (base image) still needs a bump. Playwright is
  pinned to the Docker base image tag and is updated by hand, both together.
