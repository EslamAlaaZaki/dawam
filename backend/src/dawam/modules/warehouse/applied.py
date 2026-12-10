"""What generation plans and what an accepted suggestion applies (spec §6.10).

``ProposedItem`` is one planned DW object change (a table, column or index create, update or
delete): the generator plans them, a dry run checks them, and a suggestion row stores them.
``AppliedChange`` is what applying one did, for the audit trail and for what follows
downstream. ``AppliedHook`` hears of the changes an accept applied, once committed.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from dawam.modules.auth import User


@dataclass(frozen=True)
class ProposedItem:
    """One planned change of a DW object."""

    key: str
    """Names the item inside its plan, for ``depends_on``."""
    object_type: str
    operation: str
    """``create`` (one item per table, columns nested in ``payload``), ``update`` or
    ``delete`` (one item per object)."""
    payload: Mapping[str, Any]
    """A create's values; an update's new values of the changed fields; whatever the
    handler needs for a delete."""
    object_id: uuid.UUID | None = None
    label: str = ""
    """What the diff shows, e.g. ``core.customers``."""
    base_values: Mapping[str, Any] | None = None
    """The current values of the fields the item changes."""
    depends_on: Sequence[str] = ()
    """Keys of earlier items this one needs (e.g. an FK needs the table it points at)."""
    is_conflict: bool = False
    """The item changes a field the user overrode: shown as a conflict."""


@dataclass(frozen=True)
class AppliedChange:
    """What applying an item did, for the audit trail (only the fields that changed;
    ``old`` is ``None`` for a create and ``new`` for a delete; never secrets)."""

    entity_type: str
    entity_id: str | uuid.UUID
    old: Mapping[str, Any] | None
    new: Mapping[str, Any] | None
    label: str = ""


@dataclass(frozen=True)
class AppliedChanges:
    """What one accept applied, for whoever follows applied changes (propagation)."""

    workspace_id: uuid.UUID
    changes: list[AppliedChange]


class AppliedHook(Protocol):
    def __call__(self, user: User, applied: AppliedChanges) -> None:
        """Called after an accept that applied something was committed, outside its
        transaction. ``propagation`` imports this module, so ``warehouse`` reaches it
        through this port, which the composition root fills; a failing hook is logged and
        never fails the accept."""
        ...
