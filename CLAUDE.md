# DAWAM

Product spec: `docs/spec.md`. It is large (~120 KB): grep for the relevant heading and read only that section, never the whole file. Read one `###` subsection at a time: `grep -n` its heading, then read just that line range.

AI docs: `docs/ai-architecture.md` (~104 KB, how the AI side works today) and `docs/ai-enhancements.md` (~34 KB, the AI roadmap). Open them only when the task is about the AI side, and then the same way: grep for the heading, read only that section (one `###` subsection at a time, by line range).

## Database ERD (permanent rule)

`docs/architecture/database/erd.html` documents every table, column, type, nullability, default, enum value, key, index, constraint and relationship. It is generated, so edit the generator, not the HTML.

Every task that changes the schema regenerates the ERD in that same task. The schema changes when you add or edit a migration, or edit a module's `tables.py` (its docstrings become the ERD's descriptions). In `backend/`:

```sh
python tools/generate_erd.py    # migrates a throwaway PostgreSQL (Docker), rewrites the ERD
```

Commit `erd.html` with the schema change. `tests/test_erd_is_current.py` fails CI when the ERD is stale. Details: `.claude/rules/database-erd.md`.

## Versioning (permanent rule)

Every PR title starts with `feat:`, `fix:`, `ui:`, `perf:`, `docs:`, `test:` or `ci:` (add `!` for a breaking change), and that prefix decides the version bump and the `CHANGELOG.md` entry. CI checks it. Read `.claude/rules/versioning.md` before opening a PR.

## Agent skills

### Issue tracker

Issues live in GitHub Issues on EslamAlaaZaki/dawam (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: root `CONTEXT.md` + `docs/adr/`. See `docs/agents/domain.md`.

### Workflow

Tickets run as an implement → review → PR → CI → merge pipeline, one at a time, without asking. Implementers use the `ticket-implementer` agent (`.claude/agents/`). Read `docs/agents/workflow.md` before working tickets or grilling the maintainer.

## UI rules
- UI ONLY: change how things look and are arranged, never what the app does.
  No new features, no new API calls, no backend changes. Keep all routes, forms and behavior.
- Follow DESIGN.md (Precision minimal). Use the frontend-design skill within that direction.
- Use shadcn/ui via the shadcn MCP, keeping the same behavior as the component it replaces.
- Use DESIGN.md tokens only. No raw hex colors, no arbitrary values like p-[13px].
- Table/column names and data types always in the mono font.
- Gradients and the ✦ mark only on the AI assistant.
- Change only the files the task needs. Don't take screenshots. Don't refactor logic.
- If a design idea would need a new feature or data, skip it and mention it in one line.
- When done, give a short list of changed files. No long explanations.

## Git rules for UI work
- Each UI ticket gets its own branch from `main` and a PR into `main`, like any other ticket (see `docs/agents/workflow.md`). Never commit or push to `main` directly.
- Commit message format: "ui: <short description> (#<issue number>)".

