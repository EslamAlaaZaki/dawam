"""The audit trail (spec §6.10): who changed what, when, how, and the old and new values.

Other modules write entries through ``record_audit``, in the transaction that makes
the change. They never touch the table.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from dawam.modules.auth import display_name_in
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, decode_cursor, encode_cursor

from .tables import (
    ACTION_VALUES,
    ENTITY_ID_MAX_LENGTH,
    ENTITY_TYPE_MAX_LENGTH,
    NAME_MAX_LENGTH,
    VIA_VALUES,
    AuditEntryRecord,
)

SECRET_KEYS = frozenset(
    {"password", "secret", "secret_encrypted", "ciphertext", "token", "api_key", "private_key"}
)
"""Fields no reader ever sees in a Connection entry, whatever a caller recorded."""
CONNECTION_ENTITY = "connection"
SYSTEM_ACTOR = "system"
"""The ``actor`` filter for entries nobody made (e.g. indexing an uploaded file)."""

_CONTEXT = "dawam.audit.context"
"""``Session.info`` key: who and how the session's latest audited change was made."""
_CHANGES = "dawam.audit.changes"
"""``Session.info`` key: the changes audited in the session's current transaction."""
_NAMES = "dawam.audit.names"
"""``Session.info`` key: the actors' names read in the session's current transaction."""


_ACTING_VIA: ContextVar[str | None] = ContextVar("dawam_audit_acting_via", default=None)


@contextmanager
def acting_via(via: str) -> Iterator[None]:
    """What a member does inside is done through ``via`` (the assistant's tools run in
    ``acting_via("ai")``), for code that audits it without being told, e.g. a job start."""
    if via not in VIA_VALUES:
        raise ValueError(f"unknown audit channel {via!r}")
    token = _ACTING_VIA.set(via)
    try:
        yield
    finally:
        _ACTING_VIA.reset(token)


def ambient_via(default: str = "user") -> str:
    """The channel set by the innermost ``acting_via``, else ``default``."""
    return _ACTING_VIA.get() or default


@dataclass(frozen=True)
class AuditContext:
    """Who made a transaction's latest audited change, and how: for code that reacts to
    the change in the same transaction (e.g. a derived record) and records it
    under the same actor and channel."""

    actor_id: uuid.UUID | None
    via: str


def audit_context(db: Session) -> AuditContext | None:
    """The context of the latest ``record_audit`` in ``db``'s current transaction."""
    return db.info.get(_CONTEXT)


@dataclass(frozen=True)
class AuditedChange:
    """A change ``record_audit`` added in a transaction, for code that reacts to it before
    the transaction commits (e.g. offering a regeneration)."""

    workspace_id: uuid.UUID
    entity_type: str
    entity_id: str
    via: str
    old: Mapping[str, Any] | None
    new: Mapping[str, Any] | None


def audited_changes(db: Session) -> list[AuditedChange]:
    """The changes audited in ``db``'s current transaction so far, oldest first."""
    return list(db.info.get(_CHANGES, ()))


@dataclass(frozen=True)
class AuditEntry:
    id: uuid.UUID
    workspace_id: uuid.UUID
    actor_id: uuid.UUID | None
    actor_name: str | None
    """The actor's name at the time of the change."""
    via: str
    action: str | None
    """The kind of change (``add``, ``rename``, ...); ``None``: not listed on the Audit page."""
    entity_type: str
    entity_id: str
    object_name: str | None
    """The object's name at the time of the change."""
    old: dict[str, Any] | None
    """The values before the change (only the fields that changed); ``None`` for a create."""
    new: dict[str, Any] | None
    """The values after the change; ``None`` for a delete."""
    created_at: datetime


@dataclass(frozen=True)
class AuditPage:
    items: list[AuditEntry]
    """Newest first."""
    next_cursor: str | None


@dataclass(frozen=True)
class AuditActor:
    """Someone (or the system) the Workspace's listed entries name as their actor."""

    actor_id: uuid.UUID | None
    """``None``: the system."""
    name: str
    """The name of their latest listed entry."""


