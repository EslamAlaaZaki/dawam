"""The version DAWAM holds in several files, shared by `bump_version.py` and `check_version.py`.

The rule is in `.claude/rules/versioning.md`. Standard library only, so CI runs it without
installing anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PYPROJECT = "backend/pyproject.toml"
INIT = "backend/src/dawam/__init__.py"
PACKAGE_JSON = "frontend/package.json"
PACKAGE_LOCK = "frontend/package-lock.json"
UV_LOCK = "backend/uv.lock"
CHANGELOG = "CHANGELOG.md"

_VERSION = r"\d+\.\d+\.\d+"
_PYPROJECT_RE = re.compile(rf'^(version = ")({_VERSION})(")', re.MULTILINE)
_INIT_RE = re.compile(rf'^(__version__ = ")({_VERSION})(")', re.MULTILINE)
_JSON_RE = re.compile(rf'^(  "version": ")({_VERSION})(")', re.MULTILINE)
# In package-lock.json the root package's second field sits under `packages` -> `""`.
_LOCK_ROOT_RE = re.compile(
    rf'^(    "": \{{\n      "name": "[^"]+",\n      "version": ")({_VERSION})(")',
    re.MULTILINE,
)
# uv.lock lists DAWAM itself too (`name = "dawam"`), so `uv sync --locked` keeps working.
_UV_LOCK_RE = re.compile(rf'^(name = "dawam"\nversion = ")({_VERSION})(")', re.MULTILINE)


@dataclass(frozen=True)
class Version:
    major: int
    minor: int
    patch: int

    @classmethod
    def parse(cls, text: str) -> Version:
        match = re.fullmatch(_VERSION, text.strip())
        if match is None:
            raise ValueError(f"Not a version (X.Y.Z): {text!r}")
        return cls(*(int(part) for part in text.strip().split(".")))

    def bumped(self, kind: str) -> Version:
        if kind == "major":
            return Version(self.major + 1, 0, 0)
        if kind == "minor":
            return Version(self.major, self.minor + 1, 0)
        if kind == "patch":
            return Version(self.major, self.minor, self.patch + 1)
        raise ValueError(f"Unknown bump {kind!r}: use major, minor or patch.")

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"


def _read(root: Path, name: str) -> str:
    return (root / name).read_text(encoding="utf-8")


# How many places each file holds the version in (the lock file has the package's two).
EXPECTED_COUNTS = {PYPROJECT: 1, INIT: 1, PACKAGE_JSON: 1, UV_LOCK: 1, PACKAGE_LOCK: 2}


def versions_in(root: Path = ROOT) -> dict[str, list[str]]:
    """Every version the files hold, by file: the lock file holds two."""
    found: dict[str, list[str]] = {}
    for name, pattern in ((PYPROJECT, _PYPROJECT_RE), (INIT, _INIT_RE), (PACKAGE_JSON, _JSON_RE)):
        found[name] = [m.group(2) for m in pattern.finditer(_read(root, name))][:1]
    found[UV_LOCK] = [m.group(2) for m in _UV_LOCK_RE.finditer(_read(root, UV_LOCK))][:1]
    lock = _read(root, PACKAGE_LOCK)
    found[PACKAGE_LOCK] = [m.group(2) for m in _JSON_RE.finditer(lock)][:1] + [
        m.group(2) for m in _LOCK_ROOT_RE.finditer(lock)
    ]
    return found


def rewrite(root: Path, new: Version) -> None:
    """Write ``new`` to every place that holds the version."""
    for name, pattern in (
        (PYPROJECT, _PYPROJECT_RE),
        (INIT, _INIT_RE),
        (PACKAGE_JSON, _JSON_RE),
        (PACKAGE_LOCK, _JSON_RE),
        (PACKAGE_LOCK, _LOCK_ROOT_RE),
        (UV_LOCK, _UV_LOCK_RE),
    ):
        text = _read(root, name)
        text, count = pattern.subn(lambda m: f"{m.group(1)}{new}{m.group(3)}", text, count=1)
        if count != 1:
            raise ValueError(f"No version found in {name}.")
        (root / name).write_text(text, encoding="utf-8", newline="")


def changelog_has(root: Path, version: str) -> bool:
    return (
        re.search(rf"^## {re.escape(version)}\b", _read(root, CHANGELOG), re.MULTILINE) is not None
    )
