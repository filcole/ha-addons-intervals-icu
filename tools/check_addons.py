"""Repo checks for the Home Assistant add-ons, run in CI.

  python tools/check_addons.py                  # basic checks on every add-on
  python tools/check_addons.py --base origin/main   # also: version bumped where files changed

Home Assistant only rebuilds an add-on when its version changes, so any change to an
add-on's files must bump `version` in its config.yaml, and the new version needs a
CHANGELOG.md entry. Two exceptions: Markdown docs (no rebuild needed), and changes that only
touch requirements*.txt (e.g. Dependabot): those ride along with the add-on's next release.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
VERSION = re.compile(r"^\d+\.\d+\.\d+$")
# Changes to these don't need a rebuild, so don't need a version bump.
NO_BUMP_SUFFIXES = (".md",)
# A change to only these (dependency updates) doesn't need its own release either.
DEPS_ONLY = re.compile(r"(^|/)requirements[^/]*\.txt$")


def addons() -> list[Path]:
    return sorted(p.parent for p in ROOT.glob("*/config.yaml"))


def _vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.split("."))


def check_addon(d: Path) -> list[str]:
    errors = []
    cfg = yaml.safe_load((d / "config.yaml").read_text())
    version = cfg.get("version")
    if not isinstance(version, str) or not VERSION.match(version):
        errors.append(f"{d.name}: version must be a quoted X.Y.Z string, got {version!r}")
    if cfg.get("slug") != d.name:
        errors.append(f"{d.name}: slug {cfg.get('slug')!r} should match the folder name")
    if not (d / "Dockerfile").exists():
        errors.append(f"{d.name}: no Dockerfile")
    missing = set(cfg.get("options") or {}) - set(cfg.get("schema") or {})
    if missing:
        errors.append(f"{d.name}: options without a schema entry: {', '.join(sorted(missing))}")
    changelog = d / "CHANGELOG.md"
    if not changelog.exists() or f"## {version}" not in changelog.read_text():
        errors.append(f"{d.name}: CHANGELOG.md has no '## {version}' entry")
    return errors


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def check_bump(d: Path, base: str) -> list[str]:
    changed = [
        f
        for f in _git("diff", "--name-only", f"{base}...HEAD", "--", d.name).split()
        if not f.endswith(NO_BUMP_SUFFIXES)
    ]
    if not changed:
        return []
    if all(DEPS_ONLY.search(f) for f in changed):
        print(f"{d.name}: dependency-only change ({', '.join(changed)}); no version bump needed")
        return []
    try:
        old = yaml.safe_load(_git("show", f"{base}:{d.name}/config.yaml")).get("version")
    except subprocess.CalledProcessError:
        return []  # new add-on
    new = yaml.safe_load((d / "config.yaml").read_text()).get("version")
    if str(new) == str(old):
        return [
            f"{d.name}: files changed ({', '.join(changed[:5])}) but version is still {old}. "
            "Bump version in config.yaml (and add a CHANGELOG.md entry) so Home Assistant rebuilds it."
        ]
    if VERSION.match(str(new)) and VERSION.match(str(old)) and _vtuple(str(new)) < _vtuple(str(old)):
        return [f"{d.name}: version went down ({old} -> {new})"]
    return []


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", help="git ref to compare against for the version-bump check")
    args = ap.parse_args()
    errors = []
    for d in addons():
        errors += check_addon(d)
        if args.base:
            errors += check_bump(d, args.base)
    for e in errors:
        print(f"::error::{e}")
    if not errors:
        print(f"OK: {', '.join(d.name for d in addons())}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
