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
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .model_service import ModelService
from .scoring import grade_of
from .tables import AiEvaluationRecord, DataWarehouseRecord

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

    def review(self, user: User, workspace_id: uuid.UUID) -> dict[str, Any]:
        """What the AI reads: every Layer's tables (Staging, Core, Mart, at most
        ``MAX_REVIEW_TABLES``) with kind, fact type, grain, SCD type, conformance,
        description and non-system columns. Metadata only, never a value (any member); 404
        before set up."""
        summaries = self._model.list_tables(user, workspace_id)
        with Session(self._engine) as db:
            if self._warehouse_id(db, workspace_id) is None:
                raise _not_set_up()
        ordered = sorted(
            (s for s in summaries if s.layer in LAYERS), key=lambda s: LAYERS.index(s.layer)
        )
        names = {s.id: f"{s.layer}.{s.name}" for s in summaries}
        layers: dict[str, list[dict[str, Any]]] = {layer: [] for layer in LAYERS}
        for summary in ordered[:MAX_REVIEW_TABLES]:
            table = self._model.get_table(user, workspace_id, summary.id)
            layers[summary.layer].append(
                {
                    "id": table.id,
                    "name": table.name,
                    "kind": table.kind,
                    "fact_type": table.fact_type,
                    "grain": table.grain,
                    "scd_type": table.scd_type,
                    "is_conformed": table.is_conformed,
                    "description": redact_text(table.description),
                    "columns": [
                        {
                            "name": c.name,
                            "type": c.data_type,
                            "role": c.role,
                            "references": names.get(c.references_table_id)
                            if c.references_table_id
                            else None,
                        }
                        for c in table.columns
                        if not c.is_system
                    ],
                }
            )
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
    ) -> AiEvaluation:
        """Validate the model's ``answer`` (``area_scores`` and ``findings``) and save it as
        a review (owners and editors; refused in an archived Workspace). An area is scored
        only when it has tables (KPIs: when ``kpis_read``)."""
        self._workspaces.authorize(user, Action.EDIT_DW_SCHEMA, workspace_id)
        summaries = self._model.list_tables(user, workspace_id)
        scorable = {s.layer for s in summaries} & set(LAYERS)
        if kpis_read:
            scorable.add("kpis")
        tables = {s.id: f"{s.layer}.{s.name}" for s in summaries}
        with Session(self._engine) as db, db.begin():
            warehouse_id = self._warehouse_id(db, workspace_id)
            if warehouse_id is None:
                raise _not_set_up()
            record = AiEvaluationRecord(
                id=uuid.uuid4(),
                data_warehouse_id=warehouse_id,
                area_scores=_area_scores(answer.get("area_scores"), scorable),
                findings=_findings(answer.get("findings"), tables),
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

    @staticmethod
    def _warehouse_id(db: Session, workspace_id: uuid.UUID) -> uuid.UUID | None:
        return db.scalars(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == workspace_id
            )
        ).first()