def record_audit(
    db: Session,
    *,
    workspace_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    action: str | None,
    entity_type: str,
    entity_id: str | uuid.UUID,
    object_name: str | None,
    old: Mapping[str, Any] | None,
    new: Mapping[str, Any] | None,
    at: datetime,
    via: str = "user",
) -> None:
    """Add an audit entry in ``db``'s transaction. ``old`` / ``new`` are JSON-serializable
    and never hold secrets. ``action`` is the kind of change the Audit page lists it under
    (``None`` keeps the entry off the page); ``object_name`` is the object's name now (e.g.
    ``core.dim_customer.email``). The actor's name is read and kept with the entry."""
    if via not in VIA_VALUES:
        raise ValueError(f"unknown audit channel {via!r}")
    if action is not None and action not in ACTION_VALUES:
        raise ValueError(f"unknown audit action {action!r}")
    entity_id_text = str(entity_id)
    if len(entity_type) > ENTITY_TYPE_MAX_LENGTH or len(entity_id_text) > ENTITY_ID_MAX_LENGTH:
        raise ValueError("audit entity type or id is too long")
    db.info[_CONTEXT] = AuditContext(actor_id, via)
    db.info.setdefault(_CHANGES, []).append(
        AuditedChange(
            workspace_id,
            entity_type,
            entity_id_text,
            via,
            dict(old) if old is not None else None,
            dict(new) if new is not None else None,
        )
    )
    db.add(
        AuditEntryRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            actor_id=actor_id,
            actor_name=_actor_name(db, actor_id),
            via=via,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id_text,
            object_name=_cut(object_name),
            old=dict(old) if old is not None else None,
            new=dict(new) if new is not None else None,
            created_at=at,
        )
    )


