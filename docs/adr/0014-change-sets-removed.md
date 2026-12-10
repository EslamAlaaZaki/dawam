# Change Sets are removed

The maintainer decided (#699) that DAWAM has no Change Sets. Every change is either applied directly, or reviewed row by row in a tab: the Suggested tabs (Model, Mappings, Relationships, Link suggestions, Documents, Data catalog) and Staging > Mappings > Source changes. The Assistant never proposes changes itself: it only starts jobs, and the jobs write to those tabs.

**Why.** A Change Set grouped unlike things (model edits, KPI links, files, memory, sync results) behind one diff and one engine, with its own staleness, dependency and role rules. Each source was better served by a review shaped like its content, and an edit in the UI already applied what it reaches downstream at once. One generic review page was left for a few sources, then for none.

**What goes.** The `changesets` module (service, handlers, routes, the `change_sets` and `change_set_items` tables), the object handlers registered for it, the after-applied hook's Change Set type, the Assistant's `list_change_sets` tool and every prompt line about Change Sets, the `change_set.review` and `dw_schema.retire_staging` actions, the `audit_entries.change_set_id` column, the Change Set page and API client in the frontend. What an accepted suggestion applies is still audited and still followed downstream (the warehouse's `AppliedHook`).

**History.** Nothing is kept in a new place: whenever a Change Set was applied, its changes were also written to the audit log and Activity, and those stay. The migration deletes the pending Change Sets that were left, and the notifications that pointed at one.

**Supersedes.** [ADR 0010](0010-workspace-memory-as-change-set-items.md) (already superseded by [ADR 0012](0012-remove-workspace-memory.md)), and the parts of [ADR 0001](0001-forward-only-changes-no-revert.md) that relied on Change Sets, which now describes direct apply and suggestions. The sources were removed one by one: #721, #722, #723 ([ADR 0012](0012-remove-workspace-memory.md)), #724, #725 ([ADR 0013](0013-lock-target-platform-no-platform-change-or-mapping-import.md)), #726, #727 and #728.
