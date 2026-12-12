#!/usr/bin/env python3
"""Bump DAWAM's version: `python scripts/bump_version.py major|minor|patch`.

Writes the new version to every file that holds it (backend/pyproject.toml,
backend/src/dawam/__init__.py, frontend/package.json and the root package's two fields in
frontend/package-lock.json), adds `## X.Y.Z — YYYY-MM-DD` at the top of CHANGELOG.md, and
prints the old and new version. The lines under the heading are written by hand, for users.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import versioning
from versioning import CHANGELOG, INIT, Version


def bump(
    kind: str, root: Path = versioning.ROOT, today: date | None = None
) -> tuple[Version, Version]:
    old = Version.parse(versioning.versions_in(root)[INIT][0])
    new = old.bumped(kind)
    versioning.rewrite(root, new)
    path = root / CHANGELOG
    text = path.read_text(encoding="utf-8")
    heading = f"## {new} — {(today or date.today()).isoformat()}\n"
    head = "# Changelog\n"
    if text.startswith(head):
        text = head + "\n" + heading + "\n" + text[len(head) :].lstrip("\n")
    else:
        text = head + "\n" + heading + "\n" + text
    path.write_text(text, encoding="utf-8", newline="")
    return old, new


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("major", "minor", "patch"):
        print("Usage: python scripts/bump_version.py major|minor|patch", file=sys.stderr)
        return 2
    old, new = bump(argv[1])
    print(f"Version {old} -> {new}. Write the lines for {new} in {CHANGELOG}.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
