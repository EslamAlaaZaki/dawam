# Workspace memory is removed

The maintainer decided (#723, part of #699, removing Change Sets) to remove Workspace memory, which [ADR 0010](0010-workspace-memory-as-change-set-items.md) introduced.

**Why.** The assistant saved facts as Change Set items that members had to accept or reject. A fact nobody reviews can be wrong, and the assistant would still rely on it in later conversations. Reviewing every fact was noise. Without Change Sets there is nothing to review them with, and no unreviewed facts to trust.

**What goes.** The `remember` and `recall` tools, the `memory` module, the `memory_items` table, `GET /workspaces/{id}/memory` and the `memory_item` Change Set item type. The migration deletes pending `memory_item` items (and a pending Change Set left empty) and drops the table; the `memory_item` enum value stays for history. Facts the team wants kept belong in the data dictionary, the catalog or a Document.

**No replacement.** No embedding or other memory work is planned.
