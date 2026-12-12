"""``/api/v1/workspaces/{id}/data-warehouse/evaluations``: the AI review page (spec §6.11).

``POST`` starts an ``ai_review`` job (owners and editors); ``GET`` lists the stored reviews,
newest first, with the job running now and the latest one's failure; ``.../dismiss`` and
``.../restore`` take a finding of the latest review out of its score and back (owners and
editors). Handlers only translate
HTTP to ``AiReviewJobs`` and ``EvaluationService`` calls; the services authorize.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, Field

from dawam.modules.auth import CurrentUser
from dawam.modules.files import FileServiceDep
from dawam.modules.warehouse import AiEvaluation
from dawam.platform.errors import ApiError

from . import ai_review_report
from .api import AssistantServiceDep

router = APIRouter(
    prefix="/workspaces/{workspace_id}/data-warehouse/evaluations", tags=["evaluations"]
)

Area = Literal["kpis", "staging", "core", "mart"]


class AiReviewAuthor(BaseModel):
    user_id: uuid.UUID
    display_name: str


class AiReviewDismissal(BaseModel):
    by: AiReviewAuthor | None = Field(description="Null once the account is gone.")
    at: datetime
    reason: str | None
    earlier: bool = Field(description="Dismissed in an earlier review and carried over.")


class AiReviewFinding(BaseModel):
    id: uuid.UUID
    title: str
    detail: str
    category: str = Field(
        description="One of the fixed categories, e.g. `Grain and additivity` or `Other`."
    )
    severity: Literal["high", "medium", "low"]
    area: Area
    table_id: uuid.UUID | None
    table: str | None = Field(description="The table's `layer.name` at review time.")
    suggestion: str
    dismissed: AiReviewDismissal | None = Field(
        description="Set when a member dismissed it: it does not count in the score."
    )


class AiReviewAreaScore(BaseModel):
    score: int = Field(ge=0, le=100)
    reason: str = Field(
        description="One line built by code: the categories that lost points, most first."
    )


class AiReview(BaseModel):
    id: uuid.UUID
    area_scores: dict[Area, AiReviewAreaScore] = Field(
        description="The scored areas only: an area with nothing to score is left out. Each "
        "score is computed by rule from the findings."
    )
    score: int | None = Field(
        description="The AI score: the floor of the scored areas' average; null when none was "
        "scored. Advice only, separate from the Checks score."
    )
    grade: Literal["A", "B", "C", "D", "F"] | None
    score_with_dismissed: int | None = Field(
        description="The AI score with the dismissed findings counted; null when none is."
    )
    findings: list[AiReviewFinding] = Field(
        description="High severity first, the dismissed ones too."
    )
    tables_read: int
    kpis_read: int
    truncated: bool = Field(description="The AI read only part of a larger Data Warehouse.")
    created_by: AiReviewAuthor | None = Field(description="Null once the account is gone.")
    created_at: datetime


class AiReviewList(BaseModel):
    items: list[AiReview] = Field(description="Newest first.")
    running_job_id: uuid.UUID | None = Field(
        description="The `ai_review` job queued or running now, if any."
    )
    last_failure_at: datetime | None = Field(
        description="When the latest `ai_review` job failed, if it failed after the newest review."
    )
    last_failure_reason: str | None = Field(description="Why, in one short line.")
    has_agent_model: bool = Field(description="Whether an AI review can run in this Workspace.")


class DismissFinding(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class AiReviewJob(BaseModel):
    job_id: uuid.UUID
    title: str
    status: Literal["queued", "running", "paused", "succeeded", "failed", "cancelled"]


def _author(user_id: Any, names: dict[uuid.UUID, str]) -> AiReviewAuthor | None:
    found = uuid.UUID(str(user_id)) if user_id else None
    if found is None or found not in names:
        return None
    return AiReviewAuthor(user_id=found, display_name=names[found])


def _finding(
    finding: dict[str, Any], review_id: uuid.UUID, names: dict[uuid.UUID, str]
) -> AiReviewFinding:
    dismissed = finding.get("dismissed")
    return AiReviewFinding.model_validate(
        finding
        | {
            "dismissed": AiReviewDismissal(
                by=_author(dismissed.get("by"), names),
                at=dismissed["at"],
                reason=dismissed.get("reason"),
                earlier=dismissed.get("review_id") != str(review_id),
            )
            if dismissed
            else None
        }
    )


def _people(reviews: list[AiEvaluation]) -> set[uuid.UUID]:
    """Who ran the reviews and who dismissed their findings."""
    found = {r.created_by for r in reviews if r.created_by is not None}
    for review in reviews:
        for finding in review.findings:
            by = (finding.get("dismissed") or {}).get("by")
            if by:
                found.add(uuid.UUID(str(by)))
    return found


def _out(review: AiEvaluation, names: dict[uuid.UUID, str]) -> AiReview:
    return AiReview(
        id=review.id,
        area_scores={
            area: AiReviewAreaScore(score=s.score, reason=s.reason)  # type: ignore[misc]
            for area, s in review.area_scores.items()
        },
        score=review.score,
        grade=review.grade,  # type: ignore[arg-type]  # grade_of's letters
        score_with_dismissed=review.score_with_dismissed,
        findings=[_finding(f, review.id, names) for f in review.findings],
        tables_read=review.tables_read,
        kpis_read=review.kpis_read,
        truncated=review.truncated,
        created_by=_author(review.created_by, names),
        created_at=review.created_at,
    )


@router.get("", operation_id="listAiEvaluations", response_model=AiReviewList)
def list_evaluations(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> AiReviewList:
    """The AI reviews, newest first (any member), with the review job running now and the
    latest one's failure. 404 before the Data Warehouse is set up."""
    jobs = assistant.ai_review()
    reviews = jobs.reviews(user, workspace_id, limit=limit)
    state = jobs.state(user, workspace_id, reviews[0] if reviews else None)
    names = jobs.names(_people(reviews))
    return AiReviewList(
        items=[_out(r, names) for r in reviews],
        running_job_id=state.running_job_id,
        last_failure_at=state.last_failure_at,
        last_failure_reason=state.last_failure_reason,
        has_agent_model=state.has_agent_model,
    )


