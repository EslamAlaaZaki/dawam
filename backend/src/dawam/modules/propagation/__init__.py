"""Propagation module: what a change does downstream, applied at once (spec §6.10, stories 53,
113, 113a).

Public interface. Other modules import only what is re-exported here:

- ``DownstreamService``: the warehouse's ``Downstream`` port. ``plan`` says what structural
  changes (a rename, type change, nullability change or removal of a Staging, Core or Mart
  table or column; a Mart column newly mapped from Core) do in every Layer above and in the
  KPIs, in one pass (the warehouse's ``plan_downstream`` and the kpis module's
  ``plan_kpi_downstream``); ``apply`` applies it in the caller's transaction. A removal
  unmaps what reads it and keeps direct copies (only their mapping goes) unless the caller
  asks to delete them (``delete_direct_copies``, a source removal). Nothing is proposed and
  nothing waits for review: Activity records what was applied. ``after_change_set`` is the
  changesets ``ChangeSetAppliedHook``: what an applied AI or regeneration Change Set changed
  structurally is applied downstream the same way.
- ``structural_changes``: what an applied Change Set changed structurally.

Owns no tables. Imports ``auth``, ``changesets``, ``kpis`` and ``warehouse``.
"""

from .service import DownstreamService, structural_changes

__all__ = ["DownstreamService", "structural_changes"]
