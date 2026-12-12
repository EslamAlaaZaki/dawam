"""The AI review of the whole Data Warehouse (spec §6.11, story 122).

The ``ai_review`` job (assistant module) reads the design with ``review``, has the
Workspace's agent model review it pass by pass, and saves the findings with ``store``.
``store`` validates them: unknown areas and severities are dropped, a ``category`` outside the
fixed ones becomes ``Other``, a ``table_id`` that is not a table of this Data Warehouse
becomes null, and every text is redacted and length-capped. A finding keeps the AI's own
label as its ``topic``.

The score is computed by code from the findings (``review_scoring``): a score out of 100
with a one-line reason for each area (KPIs, Staging, Core, Mart) that has something to
review (an area with nothing is "not scored", not 0), and the **AI score**, the floor of the
scored areas' average. It is advice only: it never touches the Checks score.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.sources import StagingSourceService, accepted_pii_column_ids
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .mapping_service import ColumnMappingView, MappingService, TableMappingView
from .model_service import ModelColumn, ModelService
from .pii_propagation import PiiPropagation, propagate_pii
from .review_scoring import AREAS, CATEGORIES, OTHER, SCORING, SEVERITIES, ai_score, score_areas
from .tables import AiEvaluationRecord, DataWarehouseRecord, DwTableRecord

LAYERS = ("staging", "core", "mart")
MAX_FINDINGS = 500
"""The most findings a review stores (high severity first); it is scored on all of them."""
TITLE_MAX_LENGTH = 200
TOPIC_MAX_LENGTH = 40
REASON_MAX_LENGTH = 300
TEXT_MAX_LENGTH = 2000
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class AreaScore:
    score: int
    reason: str


@dataclass(frozen=True)
class AiEvaluation:
    id: uuid.UUID
    area_scores: dict[str, AreaScore]
    """The scored areas only, in ``AREAS`` order."""
    score: int | None
    """``ai_score`` of the areas; ``None`` when none was scored."""
    grade: str | None
    findings: list[dict[str, Any]]
    """High severity first."""
    tables_read: int
    kpis_read: int
    truncated: bool
    job_id: uuid.UUID | None
    created_by: uuid.UUID | None
    created_at: datetime
    scoring_version: int | None = None
    """The ``SCORING`` version the scores were computed with; ``None``: the AI chose them."""
    findings_scored: int = 0
    """Right after ``store``: the valid findings scored, the stored ones and any past
    ``MAX_FINDINGS`` (not kept: 0 on a review read back)."""


def _not_set_up() -> ApiError:
    return ApiError(404, "not_found", "The Data Warehouse is not set up yet.")


def _text(value: Any, limit: int) -> str:
    """A model-written string, redacted, on one line when short, and cut to ``limit``."""
    text = value.strip() if isinstance(value, str) else ""
    if limit <= REASON_MAX_LENGTH:
        text = _SPACES.sub(" ", text)
    return redact_text(text).strip()[:limit]


def _view(record: AiEvaluationRecord) -> AiEvaluation:
    areas = {
        area: AreaScore(int(record.area_scores[area]["score"]), record.area_scores[area]["reason"])
        for area in AREAS
        if area in record.area_scores
    }
    score, grade = ai_score([a.score for a in areas.values()])
    return AiEvaluation(
        record.id,
        areas,
        score,
        grade,
        list(record.findings),
        record.tables_read,
        record.kpis_read,
        record.truncated,
        record.job_id,
        record.created_by,
        record.created_at,
        record.scoring_version,
    )


def _findings(raw: Any, tables: Mapping[uuid.UUID, str]) -> list[dict[str, Any]]:
    """The valid findings, high severity first. One with an unknown area or severity, or
    without a title or detail, is dropped; a ``category`` outside ``CATEGORIES`` becomes
    ``Other``; a ``table_id`` outside ``tables`` becomes null."""
    kept: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, Mapping):
            continue
        area, severity = item.get("area"), item.get("severity")
        title = _text(item.get("title"), TITLE_MAX_LENGTH)
        detail = _text(item.get("detail"), TEXT_MAX_LENGTH)
        if area not in AREAS or severity not in SEVERITIES or not title or not detail:
            continue
        try:
            table_id: uuid.UUID | None = uuid.UUID(str(item.get("table_id")))
        except ValueError:
            table_id = None
        if table_id not in tables:
            table_id = None
        kept.append(
            {
                "title": title,
                "detail": detail,
                "category": item.get("category") if item.get("category") in CATEGORIES else OTHER,
                "topic": _text(item.get("topic"), TOPIC_MAX_LENGTH),
                "severity": severity,
                "area": area,
                "table_id": str(table_id) if table_id else None,
                "table": tables[table_id] if table_id else None,
                "suggestion": _text(item.get("suggestion"), TEXT_MAX_LENGTH),
            }
        )
    kept.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    return kept


FILLED_BY = {"derived": "expression"}
"""How a column is filled, as the review names a mapping type (the rest keep their name)."""


def _compact(fields: dict[str, Any]) -> dict[str, Any]:
    """``fields`` without the ones that are not set (``None``, empty)."""
    return {k: v for k, v in fields.items() if v is not None and v != "" and v != []}


def _column(
    column: ModelColumn, names: Mapping[uuid.UUID, str], pii: PiiPropagation
) -> dict[str, Any]:
    references = column.references_table_id
    return _compact(
        {
            "name": column.name,
            "type": column.data_type,
            "role": column.role,
            "nullable": column.is_nullable,
            "references": names.get(references) if references else None,
            "additivity": column.additivity,
            "scd_type_override": column.scd_type_override,
            "role_name": redact_text(column.role_name) if column.role_name else None,
            "description": redact_text(column.description),
            "semantic_type": column.semantic_type,
            # Whether it holds PII, never the handling note's text.
            "pii": "hashed"
            if column.id in pii.pseudonymised_columns
            else "derived"
            if column.id in pii.derived_columns
            else None,
            "system": True if column.is_system else None,
        }
    )


def _filled(columns: Sequence[ColumnMappingView]) -> dict[str, str]:
    return {c.column_name: FILLED_BY.get(c.mapping_type, c.mapping_type) for c in columns}


def _reads(columns: Sequence[ColumnMappingView]) -> list[str]:
    return sorted({i.table_name for c in columns for i in (*c.inputs, *c.uses)})


def _sql(columns: Sequence[ColumnMappingView]) -> dict[str, str]:
    return {c.column_name: redact_text(c.sql_expression) for c in columns if c.sql_expression}


def _mapping(view: TableMappingView) -> dict[str, Any]:
    """A table's mapping: the tables it (each branch) reads, how each column is filled and
    its SQL, and a branch's FROM, joins, filters and grouping, redacted like any text."""
    if view.branches:
        return {
            "integration_rule": redact_text(view.integration_rule)
            if view.integration_rule
            else None,
            "branches": [
                _compact(
                    {
                        "name": b.name,
                        "reads": _reads(b.columns),
                        "columns": _filled(b.columns),
                        "from": redact_text(b.driving_input),
                        "joins": redact_text(b.joins),
                        "filters": redact_text(b.filters),
                        "group_by": redact_text(b.group_by) if b.group_by else None,
                        "having": redact_text(b.having) if b.having else None,
                        "sql": _sql(b.columns) or None,
                    }
                )
                for b in view.branches
            ],
        }
    return _compact(
        {"reads": _reads(view.columns), "columns": _filled(view.columns), "sql": _sql(view.columns)}
    )


