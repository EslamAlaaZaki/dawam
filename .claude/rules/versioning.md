# Versioning: every PR changes the version by its title prefix

Every PR title starts with a prefix, and the prefix decides the version change.

| PR title starts with | Version change | Example | CHANGELOG.md |
|---|---|---|---|
| any prefix with `!` (`feat!:`, `fix!:`) | major | 1.4.0 → 2.0.0 | new section |
| `feat:` | minor | 1.4.0 → 1.5.0 | new section |
| `fix:`, `ui:`, `perf:` | patch | 1.4.0 → 1.4.1 | new section |
| `docs:`, `test:`, `ci:` | none | stays 1.4.0 | nothing |

**Breaking (add `!`)** means any of:
- An API endpoint or field is removed or renamed.
- A migration loses data or needs a manual step.
- A setting or env var is renamed or removed.
- Deploy or upgrade steps change.

`ui:` is always a patch, even for a full page redesign. The title is one readable sentence, e.g. `feat: auto-link KPI formula SQL (#706)`. The changelog lines are written for users, in plain words.

## Steps

1. Give the PR a title with a prefix.
2. Run `python scripts/bump_version.py major|minor|patch`. It writes the new version to `backend/pyproject.toml`, `backend/src/dawam/__init__.py`, `frontend/package.json` and the root package's two `version` fields in `frontend/package-lock.json`, DAWAM's own entry in `backend/uv.lock`, and adds `## X.Y.Z — YYYY-MM-DD` at the top of `CHANGELOG.md`.
3. Write the lines under that heading, for users.
4. Before merging, rebase on `main`. If another PR took that version, run the bump again (on top of main's version) and move the changelog section on top.
5. After the merge, the Release workflow tags `vX.Y.Z` and publishes a GitHub Release with that changelog section. Nobody has to do it by hand.

## CI check (`version` job in `.github/workflows/version.yml`, pull requests only)

`scripts/check_version.py` reads the PR title from the event and main's version from `origin/main`. It fails with:

- The title has no prefix. Start it with `feat:`, `fix:`, `ui:`, `perf:`, `docs:`, `test:` or `ci:`.
- `feat:` needs a minor change (1.5.0), but the version is 1.4.1. Run `scripts/bump_version.py minor`. (A `docs:`, `test:` or `ci:` PR that changes the version fails the same way.)
- The version files disagree.
- `CHANGELOG.md` has no section for 1.5.0.

It passes with: `feat:` → minor. Version 1.4.0 → 1.5.0, 5 files agree, changelog section found.

Fixing the PR title re-runs just this check (its own workflow, so the backend suite does not re-run). The scripts' tests are in `backend/tests/versioning/` (run by the backend CI job).
