"""The version scripts (`scripts/bump_version.py`, `scripts/check_version.py`): the rule is
`.claude/rules/versioning.md`."""

from __future__ import annotations

import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

import bump_version  # noqa: E402
import check_version  # noqa: E402

import versioning  # noqa: E402

FILES = [
    versioning.PYPROJECT,
    versioning.INIT,
    versioning.PACKAGE_JSON,
    versioning.PACKAGE_LOCK,
    versioning.UV_LOCK,
]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A copy of the files that hold the version, at the repository's version."""
    for name in FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / name, target)
    (tmp_path / "CHANGELOG.md").write_text(
        "# Changelog\n\n## 1.4.0 — 2026-12-12\n- First.\n", encoding="utf-8"
    )
    return tmp_path


def at(root: Path, version: str) -> Path:
    versioning.rewrite(root, versioning.Version.parse(version))
    return root


@pytest.mark.parametrize(
    ("kind", "expected"), [("major", "2.0.0"), ("minor", "1.5.0"), ("patch", "1.4.1")]
)
def test_bump_writes_the_new_version_to_all_the_places(repo: Path, kind: str, expected: str):
    at(repo, "1.4.0")

    old, new = bump_version.bump(kind, repo, today=date(2026, 12, 20))

    assert (str(old), str(new)) == ("1.4.0", expected)
    assert versioning.versions_in(repo) == {
        versioning.PYPROJECT: [expected],
        versioning.INIT: [expected],
        versioning.PACKAGE_JSON: [expected],
        versioning.PACKAGE_LOCK: [expected, expected],
        versioning.UV_LOCK: [expected],
    }
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == (
        f"# Changelog\n\n## {expected} — 2026-12-20\n\n## 1.4.0 — 2026-12-12\n- First.\n"
    )


def test_bump_changes_nothing_else_in_the_lock_file(repo: Path):
    at(repo, "1.4.0")
    before = (repo / versioning.PACKAGE_LOCK).read_text(encoding="utf-8").replace("1.4.0", "X", 2)

    bump_version.bump("minor", repo, today=date(2026, 12, 20))

    after = (repo / versioning.PACKAGE_LOCK).read_text(encoding="utf-8").replace("1.5.0", "X", 2)
    assert after == before


def test_bump_rejects_an_unknown_kind(repo: Path):
    assert bump_version.main(["bump_version.py", "huge"]) == 2


def with_changelog(root: Path, *versions: str) -> None:
    sections = "".join(f"## {v} — 2026-12-20\n- A line.\n\n" for v in versions)
    (root / "CHANGELOG.md").write_text(f"# Changelog\n\n{sections}", encoding="utf-8")


@pytest.mark.parametrize(
    ("title", "version", "bump"),
    [
        ("feat: add a thing", "1.5.0", "minor"),
        ("fix: repair a thing", "1.4.1", "patch"),
        ("ui: new page", "1.4.1", "patch"),
        ("perf: faster", "1.4.1", "patch"),
        ("feat!: rename a field", "2.0.0", "major"),
        ("fix!: drop an endpoint", "2.0.0", "major"),
    ],
)
def test_a_matching_prefix_and_version_passes(repo: Path, title: str, version: str, bump: str):
    at(repo, version)
    with_changelog(repo, version, "1.4.0")

    ok, message = check_version.check(title, "1.4.0", repo)

    prefix = title.split(" ")[0]
    assert ok, message
    assert message == (
        f"`{prefix}` → {bump}. Version 1.4.0 → {version}, 5 files agree, changelog section found."
    )


@pytest.mark.parametrize("title", ["docs: a page", "test: more", "ci: a workflow"])
def test_prefixes_without_a_version_change_pass_when_the_version_stays(repo: Path, title: str):
    at(repo, "1.4.0")

    ok, message = check_version.check(title, "1.4.0", repo)

    assert ok, message
    assert "no version change" in message


