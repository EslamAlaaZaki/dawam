#!/usr/bin/env python3
"""The PR's title prefix decides the version change (`.claude/rules/versioning.md`).

In CI the title comes from the pull_request event (GITHUB_EVENT_PATH) and the base version
from `git show origin/main:backend/src/dawam/__init__.py`. To try it by hand:

    python scripts/check_version.py --title "feat: x" --base-version 1.4.0
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import versioning
from versioning import INIT, Version

PREFIXES = ("feat", "fix", "ui", "perf", "docs", "test", "ci")
_TITLE = re.compile(rf"^({'|'.join(PREFIXES)})(!)?:\s*\S")
_BUMP = {"feat": "minor", "fix": "patch", "ui": "patch", "perf": "patch"}


def expected_bump(title: str) -> tuple[str, str | None] | None:
    """(the prefix as written, the bump or None for no change), or None: no known prefix."""
    match = _TITLE.match(title.strip())
    if match is None:
        return None
    prefix, bang = match.group(1), match.group(2)
    if bang:
        return f"{prefix}!:", "major"
    return f"{prefix}:", _BUMP.get(prefix)


def check(title: str, base_version: str, root: Path = versioning.ROOT) -> tuple[bool, str]:
    parsed = expected_bump(title)
    if parsed is None:
        known = ", ".join(f"`{p}:`" for p in PREFIXES[:-1]) + f" or `{PREFIXES[-1]}:`"
        return False, f"The title has no prefix. Start it with {known}."
    prefix, bump = parsed
    base = Version.parse(base_version)
    found = versioning.versions_in(root)
    missing = [n for n, count in versioning.EXPECTED_COUNTS.items() if len(found[n]) != count]
    if missing:
        return False, f"No version found in {', '.join(missing)}. Is the file's format changed?"
    values = {v for versions in found.values() for v in versions}
    if len(values) != 1:
        listing = "; ".join(f"{name}: {', '.join(vs)}" for name, vs in found.items())
        return False, f"The version files disagree ({listing}). Run `scripts/bump_version.py`."
    current = Version.parse(next(iter(values)))
    wanted = base.bumped(bump) if bump else base
    if current != wanted:
        if bump:
            return False, (
                f"`{prefix}` needs a {bump} change ({wanted}), but the version is {current}. "
                f"Run `scripts/bump_version.py {bump}`."
            )
        return False, (
            f"`{prefix}` needs no version change, but the version is {current} "
            f"(main has {base}). Put it back to {base}."
        )
    if bump is None:
        return True, f"`{prefix}` → no version change. Version stays {base}."
    if not versioning.changelog_has(root, str(current)):
        return False, f"`CHANGELOG.md` has no section for {current}."
    return True, (
        f"`{prefix}` → {bump}. Version {base} → {current}, {len(found)} files agree, changelog section found."
    )


def _title_from_event(path: str) -> str:
    event = json.loads(Path(path).read_text(encoding="utf-8"))
    return event["pull_request"]["title"]


def _base_version() -> str:
    shown = subprocess.run(
        ["git", "show", f"origin/main:{INIT}"], capture_output=True, text=True, check=True
    ).stdout
    match = re.search(r'^__version__ = "([^"]+)"', shown, re.MULTILINE)
    if match is None:
        raise SystemExit(f"No __version__ in origin/main:{INIT}")
    return match.group(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--title", help="the PR title (default: from GITHUB_EVENT_PATH)")
    parser.add_argument("--base-version", help="main's version (default: from origin/main)")
    parser.add_argument("--root", type=Path, default=versioning.ROOT)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")  # the messages use → and ✓ (Windows consoles)
    title = args.title
    if title is None:
        event = os.environ.get("GITHUB_EVENT_PATH")
        if not event:
            parser.error("give --title, or run in a pull_request event (GITHUB_EVENT_PATH)")
        title = _title_from_event(event)
    ok, message = check(title, args.base_version or _base_version(), args.root)
    print(("✓ " if ok else "✕ ") + message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
