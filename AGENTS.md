# DAWAM



Product spec: `docs/spec.md`. It is large (~120 KB): grep for the relevant heading and read only that section, never the whole file. Read one `###` subsection at a time: `grep -n` its heading, then read just that line range.

AI docs: `docs/ai-architecture.md` (~104 KB, how the AI side works today) and `docs/ai-enhancements.md` (~34 KB, the AI roadmap). Open them only when the task is about the AI side, and then the same way: grep for the heading, read only that section (one `###` subsection at a time, by line range).

## Database ERD (permanent rule)

`docs/architecture/database/erd.html` documents every table, column, type, nullability, default, enum value, key, index, constraint and relationship. It is generated, so edit the generator, not the HTML.

Every task that changes the schema regenerates the ERD in that same task. The schema changes when you add or edit a migration, or edit a module's `tables.py` (its docstrings become the ERD's descriptions). In `backend/`:

```sh
python tools/generate_erd.py    # migrates a throwaway PostgreSQL (Docker), rewrites the ERD
```

Commit `erd.html` with the schema change. `tests/test_erd_is_current.py` fails CI when the ERD is stale. Before any schema change, read `.claude/rules/database-erd.md` for the details.

## Versioning (permanent rule)

Every PR title starts with `feat:`, `fix:`, `ui:`, `perf:`, `docs:`, `test:` or `ci:` (add `!` for a breaking change), and that prefix determines whether a version bump and changelog entry are required. CI checks it. Read `.claude/rules/versioning.md` before opening a PR.

## Agent skills

### Issue tracker

Issues live in GitHub Issues on EslamAlaaZaki/dawam (via the `gh` CLI). See `docs/agents/issue-tracker.md`.

### Triage labels

Default vocabulary: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: root `CONTEXT.md` + `docs/adr/`. See `docs/agents/domain.md`.

### Workflow

Read `docs/agents/workflow.md` before tickets or grilling. For Codex, these adaptations take precedence over conflicting workflow and skill examples. Begin implementation only when the maintainer explicitly authorizes the ticket or batch. Planning, issue creation, labels and prototype approval alone do not authorize coding. Stay within the requested scope. After authorization follow the pipeline serially by default, retaining human review gates and all permission checks.

## Codex notes

- Spawn the native `ticket-implementer` from `.codex/agents/ticket-implementer.toml`. Pass authorization, scope, target, branch, worktree, test budget and acceptance criteria. Keep the session model. Use `fork_turns="none"` with explicit `reasoning_effort` for each fresh agent. Supply a self-contained brief and applicable instructions. Use low for trivial docs/config, medium for routine tickets and high for complex, security-sensitive or design-heavy work.
- Normally use one fresh reviewer for Standards and Spec (low below roughly 150 changed lines, medium otherwise). For features shaped through grilling or prototypes use two independent fresh reviewers instead, one low and one medium. Both count as the first round. Return fixes to the original implementer. Only a real bug or hard spec violation warrants one further round. After green CI on shaped work, stop for maintainer Docker rebuild and local confirmation before merge. Preserve ADR and AI feature merge gates.
- Parallel work requires explicit direction. Review each ticket separately and combine compatible tickets targeting the same branch in dependency order into one PR with one applicable version and changelog update. A shaped ticket gates the combined merge.
- All roles including reviewers and UI workers share one local limit per ticket. Run lint and type checks, and at most one quick targeted test file. Never run full suites, unfiltered npm tests or slow backend suites such as `tests/authz` locally. Leave no background test processes. CI runs full suites. Keep the visual-only test exemptions and frontend build check.
- For migrated skills translate Read/Grep/Glob to range reads and `rg`, Bash to the platform shell, Edit/Write to scoped patches, AskUserQuestion to a user question, Task/Agent to authorized native Codex subagents and SendMessage to native follow-up on the same agent. Map haiku/sonnet/opus to low/medium/high effort. Use available MCP equivalents after checking capabilities. Report missing capabilities. Never launch, contact, delegate to or wait on external agents.
- Where the docs say `/clear` and `/model X`, the Codex equivalents are `/new` and `/model`.
- `.claude/` holds Claude Code's config and the repo rules above. Read `.claude/rules/*.md` when the rules point there, but don't edit `.claude/`, `CLAUDE.md` or `.mcp.json` unless asked. Don't create worktrees under `.claude/worktrees/`; put Codex worktrees next to the repo (e.g. `../dawam-<n>`).
- Never switch branches in the main checkout. Other sessions work there on their own branch, so do branch work in a git worktree.
- The shadcn MCP server is set up in `.codex/config.toml`. Skills are in `.agents/skills/` (repo) and `~/.agents/skills/` (user).

## UI rules for visual-only tickets
- UI ONLY: change how things look and are arranged, never what the app does.
  No new features, no new API calls, no backend changes. Keep all routes, forms and behavior.
- Follow DESIGN.md (Precision minimal), and use a frontend-design skill within that direction if one is installed.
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
