"""Audit module: the audit trail of critical entities (spec §6.10, story 127).

Public interface. Other modules import only what is re-exported here:

- ``record_audit(db, *, workspace_id, actor_id, action, entity_type, entity_id,
  object_name, old, new, at, via="user")``: add an entry (who, when, how, what kind of
  change, old and new values) in the caller's transaction, so an entry exists exactly
  when its change does. This is the only way to write the trail. ``action`` is one of
  ``ACTION_VALUES`` for a design change the Audit page lists, ``None`` for anything else
  (settings, PII rules, AI calls). The entry keeps the actor's and the object's names as
  they were, and has no foreign keys. Entries never hold secrets: callers pass only the
  fields that changed (or the whole entity at creation or deletion), never credentials.
- ``audit_context(db)``: who made the latest audited change of ``db``'s transaction and
  how (``AuditContext``), for code that reacts to that change in the same transaction.
- ``audited_changes(db)``: every change audited in ``db``'s current transaction so far
  (``AuditedChange``), for code that reacts to them before it commits.
- ``acting_via(via)`` / ``ambient_via()``: the channel a member acts through, set around
  the assistant's tools (``ai``), for code that audits without being told (a job start).
- ``delete_workspace_audit(db, workspace_id)``: delete a deleted Workspace's entries.
- ``AuditService.list``: the entries of one entity, oldest first.
- ``AuditService.page``: the Audit page: the Workspace's listed entries, newest first,
  filterable by kind of change, actor (``SYSTEM_ACTOR`` for none) and date,
  cursor-paginated (``AuditPage``). ``AuditService.actors``: who those entries name
  (``AuditActor``). Neither method authorizes; the workspaces module serves
  ``GET /workspaces/{workspace_id}/audit`` to owners. There is no restore.

This module imports only ``auth`` (for the actor's name), so any module may import it
(README rule 5). Owns the ``audit_entries`` table.
"""

from .service import (
    ACTION_VALUES,
    SYSTEM_ACTOR,
    VIA_VALUES,
    AuditActor,
    AuditContext,
    AuditedChange,
    AuditEntry,
    AuditPage,
    AuditService,
    acting_via,
    ambient_via,
    audit_context,
    audited_changes,
    delete_workspace_audit,
    record_audit,
)

__all__ = [
    "ACTION_VALUES",
    "SYSTEM_ACTOR",
    "VIA_VALUES",
    "AuditActor",
    "AuditContext",
    "AuditEntry",
    "AuditPage",
    "AuditService",
    "AuditedChange",
    "acting_via",
    "ambient_via",
    "audit_context",
    "audited_changes",
    "delete_workspace_audit",
    "record_audit",
]