class AuditService:
    """Reads the audit trail. Does not authorize: the caller checks the user may read it
    first."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    def page(
        self,
        workspace_id: uuid.UUID,
        *,
        action: str | None = None,
        actor: uuid.UUID | Literal["system"] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> AuditPage:
        """The Workspace's listed entries (those with an ``action``), newest first,
        narrowed by the filters: one kind of change, one actor (``"system"``: entries
        nobody made) and a date range (``since`` and ``until`` are inclusive). Connection
        entries never carry secrets. Raises ``ApiError`` 422 ``invalid_cursor`` for a
        cursor this method did not return."""
        query = (
            sa.select(AuditEntryRecord)
            .where(
                AuditEntryRecord.workspace_id == workspace_id,
                AuditEntryRecord.action.is_not(None),
            )
            .order_by(AuditEntryRecord.created_at.desc(), AuditEntryRecord.id.desc())
            .limit(limit + 1)
        )
        if action is not None:
            query = query.where(AuditEntryRecord.action == action)
        if actor == SYSTEM_ACTOR:
            query = query.where(AuditEntryRecord.actor_id.is_(None))
        elif actor is not None:
            query = query.where(AuditEntryRecord.actor_id == actor)
        if since is not None:
            query = query.where(AuditEntryRecord.created_at >= since)
        if until is not None:
            query = query.where(AuditEntryRecord.created_at <= until)
        if cursor is not None:
            after_at, after_id = decode_cursor(cursor, 2)
            try:
                at = datetime.fromisoformat(after_at)
                after_uuid = uuid.UUID(after_id)
            except ValueError:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid.") from None
            if at.tzinfo is None:
                raise ApiError(422, "invalid_cursor", "The cursor is not valid.")
            query = query.where(
                sa.tuple_(AuditEntryRecord.created_at, AuditEntryRecord.id)
                < sa.tuple_(
                    sa.literal(at, sa.DateTime(timezone=True)),
                    sa.literal(after_uuid, sa.Uuid),
                )
            )
        with Session(self._engine) as db:
            records = list(db.scalars(query))
        page = records[:limit]
        next_cursor = None
        if len(records) > limit:
            last = page[-1]
            next_cursor = encode_cursor(last.created_at.isoformat(), str(last.id))
        return AuditPage(items=[_entry(r) for r in page], next_cursor=next_cursor)

    def actors(self, workspace_id: uuid.UUID) -> list[AuditActor]:
        """Everyone the Workspace's listed entries name as their actor, by the name of
        their latest entry, plus the system (``actor_id`` ``None``) when an entry has no
        actor; sorted by name, the system last."""
        latest = (
            sa.select(AuditEntryRecord.actor_id, AuditEntryRecord.actor_name)
            .where(
                AuditEntryRecord.workspace_id == workspace_id,
                AuditEntryRecord.action.is_not(None),
            )
            .ext(distinct_on(AuditEntryRecord.actor_id))
            .order_by(AuditEntryRecord.actor_id, AuditEntryRecord.created_at.desc())
        )
        with Session(self._engine) as db:
            rows = db.execute(latest).all()
        people = sorted(
            (AuditActor(actor_id, name or "") for actor_id, name in rows if actor_id is not None),
            key=lambda a: (a.name.casefold(), str(a.actor_id)),
        )
        if any(actor_id is None for actor_id, _ in rows):
            people.append(AuditActor(None, "System"))
        return people

    def list(
        self, workspace_id: uuid.UUID, *, entity_type: str, entity_id: str | uuid.UUID
    ) -> list[AuditEntry]:
        """The entries of one entity, oldest first (secrets stripped)."""
        query = (
            sa.select(AuditEntryRecord)
            .where(
                AuditEntryRecord.workspace_id == workspace_id,
                AuditEntryRecord.entity_type == entity_type,
                AuditEntryRecord.entity_id == str(entity_id),
            )
            .order_by(AuditEntryRecord.created_at, AuditEntryRecord.id)
        )
        with Session(self._engine) as db:
            return [_entry(r) for r in db.scalars(query)]


def delete_workspace_audit(db: Session, workspace_id: uuid.UUID) -> None:
    """Delete every entry of a Workspace that is being deleted, in ``db``'s transaction
    (the table has no foreign key to cascade it)."""
    db.execute(sa.delete(AuditEntryRecord).where(AuditEntryRecord.workspace_id == workspace_id))


def _actor_name(db: Session, actor_id: uuid.UUID | None) -> str | None:
    """The actor's name, read once per transaction (a build may audit thousands of rows)."""
    if actor_id is None:
        return None
    names: dict[uuid.UUID, str | None] = db.info.setdefault(_NAMES, {})
    if actor_id not in names:
        names[actor_id] = _cut(display_name_in(db, actor_id))
    return names[actor_id]


def _cut(name: str | None) -> str | None:
    return None if name is None else name[:NAME_MAX_LENGTH]


def _redact(values: dict[str, Any] | None, entity_type: str) -> dict[str, Any] | None:
    if values is None or entity_type != CONNECTION_ENTITY:
        return values
    return {k: v for k, v in values.items() if k not in SECRET_KEYS}


def _entry(record: AuditEntryRecord) -> AuditEntry:
    return AuditEntry(
        id=record.id,
        workspace_id=record.workspace_id,
        actor_id=record.actor_id,
        actor_name=record.actor_name,
        via=record.via,
        action=record.action,
        entity_type=record.entity_type,
        entity_id=record.entity_id,
        object_name=record.object_name,
        old=_redact(record.old, record.entity_type),
        new=_redact(record.new, record.entity_type),
        created_at=record.created_at,
    )


def _forget_context(session: Session) -> None:
    session.info.pop(_CONTEXT, None)


def _forget_changes(session: Session) -> None:
    """The transaction ended: commit, or a rollback of the whole transaction (not a
    SAVEPOINT's, whose outer transaction keeps what it audited)."""
    if not session.in_transaction():
        session.info.pop(_CHANGES, None)
        session.info.pop(_NAMES, None)


sa.event.listen(Session, "after_commit", _forget_context)
sa.event.listen(Session, "after_soft_rollback", lambda session, _previous: _forget_context(session))
sa.event.listen(Session, "after_commit", _forget_changes)
sa.event.listen(Session, "after_soft_rollback", lambda session, _previous: _forget_changes(session))
