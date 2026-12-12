from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, decode_cursor, encode_cursor

from .tables import (
    CODE_CONSTRAINT,
    CODE_MAX_LENGTH,
    DESCRIPTION_MAX_LENGTH,
    NAME_MAX_LENGTH,
    OWNER_MAX_LENGTH,
    SourceSystemRecord,
    SrcColumnRecord,
    SrcDbSchemaRecord,
    SrcTableRecord,
)

SYSTEM_CODE_PATTERN = re.compile(rf"[a-z][a-z0-9_]{{0,{CODE_MAX_LENGTH - 1}}}")
"""Identifier-safe: it goes into generated names (``stg_<system code>_...``), so it is
lowercase letters, digits and underscores, starting with a letter."""


@dataclass(frozen=True)
class SourceSystem:
    id: uuid.UUID
    workspace_id: uuid.UUID
    name: str
    code: str
    description: str
    business_owner: str
    technical_owner: str
    version: int
    created_at: datetime
    updated_at: datetime
    code_locked: bool = False
    """Whether Staging Tables are named after the System Code, so it can no longer change."""


@dataclass(frozen=True)
class SourceSystemPage:
    items: list[SourceSystem]
    next_cursor: str | None
    """Pass it back as ``cursor`` for the next page; ``None`` on the last page."""


def _view(record: SourceSystemRecord, *, code_locked: bool = False) -> SourceSystem:
    return SourceSystem(
        id=record.id,
        workspace_id=record.workspace_id,
        name=record.name,
        code=record.code,
        description=record.description,
        business_owner=record.business_owner,
        technical_owner=record.technical_owner,
        version=record.version,
        created_at=record.created_at,
        updated_at=record.updated_at,
        code_locked=code_locked,
    )


def source_system_names(db: Session, workspace_id: uuid.UUID) -> dict[uuid.UUID, str]:
    """Every Source System of the Workspace (deleted or not) by id, to its name. In the
    caller's session, without a permission check."""
    rows = db.execute(
        sa.select(SourceSystemRecord.id, SourceSystemRecord.name).where(
            SourceSystemRecord.workspace_id == workspace_id
        )
    )
    return {system_id: name for system_id, name in rows}


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "Source System not found.")


def _clean(value: str, field: str, max_length: int, *, required: bool = False) -> str:
    cleaned = value.strip()
    if required and not cleaned:
        raise ApiError(
            422, "invalid_source_system", f"The {field} must not be empty.", {"field": field}
        )
    if len(cleaned) > max_length:
        raise ApiError(
            422,
            "invalid_source_system",
            f"The {field} must be at most {max_length} characters.",
            {"field": field},
        )
    return cleaned


def _clean_code(value: str) -> str:
    code = value.strip()
    if not SYSTEM_CODE_PATTERN.fullmatch(code):
        raise ApiError(
            422,
            "invalid_system_code",
            f"The System Code must be 1 to {CODE_MAX_LENGTH} characters: lowercase letters, "
            "digits and underscores, starting with a letter (e.g. cbs).",
            {"field": "code"},
        )
    return code


def _ensure_name_free(
    db: Session, workspace_id: uuid.UUID, name: str, *, other_than: uuid.UUID | None = None
) -> None:
    """409 ``system_name_taken`` if another Source System of the Workspace has ``name``,
    ignoring case (deleted ones do not count: their names may be used again)."""
    query = sa.select(SourceSystemRecord.id).where(
        SourceSystemRecord.workspace_id == workspace_id,
        SourceSystemRecord.status == "present",
        sa.func.lower(SourceSystemRecord.name) == name.lower(),
    )
    if other_than is not None:
        query = query.where(SourceSystemRecord.id != other_than)
    if db.scalar(query.limit(1)) is not None:
        raise ApiError(
            409,
            "system_name_taken",
            f'Another Source System in this Workspace is already named "{name}".',
            {"field": "name"},
        )


def _code_taken() -> ApiError:
    return ApiError(
        409, "system_code_taken", "Another Source System in this Workspace has that System Code."
    )


SystemStagedCheck = Callable[[uuid.UUID, uuid.UUID], bool]
"""``(workspace_id, system_id)`` to whether the system has Staging Tables. ``sources`` cannot
import ``warehouse``, so the composition root fills this port."""

SystemsStagedCheck = Callable[[uuid.UUID, Sequence[uuid.UUID]], set[uuid.UUID]]
"""``(workspace_id, system_ids)`` to the ids among them that have Staging Tables, in one query."""