@router.get(
    "/report",
    operation_id="downloadAiReviewReport",
    response_class=Response,
    responses={
        200: {
            "content": {
                "text/markdown": {},
                ai_review_report.XLSX_MIME: {},
                "application/pdf": {},
            },
            "description": "The latest AI review report.",
        }
    },
)
def download_ai_review_report(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
    files: FileServiceDep,
    format: Annotated[
        Literal["pdf", "md", "xlsx"],
        Query(description="`pdf`, `md` (Markdown) or `xlsx` (Scores, Findings, Dismissed)."),
    ] = "md",
) -> Response:
    """The latest AI review as a report (any member): the AI score, each area's score and
    reason, the findings by area (high severity first) and, at the end, the dismissed
    findings with who dismissed them, when and why. Only what the AI review page shows.
    `pdf` renders the Markdown as a PDF (`ai-review.pdf`). 404 `not_found` before the Data
    Warehouse is set up or when no review has run."""
    jobs = assistant.ai_review()
    reviews = jobs.reviews(user, workspace_id, limit=1)
    if not reviews:
        raise ApiError(404, "not_found", "No AI review has run yet.")
    review = _out(reviews[0], jobs.names(_people(reviews)))
    if format == "xlsx":
        return _report_response(
            "ai-review.xlsx", ai_review_report.XLSX_MIME, ai_review_report.xlsx(review)
        )
    data = ai_review_report.markdown(review).encode()
    if format == "pdf":
        pdf = files.markdown_pdf(workspace_id, "ai-review.md", data)
        return _report_response(pdf.name, pdf.mime, pdf.data)
    return _report_response("ai-review.md", ai_review_report.MARKDOWN_MIME, data)


def _report_response(name: str, mime: str, data: bytes) -> Response:
    return Response(
        data,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="{name}"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("", operation_id="startAiReview", status_code=202)
def start_ai_review(
    workspace_id: uuid.UUID, user: CurrentUser, assistant: AssistantServiceDep
) -> AiReviewJob:
    """Start an AI review of the whole Data Warehouse as a background job (owners and
    editors). 409 `workspace_archived`, `ai_review_running` (one is queued or running) or
    `no_agent_model`; 404 before the Data Warehouse is set up."""
    job = assistant.ai_review().start(user, workspace_id)
    return AiReviewJob(
        job_id=job.id,
        title=job.title,
        status=job.status,  # type: ignore[arg-type]  # the jobs table's CHECK values
    )


@router.post(
    "/{review_id}/findings/{finding_id}/dismiss",
    operation_id="dismissAiReviewFinding",
    response_model=AiReview,
)
def dismiss_finding(
    workspace_id: uuid.UUID,
    review_id: uuid.UUID,
    finding_id: uuid.UUID,
    body: DismissFinding,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> AiReview:
    """Dismiss a finding of the latest review, with an optional reason (owners and editors):
    it leaves the score, which is recalculated, and stays dismissed in later reviews. 409
    `not_latest_review` or `workspace_archived`; 404 for an unknown review or finding."""
    jobs = assistant.ai_review()
    review = jobs.dismiss(user, workspace_id, review_id, finding_id, body.reason)
    return _out(review, jobs.names(_people([review])))


@router.post(
    "/{review_id}/findings/{finding_id}/restore",
    operation_id="restoreAiReviewFinding",
    response_model=AiReview,
)
def restore_finding(
    workspace_id: uuid.UUID,
    review_id: uuid.UUID,
    finding_id: uuid.UUID,
    user: CurrentUser,
    assistant: AssistantServiceDep,
) -> AiReview:
    """Count a dismissed finding of the latest review again (owners and editors); the score
    is recalculated. 409 `not_latest_review` or `workspace_archived`; 404 for an unknown
    review or finding."""
    jobs = assistant.ai_review()
    review = jobs.restore(user, workspace_id, review_id, finding_id)
    return _out(review, jobs.names(_people([review])))