class EvaluationService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        model: ModelService,
        clock: Clock,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._model = model
        self._clock = clock
        self._mappings = MappingService(engine, workspaces=workspaces, clock=clock)
        self._sources = StagingSourceService(engine)

    def review(self, user: User, workspace_id: uuid.UUID) -> dict[str, Any]:
        """What the AI reads: every Layer's tables (Staging, Core, Mart, at most
        none left out) with their fields and columns (system columns flagged), a
        Staging Table's source table and, for Core and Mart, the mapping: the tables each
        branch reads, how each column is filled and its SQL (redacted). A field that is not
        set is left out. Metadata only, never a sampled value (any member); 404 before set
        up."""
        summaries = self._model.list_tables(user, workspace_id)
        with Session(self._engine) as db:
            platform = db.scalars(
                sa.select(DataWarehouseRecord.target_platform).where(
                    DataWarehouseRecord.workspace_id == workspace_id
                )
            ).first()
            if platform is None:
                raise _not_set_up()
            sources = dict(
                db.execute(
                    sa.select(DwTableRecord.id, DwTableRecord.source_table_id).where(
                        DwTableRecord.id.in_([s.id for s in summaries]),
                        DwTableRecord.source_table_id.is_not(None),
                    )
                ).all()
            )
            pii = propagate_pii(db, accepted_pii_column_ids(db, workspace_id))
        source_names = {
            t.id: f"{t.db_schema}.{t.name}"
            for system in self._sources.read(workspace_id, include_removed=True)
            for t in system.tables
        }
        mappings = {v.table_id: _mapping(v) for v in self._mappings.table_views(workspace_id)}
        ordered = sorted(
            (s for s in summaries if s.layer in LAYERS), key=lambda s: LAYERS.index(s.layer)
        )
        names = {s.id: f"{s.layer}.{s.name}" for s in summaries}
        layers: dict[str, list[dict[str, Any]]] = {layer: [] for layer in LAYERS}
        for summary in ordered:
            table = self._model.get_table(user, workspace_id, summary.id)
            source = sources.get(table.id)
            shown = {
                "id": table.id,
                "name": table.name,
                "kind": table.kind,
                "fact_type": table.fact_type,
                "grain": redact_text(table.grain) if table.grain else None,
                "scd_type": table.scd_type,
                "is_conformed": table.is_conformed,
                "is_aggregate": table.is_aggregate,
                "generated": table.kind == "generated",
                "unknown_member": table.unknown_member is not None,
                "description": redact_text(table.description),
                "source_table": source_names.get(source) if source else None,
                "mapping": mappings.get(table.id),
                "columns": [_column(c, names, pii) for c in table.columns],
            }
            layers[summary.layer].append(_compact(shown))
        return {
            "platform": platform,
            "layers": layers,
            "tables_read": len(ordered),
        }

    def store(
        self,
        user: User,
        workspace_id: uuid.UUID,
        findings: Sequence[Mapping[str, Any]],
        *,
        tables_read: int,
        kpis_read: int,
        truncated: bool,
        job_id: uuid.UUID | None = None,
        unreviewed: Mapping[str, Sequence[str]] | None = None,
    ) -> AiEvaluation:
        """Validate the ``findings`` and save them as a review, scored by ``SCORING``
        (owners and editors; refused in an archived Workspace). An area is scored only when
        it has tables (KPIs: when ``kpis_read``); ``unreviewed`` names what each area's
        failed batches left out, in its reason."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        summaries = self._model.list_tables(user, workspace_id)
        scorable = {s.layer for s in summaries} & set(LAYERS)
        if kpis_read:
            scorable.add("kpis")
        tables = {s.id: f"{s.layer}.{s.name}" for s in summaries}
        kept = _findings(list(findings), tables)
        with Session(self._engine) as db, db.begin():
            warehouse_id = self._warehouse_id(db, workspace_id)
            if warehouse_id is None:
                raise _not_set_up()
            record = AiEvaluationRecord(
                id=uuid.uuid4(),
                data_warehouse_id=warehouse_id,
                area_scores=score_areas(kept, scorable, unreviewed=unreviewed),
                findings=kept[:MAX_FINDINGS],
                scoring_version=SCORING.version,
                tables_read=tables_read,
                kpis_read=kpis_read,
                truncated=truncated,
                job_id=job_id,
                created_by=user.id,
                created_at=self._clock(),
            )
            db.add(record)
            db.flush()
            return replace(_view(record), findings_scored=len(kept))

    def list(self, user: User, workspace_id: uuid.UUID, *, limit: int = 10) -> list[AiEvaluation]:
        """The reviews, newest first (any member); 404 before set up."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            warehouse_id = self._warehouse_id(db, workspace_id)
            if warehouse_id is None:
                raise _not_set_up()
            return [
                _view(r)
                for r in db.scalars(
                    sa.select(AiEvaluationRecord)
                    .where(AiEvaluationRecord.data_warehouse_id == warehouse_id)
                    .order_by(AiEvaluationRecord.created_at.desc(), AiEvaluationRecord.id.desc())
                    .limit(limit)
                )
            ]

    def get(
        self, user: User, workspace_id: uuid.UUID, review_id: uuid.UUID | None = None
    ) -> AiEvaluation | None:
        """One review, or the latest without ``review_id`` (any member); ``None`` when there
        is none. 404 ``not_found`` for a review of another Data Warehouse."""
        if review_id is None:
            latest = self.list(user, workspace_id, limit=1)
            return latest[0] if latest else None
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            record = db.get(AiEvaluationRecord, review_id)
            if record is None or record.data_warehouse_id != self._warehouse_id(db, workspace_id):
                raise ApiError(404, "not_found", "AI review not found.")
            return _view(record)

    def by_job(self, workspace_id: uuid.UUID, job_id: uuid.UUID) -> AiEvaluation | None:
        """The review the ``ai_review`` job ``job_id`` stored, if it stored one (its handler
        asks, so a resumed job never stores a second). Authorizes nothing: the job has."""
        with Session(self._engine) as db:
            record = db.scalars(
                sa.select(AiEvaluationRecord)
                .join(
                    DataWarehouseRecord,
                    DataWarehouseRecord.id == AiEvaluationRecord.data_warehouse_id,
                )
                .where(
                    DataWarehouseRecord.workspace_id == workspace_id,
                    AiEvaluationRecord.job_id == job_id,
                )
            ).first()
            return _view(record) if record is not None else None

    @staticmethod
    def _warehouse_id(db: Session, workspace_id: uuid.UUID) -> uuid.UUID | None:
        return db.scalars(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == workspace_id
            )
        ).first()