class SourceSystemService:
    """Source Systems of a Workspace. Every method that acts for a user authorizes
    through the workspaces module's policy first; callers add no checks of their own."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        has_staging: SystemStagedCheck | None = None,
        staged_among: SystemsStagedCheck | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._has_staging = has_staging
        self._staged_among = staged_among

    def create(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        name: str,
        code: str,
        description: str = "",
        business_owner: str = "",
        technical_owner: str = "",
    ) -> SourceSystem:
        """Add a Source System. 422 ``invalid_system_code`` / ``invalid_source_system``,
        409 ``system_code_taken`` / ``system_name_taken``."""
        self._workspaces.authorize(user, Action.CREATE_SOURCE_SYSTEM, workspace_id)
        now = self._clock()
        record = SourceSystemRecord(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            name=_clean(name, "name", NAME_MAX_LENGTH, required=True),
            code=_clean_code(code),
            description=_clean(description, "description", DESCRIPTION_MAX_LENGTH),
            business_owner=_clean(business_owner, "business owner", OWNER_MAX_LENGTH),
            technical_owner=_clean(technical_owner, "technical owner", OWNER_MAX_LENGTH),
            status="present",
            created_by=user.id,
            created_at=now,
            updated_at=now,
            version=1,
        )
        try:
            with Session(self._engine) as db, db.begin():
                _ensure_name_free(db, workspace_id, record.name)
                db.add(record)
                db.flush()
                self._audit(db, user, "add", record, None, _fields(record))
                self._record_activity(db, user, "source_system.created", record)
                return _view(record)
        except IntegrityError as exc:
            raise _integrity_error(exc) from None

    def _locked(self, workspace_id: uuid.UUID, system_id: uuid.UUID) -> bool:
        return self._has_staging is not None and self._has_staging(workspace_id, system_id)

    def list(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> SourceSystemPage:
        """The Workspace's Source Systems, any member, ordered by System Code."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        query = (
            sa.select(SourceSystemRecord)
            .where(
                SourceSystemRecord.workspace_id == workspace_id,
                SourceSystemRecord.status == "present",
            )
            .order_by(SourceSystemRecord.code)
            .limit(limit + 1)
        )
        if cursor is not None:
            (after_code,) = decode_cursor(cursor, 1)
            query = query.where(SourceSystemRecord.code > after_code)
        with Session(self._engine) as db:
            records = list(db.scalars(query))
        next_cursor = encode_cursor(records[limit - 1].code) if len(records) > limit else None
        page = records[:limit]
        staged = (
            self._staged_among(workspace_id, [r.id for r in page])
            if self._staged_among is not None
            else set()
        )
        return SourceSystemPage(
            items=[_view(r, code_locked=r.id in staged) for r in page],
            next_cursor=next_cursor,
        )

    def get(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> SourceSystem:
        """Open a Source System, any member. 404 if it is not in ``workspace_id``."""
        # Authorize on the URL's Workspace first: a non-member gets the Workspace's 404
        # whether or not the system exists. ``_load`` then ties the system to it.
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            record = self._load(db, workspace_id, system_id)
            return _view(record, code_locked=self._locked(workspace_id, system_id))

    def source_object_system(
        self, user: User, workspace_id: uuid.UUID, object_type: str, object_id: uuid.UUID
    ) -> uuid.UUID:
        """The Source System a table (``object_type="table"``) or column (``"column"``)
        belongs to, any member. 404 ``not_found`` if it is not in ``workspace_id``, as
        for one that does not exist."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        query = sa.select(SrcDbSchemaRecord.source_system_id).join(
            SrcTableRecord, SrcTableRecord.db_schema_id == SrcDbSchemaRecord.id
        )
        if object_type == "table":
            query = query.where(SrcTableRecord.id == object_id)
        elif object_type == "column":
            query = query.join(SrcColumnRecord, SrcColumnRecord.table_id == SrcTableRecord.id)
            query = query.where(SrcColumnRecord.id == object_id)
        else:
            raise ValueError(f"unknown source object type {object_type!r}")
        with Session(self._engine) as db:
            system_id = db.scalar(query)
            if system_id is None:
                raise ApiError(404, "not_found", "Table or column not found.")
            self._load(db, workspace_id, system_id)
            return system_id

    def update(
        self,
        user: User,
        workspace_id: uuid.UUID,
        system_id: uuid.UUID,
        *,
        version: int,
        name: str | None = None,
        code: str | None = None,
        description: str | None = None,
        business_owner: str | None = None,
        technical_owner: str | None = None,
    ) -> SourceSystem:
        """Edit a Source System (``None``: leave as is). Changing the System Code needs
        an owner (403 ``forbidden`` for an editor) and a system without Staging Tables (409
        ``system_code_locked``). A stale ``version`` is 409
        ``version_conflict``; another system's name is 409 ``system_name_taken``."""
        self._workspaces.authorize(user, Action.EDIT_SOURCE_SYSTEM, workspace_id)
        try:
            with Session(self._engine) as db, db.begin():
                record = self._load(db, workspace_id, system_id, lock=True)
                # Before the code check: a stale form (its code is out of date too) is a
                # conflict, not a refusal.
                if record.version != version:
                    raise ApiError(
                        409,
                        "version_conflict",
                        "Someone else changed this Source System since you loaded it. "
                        "Reload and try again.",
                        {"current_version": record.version},
                    )
                new_code = _clean_code(code) if code is not None else record.code
                code_changes = new_code != record.code
                if code_changes:
                    self._workspaces.authorize(user, Action.CHANGE_SYSTEM_CODE, record.workspace_id)
                    if self._locked(workspace_id, system_id):
                        raise ApiError(
                            409,
                            "system_code_locked",
                            "This Source System has Staging Tables named after its System Code, "
                            "so the code can no longer be changed.",
                        )
                before = _fields(record)
                if name is not None:
                    cleaned = _clean(name, "name", NAME_MAX_LENGTH, required=True)
                    if cleaned.lower() != record.name.lower():
                        _ensure_name_free(db, workspace_id, cleaned, other_than=record.id)
                    record.name = cleaned
                if description is not None:
                    record.description = _clean(description, "description", DESCRIPTION_MAX_LENGTH)
                if business_owner is not None:
                    record.business_owner = _clean(
                        business_owner, "business owner", OWNER_MAX_LENGTH
                    )
                if technical_owner is not None:
                    record.technical_owner = _clean(
                        technical_owner, "technical owner", OWNER_MAX_LENGTH
                    )
                if code_changes:
                    # Without Staging Tables nothing is named after the code (checked above).
                    record.code = new_code
                record.version += 1
                record.updated_at = self._clock()
                db.flush()
                after = _fields(record)
                changed = [f for f in after if before[f] != after[f]]
                if changed:
                    self._audit(
                        db,
                        user,
                        "rename" if {"name", "code"} & set(changed) else "edit",
                        record,
                        {f: before[f] for f in changed},
                        {f: after[f] for f in changed},
                    )
                self._record_activity(
                    db,
                    user,
                    "source_system.code_changed" if code_changes else "source_system.edited",
                    record,
                )
                return _view(record, code_locked=self._locked(workspace_id, system_id))
        except IntegrityError as exc:
            raise _integrity_error(exc) from None

    def delete(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> None:
        """Soft-delete a Source System (owners only; spec §7 "Soft deletes"): only the
        system is marked ``deleted``, nothing cascades. It disappears from every list and
        lookup and keeps its System Code until an owner confirms the permanent delete."""
        self._workspaces.authorize(user, Action.DELETE_OBJECTS, workspace_id)
        with Session(self._engine) as db, db.begin():
            record = self._load(db, workspace_id, system_id, lock=True)
            record.status = "deleted"
            record.version += 1
            record.updated_at = self._clock()
            db.flush()
            self._audit(db, user, "delete", record, _fields(record), None)
            self._record_activity(db, user, "source_system.deleted", record)

    def _load(
        self,
        db: Session,
        workspace_id: uuid.UUID,
        system_id: uuid.UUID,
        *,
        lock: bool = False,
    ) -> SourceSystemRecord:
        query = sa.select(SourceSystemRecord).where(
            SourceSystemRecord.id == system_id, SourceSystemRecord.status == "present"
        )
        if lock:
            query = query.with_for_update()
        record = db.scalars(query).first()
        # A system under another Workspace's URL is as missing as one that does not
        # exist: no one learns where it lives.
        if record is None or record.workspace_id != workspace_id:
            raise _not_found()
        return record

    def _audit(
        self,
        db: Session,
        user: User,
        action: str,
        record: SourceSystemRecord,
        old: dict[str, str] | None,
        new: dict[str, str] | None,
    ) -> None:
        record_audit(
            db,
            workspace_id=record.workspace_id,
            actor_id=user.id,
            action=action,
            entity_type="source_system",
            entity_id=record.id,
            object_name=record.code,
            old=old,
            new=new,
            at=self._clock(),
        )

    def _record_activity(
        self, db: Session, user: User, verb: str, record: SourceSystemRecord
    ) -> None:
        record_activity(
            db,
            workspace_id=record.workspace_id,
            actor_id=user.id,
            verb=verb,
            object_type="source_system",
            object_id=record.id,
            object_label=record.name,
            details={"code": record.code},
            at=self._clock(),
        )


def _fields(record: SourceSystemRecord) -> dict[str, str]:
    """A Source System's audited fields."""
    return {
        "name": record.name,
        "code": record.code,
        "description": record.description,
        "business_owner": record.business_owner,
        "technical_owner": record.technical_owner,
    }


def _integrity_error(exc: IntegrityError) -> Exception:
    if getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == CODE_CONSTRAINT:
        return _code_taken()
    return exc
