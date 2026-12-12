from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .platforms import (
    SAFE_IDENTIFIER,
    TARGET_PLATFORMS,
    TargetPlatform,
    is_reserved_word,
    max_identifier_length,
)
from .tables import DELETED, WORKSPACE_UNIQUE, DataWarehouseRecord, DwTableRecord

CaseStyle = Literal["lower", "upper"]
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

AUDIT_NAME_RULES = ("created_ts_column", "updated_ts_column", "source_system_column")
"""The naming rules the audit columns of Core and Mart tables are named by."""
STAGING_AUDIT_NAME_RULES = ("load_ts_column", "source_system_column")
"""The naming rules the audit columns of Staging Tables are named by."""
MAX_PREFIX_LENGTH = 20
MAX_DATE_RANGE_YEARS = 200
_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9_]*")


@dataclass(frozen=True)
class LayerSchemas:
    """The physical schema (dataset) each Layer's tables live in."""

    staging: str = "staging"
    core: str = "core"
    mart: str = "mart"

    def names(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class NamingRules:
    """How generated tables are named (spec story 96)."""

    case_style: CaseStyle = "lower"
    dimension_prefix: str = "dim_"
    fact_prefix: str = "fact_"
    bridge_prefix: str = "bridge_"
    load_ts_column: str = "load_ts"
    """The audit column of every Staging Table that says when the row was loaded."""
    source_system_column: str = "source_system"
    """The audit column of every Staging Table that holds the System Code, and of every Core
    and Mart table that holds the row's source system."""
    created_ts_column: str = "dw_created_ts"
    """The audit column of every Core and Mart table that says when the row was created."""
    updated_ts_column: str = "dw_updated_ts"
    """The audit column of every Core and Mart table that says when the row last changed.
    A warehouse saved before these two rules existed reads them as their defaults."""


@dataclass(frozen=True)
class DateDimension:
    """Settings of the generated date dimension (spec story 90b)."""

    start_year: int = 2000
    end_year: int = 2040
    weekend_days: tuple[Weekday, ...] = ("saturday", "sunday")
    include_hijri: bool = False
    fiscal_year_start_month: int | None = None
    """1-12; ``None``: no fiscal-calendar attributes."""
    include_time_dimension: bool = False


@dataclass(frozen=True)
class DataWarehouse:
    id: uuid.UUID
    workspace_id: uuid.UUID
    target_platform: TargetPlatform
    layer_schemas: LayerSchemas
    naming_rules: NamingRules
    date_dimension: DateDimension
    set_up_at: datetime
    updated_at: datetime
    version: int
    platform_locked: bool = False
    """The Data Warehouse has tables or KPI formulas: the target platform can no longer change."""


@dataclass(frozen=True)
class _Settings:
    target_platform: TargetPlatform
    layer_schemas: LayerSchemas = field(default_factory=LayerSchemas)
    naming_rules: NamingRules = field(default_factory=NamingRules)
    date_dimension: DateDimension = field(default_factory=DateDimension)


def _invalid(field_name: str, message: str) -> ApiError:
    return ApiError(422, "invalid_data_warehouse", message, {"field": field_name})


def _validate(settings: _Settings) -> None:
    platform = settings.target_platform
    if platform not in TARGET_PLATFORMS:
        raise _invalid("target_platform", f"Unknown target platform {platform!r}.")
    limit = max_identifier_length(platform)
    seen: dict[str, str] = {}
    for layer, name in settings.layer_schemas.names().items():
        field_name = f"layer_schemas.{layer}"
        if not SAFE_IDENTIFIER.fullmatch(name):
            raise _invalid(
                field_name,
                "A schema name may use letters, digits and underscores only, "
                "and must not start with a digit.",
            )
        if len(name.encode()) > limit:
            raise _invalid(field_name, f"A name is at most {limit} bytes on {platform}.")
        if is_reserved_word(platform, name):
            raise _invalid(field_name, f"{name!r} is a reserved word on {platform}.")
        if name.lower() in seen:
            raise _invalid(
                field_name, f"The {layer} and {seen[name.lower()]} Layers need different names."
            )
        seen[name.lower()] = layer

    rules = settings.naming_rules
    if rules.case_style not in ("lower", "upper"):
        raise _invalid(
            "naming_rules.case_style",
            f"Unknown case style {rules.case_style!r}; use lower or upper.",
        )
    prefixes = {
        "dimension_prefix": rules.dimension_prefix,
        "fact_prefix": rules.fact_prefix,
        "bridge_prefix": rules.bridge_prefix,
    }
    for field_name, prefix in prefixes.items():
        if prefix and (not _PREFIX.fullmatch(prefix) or len(prefix) > MAX_PREFIX_LENGTH):
            raise _invalid(
                f"naming_rules.{field_name}",
                f"A prefix is empty or starts with a letter, uses letters, digits and "
                f"underscores, and is at most {MAX_PREFIX_LENGTH} characters.",
            )
    used = [p.lower() for p in prefixes.values() if p]
    if len(used) != len(set(used)):
        raise _invalid("naming_rules", "Dimension, fact and bridge prefixes must differ.")

    audit_names = {
        "load_ts_column": rules.load_ts_column,
        "source_system_column": rules.source_system_column,
        "created_ts_column": rules.created_ts_column,
        "updated_ts_column": rules.updated_ts_column,
    }
    for field_name, name in audit_names.items():
        if not SAFE_IDENTIFIER.fullmatch(name) or len(name.encode()) > max_identifier_length(
            platform
        ):
            raise _invalid(
                f"naming_rules.{field_name}",
                "An audit column name uses letters, digits and underscores only, starts "
                f"with a letter or underscore and is at most {limit} bytes on {platform}.",
            )
        if is_reserved_word(platform, name):
            raise _invalid(
                f"naming_rules.{field_name}", f"{name!r} is a reserved word on {platform}."
            )
    if rules.load_ts_column.lower() == rules.source_system_column.lower():
        raise _invalid("naming_rules", "The two audit columns need different names.")
    model_audit = [
        rules.created_ts_column.lower(),
        rules.updated_ts_column.lower(),
        rules.source_system_column.lower(),
    ]
    if len(set(model_audit)) != len(model_audit):
        raise _invalid(
            "naming_rules", "The audit columns of Core and Mart tables need different names."
        )

    dates = settings.date_dimension
    if dates.start_year > dates.end_year:
        raise _invalid("date_dimension.end_year", "The end year is before the start year.")
    if dates.end_year - dates.start_year + 1 > MAX_DATE_RANGE_YEARS:
        raise _invalid(
            "date_dimension.end_year", f"The range is at most {MAX_DATE_RANGE_YEARS} years."
        )
    if len(set(dates.weekend_days)) != len(dates.weekend_days) or len(dates.weekend_days) > 3:
        raise _invalid("date_dimension.weekend_days", "Pick up to three different weekend days.")
    month = dates.fiscal_year_start_month
    if month is not None and not 1 <= month <= 12:
        raise _invalid("date_dimension.fiscal_year_start_month", "The month is 1 to 12.")


def _view(record: DataWarehouseRecord, *, platform_locked: bool = False) -> DataWarehouse:
    dates: dict[str, Any] = dict(record.date_dim_settings)
    dates["weekend_days"] = tuple(dates["weekend_days"])
    return DataWarehouse(
        id=record.id,
        workspace_id=record.workspace_id,
        target_platform=record.target_platform,  # type: ignore[arg-type]  # validated on write
        layer_schemas=LayerSchemas(**record.layer_physical_schemas),
        naming_rules=NamingRules(**record.naming_rules),
        date_dimension=DateDimension(**dates),
        set_up_at=record.set_up_at,
        updated_at=record.updated_at,
        version=record.version,
        platform_locked=platform_locked,
    )


def _write(record: DataWarehouseRecord, settings: _Settings) -> None:
    record.target_platform = settings.target_platform
    record.layer_physical_schemas = settings.layer_schemas.names()
    record.naming_rules = asdict(settings.naming_rules)
    dates = asdict(settings.date_dimension)
    dates["weekend_days"] = list(settings.date_dimension.weekend_days)
    record.date_dim_settings = dates


def _settings_fields(record: DataWarehouseRecord) -> dict[str, Any]:
    """The setup as flat audited fields: ``target_platform``, ``schemas.core``,
    ``naming_rules.<rule>``, ``date_dimension.<setting>``."""
    return {
        "target_platform": record.target_platform,
        **{f"schemas.{k}": v for k, v in record.layer_physical_schemas.items()},
        **{f"naming_rules.{k}": v for k, v in record.naming_rules.items()},
        **{f"date_dimension.{k}": v for k, v in record.date_dim_settings.items()},
    }


def _audit_settings(
    db: Session,
    user: User,
    record: DataWarehouseRecord,
    before: dict[str, Any] | None,
    at: datetime,
) -> None:
    """Audit a setup or a change to it as an edit of the Data Warehouse, changed fields
    only."""
    after = _settings_fields(record)
    changed = [f for f in after if before is None or before.get(f) != after[f]]
    if not changed:
        return
    record_audit(
        db,
        workspace_id=record.workspace_id,
        actor_id=user.id,
        action="edit",
        entity_type="data_warehouse",
        entity_id=record.id,
        object_name="Data Warehouse",
        old=None if before is None else {f: before.get(f) for f in changed},
        new={f: after[f] for f in changed},
        at=at,
    )


class DataWarehouseService:
    """The "Set up Data Warehouse" step and what it records. Every method that acts for
    a user authorizes through the Workspace policy first."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        has_formulas: Callable[[uuid.UUID], bool] | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._has_formulas = has_formulas
        """``workspace_id`` to whether a KPI holds formula SQL (``warehouse`` cannot read KPIs,
        so the composition root fills this port)."""

    def get(self, user: User, workspace_id: uuid.UUID) -> DataWarehouse | None:
        """The Workspace's Data Warehouse, or ``None`` before it is set up (any member)."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            record = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if record is None:
                return None
            return _view(record, platform_locked=self._platform_locked(db, record))

    def _platform_locked(self, db: Session, record: DataWarehouseRecord) -> bool:
        """Whether the Data Warehouse has tables or KPI formulas, whose types and SQL depend on
        its target platform."""
        has_tables = db.scalar(
            sa.select(DwTableRecord.id).where(DwTableRecord.data_warehouse_id == record.id).limit(1)
        )
        return bool(has_tables or (self._has_formulas and self._has_formulas(record.workspace_id)))

    def settings_of(self, workspace_id: uuid.UUID) -> DataWarehouse | None:
        """The Data Warehouse of ``workspace_id`` without a permission check, for other
        modules that already authorized the caller (they need its platform and rules)."""
        with Session(self._engine) as db:
            record = db.scalars(
                sa.select(DataWarehouseRecord).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            return _view(record) if record is not None else None

    def set_up(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        target_platform: TargetPlatform,
        layer_schemas: LayerSchemas = LayerSchemas(),
        naming_rules: NamingRules = NamingRules(),
        date_dimension: DateDimension = DateDimension(),
    ) -> DataWarehouse:
        """Set the Data Warehouse up (editors and owners). 409 ``already_set_up`` if it is."""
        self._workspaces.authorize(user, Action.SET_UP_DATA_WAREHOUSE, workspace_id)
        settings = _Settings(target_platform, layer_schemas, naming_rules, date_dimension)
        _validate(settings)
        now = self._clock()
        record = DataWarehouseRecord(
            id=uuid.uuid4(), workspace_id=workspace_id, set_up_at=now, updated_at=now, version=1
        )
        _write(record, settings)
        try:
            with Session(self._engine) as db, db.begin():
                db.add(record)
                db.flush()
                _audit_settings(db, user, record, None, now)
                return _view(record)
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint == WORKSPACE_UNIQUE:
                raise ApiError(
                    409, "already_set_up", "This Workspace's Data Warehouse is already set up."
                ) from None
            raise

    def update(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        version: int,
        target_platform: TargetPlatform | None = None,
        layer_schemas: LayerSchemas | None = None,
        naming_rules: NamingRules | None = None,
        date_dimension: DateDimension | None = None,
    ) -> DataWarehouse:
        """Change the settings (``None``: leave as is). Editors and owners may, except
        that changing the platform is for owners (403 ``forbidden``) and is refused once the Data
        Warehouse has tables or KPI formulas (409 ``platform_locked``).
        The names of the Core and Mart audit columns stay as they are once such a table
        exists (409 ``audit_names_in_use``). 404
        ``not_set_up`` before setup; 409 ``version_conflict`` if ``version`` is stale."""
        self._workspaces.authorize(user, Action.SET_UP_DATA_WAREHOUSE, workspace_id)
        with Session(self._engine) as db, db.begin():
            record = db.scalars(
                sa.select(DataWarehouseRecord)
                .where(DataWarehouseRecord.workspace_id == workspace_id)
                .with_for_update()
            ).first()
            if record is None:
                raise ApiError(404, "not_set_up", "The Data Warehouse has not been set up yet.")
            if record.version != version:
                raise ApiError(
                    409,
                    "version_conflict",
                    "Someone else changed the Data Warehouse since you loaded it. "
                    "Reload and try again.",
                    {"current_version": record.version},
                )
            current = _view(record)
            if target_platform is not None and target_platform != current.target_platform:
                self._workspaces.authorize(user, Action.CHANGE_DW_PLATFORM, workspace_id)
                if self._platform_locked(db, record):
                    raise ApiError(
                        409,
                        "platform_locked",
                        "The target platform is locked: the Data Warehouse already has tables or "
                        "KPI formulas whose types and SQL depend on it.",
                    )
            if naming_rules is not None:
                self._ensure_audit_names_kept(db, record, current.naming_rules, naming_rules)
            settings = _Settings(
                target_platform or current.target_platform,
                layer_schemas or current.layer_schemas,
                naming_rules or current.naming_rules,
                date_dimension or current.date_dimension,
            )
            _validate(settings)
            before = _settings_fields(record)
            _write(record, settings)
            record.version += 1
            record.updated_at = self._clock()
            db.flush()
            _audit_settings(db, user, record, before, record.updated_at)
            return _view(record, platform_locked=self._platform_locked(db, record))

    @staticmethod
    def _ensure_audit_names_kept(
        db: Session, record: DataWarehouseRecord, current: NamingRules, wanted: NamingRules
    ) -> None:
        """Every Core and Mart table carries audit columns named by these rules, as system
        columns nobody can rename or delete: once one exists, a new name would leave the old
        column beside the new one. 409 ``audit_names_in_use``."""
        DataWarehouseService._ensure_staging_audit_names_kept(db, record, current, wanted)
        changed = [f for f in AUDIT_NAME_RULES if getattr(wanted, f) != getattr(current, f)]
        if not changed:
            return
        in_use = db.scalar(
            sa.select(DwTableRecord.id)
            .where(
                DwTableRecord.data_warehouse_id == record.id,
                DwTableRecord.layer.in_(("core", "mart")),
                DwTableRecord.kind != "generated",
                DwTableRecord.status != DELETED,
            )
            .limit(1)
        )
        if in_use is not None:
            raise ApiError(
                409,
                "audit_names_in_use",
                "The audit column names cannot be changed once Core or Mart tables exist: "
                "their audit columns already use them.",
                {"fields": [f"naming_rules.{f}" for f in changed]},
            )

    @staticmethod
    def _ensure_staging_audit_names_kept(
        db: Session, record: DataWarehouseRecord, current: NamingRules, wanted: NamingRules
    ) -> None:
        """Staging Tables carry the load-timestamp and System Code columns under these names;
        once one exists, a new name would leave the old column beside the new one. 409
        ``audit_names_in_use``."""
        changed = [f for f in STAGING_AUDIT_NAME_RULES if getattr(wanted, f) != getattr(current, f)]
        if not changed:
            return
        in_use = db.scalar(
            sa.select(DwTableRecord.id)
            .where(
                DwTableRecord.data_warehouse_id == record.id,
                DwTableRecord.layer == "staging",
                DwTableRecord.status != DELETED,
            )
            .limit(1)
        )
        if in_use is not None:
            raise ApiError(
                409,
                "audit_names_in_use",
                "The audit column names cannot be changed once Staging Tables exist: "
                "their audit columns already use them.",
                {"fields": [f"naming_rules.{f}" for f in changed]},
            )
