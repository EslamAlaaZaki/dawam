"""The AI review of the whole Data Warehouse (spec §6.11, story 122).

The ``ai_review`` job (assistant module) reads the design with ``review``, asks the
Workspace's agent model once, and saves what it answered with ``store``: a score out of 100
with a one-line reason for each area (KPIs, Staging, Core, Mart) and findings about what the
rules cannot judge. ``store`` validates the answer: an area with nothing to score is left
out (it is "not scored", not 0), unknown areas and severities are dropped, a ``table_id``
that is not a table of this Data Warehouse becomes null, and every text is redacted and
length-capped. A finding's ``category`` is a short label the AI chose.

The **AI score** is the floor of the plain average of the scored areas, graded like the
Checks score but with no error cap (``ai_score``). It is advice only: it never touches the
Checks score.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
from .scoring import grade_of
from .tables import AiEvaluationRecord, DataWarehouseRecord, DwTableRecord

AREAS = ("kpis", "staging", "core", "mart")
LAYERS = ("staging", "core", "mart")
SEVERITIES = ("high", "medium", "low")
MAX_FINDINGS = 50
MAX_REVIEW_TABLES = 200
TITLE_MAX_LENGTH = 200
CATEGORY_MAX_LENGTH = 40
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


def ai_score(scores: Sequence[int]) -> tuple[int | None, str | None]:
    """The AI score (the floor of the plain average) and its grade; ``(None, None)`` when no
    area was scored."""
    if not scores:
        return None, None
    score = math.floor(sum(scores) / len(scores))
    return score, grade_of(score)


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
    )


def _area_scores(raw: Any, scorable: set[str]) -> dict[str, dict[str, Any]]:
    """The scores of the areas that have something to score; anything else is dropped."""
    if not isinstance(raw, Mapping):
        return {}
    kept: dict[str, dict[str, Any]] = {}
    for area in AREAS:
        entry = raw.get(area)
        if area not in scorable or not isinstance(entry, Mapping):
            continue
        value = entry.get("score")
        if isinstance(value, bool) or not isinstance(value, int | float):
            continue
        if not math.isfinite(value):  # JSON allows Infinity and NaN
            continue
        kept[area] = {
            "score": max(0, min(100, round(value))),
            "reason": _text(entry.get("reason"), REASON_MAX_LENGTH),
        }
    return kept


def _findings(raw: Any, tables: Mapping[uuid.UUID, str]) -> list[dict[str, Any]]:
    """The valid findings, high severity first. One with an unknown area or severity, or
    without a title or detail, is dropped; a ``table_id`` outside ``tables`` becomes null."""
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
                "category": _text(item.get("category"), CATEGORY_MAX_LENGTH) or "Other",
                "severity": severity,
                "area": area,
                "table_id": str(table_id) if table_id else None,
                "table": tables[table_id] if table_id else None,
                "suggestion": _text(item.get("suggestion"), TEXT_MAX_LENGTH),
            }
        )
    kept.sort(key=lambda f: SEVERITIES.index(f["severity"]))
    return kept[:MAX_FINDINGS]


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


def _mapping(view: TableMappingView) -> dict[str, Any]:
    """A table's mapping in brief: the tables it (each branch) reads and how each column is
    filled. Never an expression: the SQL may quote a value."""
    if view.branches:
        return {
            "integration_rule": redact_text(view.integration_rule)
            if view.integration_rule
            else None,
            "branches": [
                {"name": b.name, "reads": _reads(b.columns), "columns": _filled(b.columns)}
                for b in view.branches
            ],
        }
    return {"reads": _reads(view.columns), "columns": _filled(view.columns)}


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
        ``MAX_REVIEW_TABLES``) with their fields and columns (system columns flagged), a
        Staging Table's source table and, for Core and Mart, a summary of the mapping: the
        tables each branch reads and how each column is filled, never its SQL. A field that
        is not set is left out. Metadata only, never a value (any member); 404 before set
        up."""
        summaries = self._model.list_tables(user, workspace_id)
        with Session(self._engine) as db:
            if self._warehouse_id(db, workspace_id) is None:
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
        for summary in ordered[:MAX_REVIEW_TABLES]:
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
            "layers": layers,
            "tables_read": min(len(ordered), MAX_REVIEW_TABLES),
            "truncated": len(ordered) > MAX_REVIEW_TABLES,
        }

    def store(
        self,
        user: User,
        workspace_id: uuid.UUID,
        answer: Mapping[str, Any],
        *,
        tables_read: int,
        kpis_read: int,
        truncated: bool,
        job_id: uuid.UUID | None = None,
        every_area: bool = False,
    ) -> AiEvaluation:
        """Validate the model's ``answer`` (``area_scores`` and ``findings``) and save it as
        a review (owners and editors; refused in an archived Workspace). An area is scored
        only when it has tables (KPIs: when ``kpis_read``). With ``every_area``, an answer
        that scores some areas but leaves out another it could score is refused (422
        ``missing_area_scores``): the AI score would average part of the warehouse."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        summaries = self._model.list_tables(user, workspace_id)
        scorable = {s.layer for s in summaries} & set(LAYERS)
        if kpis_read:
            scorable.add("kpis")
        tables = {s.id: f"{s.layer}.{s.name}" for s in summaries}
        area_scores = _area_scores(answer.get("area_scores"), scorable)
        findings = _findings(answer.get("findings"), tables)
        if scorable and not area_scores and not findings:
            raise ApiError(
                422,
                "empty_review",
                "The review has no valid area score and no valid finding, so it was not "
                f"saved. Score each area with tables ({', '.join(sorted(scorable))}) as an "
                "integer from 0 to 100 with a reason; each finding needs a title, a detail, a "
                "severity (high, medium or low) and one of those areas.",
            )
        missing = sorted(scorable - set(area_scores))
        if every_area and area_scores and missing:
            raise ApiError(
                422,
                "missing_area_scores",
                f"The review leaves out {', '.join(missing)}, which "
                f"{'has' if len(missing) == 1 else 'have'} something to score, so it was not "
                "saved yet. Call submit_ai_review again with a score and reason for "
                f"{', '.join(missing)}; the scores and findings you sent are kept.",
            )
        with Session(self._engine) as db, db.begin():
            warehouse_id = self._warehouse_id(db, workspace_id)
            if warehouse_id is None:
                raise _not_set_up()
            record = AiEvaluationRecord(
                id=uuid.uuid4(),
                data_warehouse_id=warehouse_id,
                area_scores=area_scores,
                findings=findings,
                tables_read=tables_read,
                kpis_read=kpis_read,
                truncated=truncated,
                job_id=job_id,
                created_by=user.id,
                created_at=self._clock(),
            )
            db.add(record)
            db.flush()
            return _view(record)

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