@pytest.mark.parametrize("title", ["docs: a page", "test: more", "ci: a workflow"])
def test_a_no_change_prefix_fails_when_the_version_changed(repo: Path, title: str):
    at(repo, "1.4.1")
    with_changelog(repo, "1.4.1", "1.4.0")

    ok, message = check_version.check(title, "1.4.0", repo)

    assert not ok
    assert message.startswith(f"`{title.split(' ')[0]}` needs no version change")


@pytest.mark.parametrize("title", ["add a thing", "chore: tidy", "Feat: x", "feat:", "feat add"])
def test_a_title_without_a_known_prefix_fails(repo: Path, title: str):
    ok, message = check_version.check(title, "1.4.0", repo)

    assert not ok
    assert message == (
        "The title has no prefix. Start it with `feat:`, `fix:`, `ui:`, `perf:`, `docs:`, "
        "`test:` or `ci:`."
    )


def test_the_version_not_matching_the_prefix_fails(repo: Path):
    at(repo, "1.4.1")
    with_changelog(repo, "1.4.1", "1.4.0")

    ok, message = check_version.check("feat: a thing", "1.4.0", repo)

    assert not ok
    assert message == (
        "`feat:` needs a minor change (1.5.0), but the version is 1.4.1. "
        "Run `scripts/bump_version.py minor`."
    )


def test_a_major_title_with_a_minor_bump_fails(repo: Path):
    at(repo, "1.5.0")
    with_changelog(repo, "1.5.0", "1.4.0")

    ok, message = check_version.check("feat!: break it", "1.4.0", repo)

    assert not ok
    assert "needs a major change (2.0.0), but the version is 1.5.0" in message


def test_version_files_that_disagree_fail(repo: Path):
    at(repo, "1.5.0")
    with_changelog(repo, "1.5.0", "1.4.0")
    init = repo / versioning.INIT
    init.write_text(init.read_text(encoding="utf-8").replace("1.5.0", "1.4.0"))

    ok, message = check_version.check("feat: a thing", "1.4.0", repo)

    assert not ok
    assert message.startswith("The version files disagree")
    assert f"{versioning.INIT}: 1.4.0" in message


def test_a_lock_file_that_disagrees_fails(repo: Path):
    at(repo, "1.5.0")
    with_changelog(repo, "1.5.0", "1.4.0")
    lock = repo / versioning.PACKAGE_LOCK
    lock.write_text(
        lock.read_text(encoding="utf-8").replace('"version": "1.5.0"', '"version": "1.4.0"', 1)
    )

    ok, message = check_version.check("feat: a thing", "1.4.0", repo)

    assert not ok
    assert message.startswith("The version files disagree")


def test_a_missing_changelog_section_fails(repo: Path):
    at(repo, "1.5.0")

    ok, message = check_version.check("feat: a thing", "1.4.0", repo)

    assert not ok
    assert message == "`CHANGELOG.md` has no section for 1.5.0."


def test_the_title_is_read_from_the_pull_request_event(tmp_path: Path, monkeypatch, capsys):
    event = tmp_path / "event.json"
    event.write_text('{"pull_request": {"title": "docs: a page"}}')
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    current = versioning.versions_in(REPO)[versioning.INIT][0]  # the real files

    code = check_version.main(["--base-version", current])

    assert code == 0
    assert "no version change" in capsys.readouterr().out


def test_the_script_needs_a_title_or_an_event(monkeypatch):
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)

    with pytest.raises(SystemExit):
        check_version.main(["--base-version", "1.4.0"])


@pytest.mark.parametrize("name", list(versioning.EXPECTED_COUNTS))
def test_a_file_where_the_version_cannot_be_found_fails(repo: Path, name: str):
    at(repo, "1.4.0")
    (repo / name).write_text("nothing here\n", encoding="utf-8")

    ok, message = check_version.check("docs: a page", "1.4.0", repo)

    assert not ok
    assert message.startswith(f"No version found in {name}")
