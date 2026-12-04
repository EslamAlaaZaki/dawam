"""Auto-link: the AI suggests what each KPI links to, as a background job (spec §6.13).

An owner or editor clicks **Auto-link KPIs** (every live or accepted KPI with no links and no
mark, or whose links or mark were saved against an older DW Schema) or **Auto-link** on one
KPI (``start``); the
Assistant's ``start_kpi_auto_link`` starts the same job. A ``kpi_auto_link`` job (``run`` is its
handler) runs as that member: for a few KPIs at a time the model gets each one's name,
definition, formula text, unit and aggregation, the DW Schema's Core and Mart columns and the
Staging tables' column names, and answers in JSON (``AUTO_LINK_SCHEMA``) with the columns to
link or what the model lacks to compute the KPI. ``KpiLinkSuggestionService.store`` validates
each answer like a save would and keeps it as a waiting suggestion (Link suggestions tab); an
invalid one is dropped and counted. Nothing changes until a user accepts. One job per Workspace
runs at a time (409 ``kpi_auto_link_running``); it starts only once Core or Mart has tables.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import PRIORITY_NORMAL, Job, JobCancelledError, JobContext, JobService
from dawam.modules.kpis import AutoLinkAnswer, Kpi, KpiLinkSuggestionService
from dawam.modules.llm import Done, LlmError, Message, RoleService, TextDelta, WorkspaceAiService
from dawam.modules.warehouse import DwSchema
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.prompt import SYSTEM_PROMPT, quote_data, today_line
from .internal.structured import AUTO_LINK_SCHEMA, parse_auto_link

KPI_AUTO_LINK_JOB = "kpi_auto_link"
BATCH = 20
"""KPIs per model call."""
ACTIVE = ("queued", "running", "paused")

AUTO_LINK_PROMPT = """\


Background job, Auto-link:
- For each KPI in the task, decide which Core or Mart columns it uses, from its words (name, \
definition, formula text, unit, aggregation) and the DW Schema's columns.
- Answer with one entry per KPI: `columns`, the ids of the columns to link (a measure and, \
when the KPI needs them, the columns it is filtered or grouped by), at the highest Layer that \
holds the measure (Mart if present, otherwise Core). Use only ids from the DW Schema. \
A Core column that no Mart column summarises is a valid link (only a Core column a Mart \
column reads is dropped), so never answer `cannot_compute` just because Mart lacks a \
breakdown.
- If the model cannot compute the KPI, answer `cannot_compute` instead, with a short note of \
what is missing, such as "Needs the loan write-off amount". Never both. Always add the \
`reason`: `needs_redesign` when the data exists in a Staging table but Core or Mart does not \
model it (then also name those tables in `staging_tables`, exactly as listed), or \
`not_in_sources` when no Staging table holds it.
- Nothing is applied: the member reviews each suggestion. Reply with the JSON only.\
"""


def _unavailable(reason: str) -> ApiError:
    messages = {
        "no_model": "This Workspace has no agent model. An owner chooses it in the "
        "Workspace's AI settings.",
        "no_tables": "Generate Core first. There are no Core or Mart columns to link yet.",
    }
    return ApiError(409, "kpi_auto_link_unavailable", messages[reason], {"reason": reason})


def _schema_text(schema: DwSchema) -> str:
    return "\n".join(
        f"{schema.layer_schemas.get(t.layer, t.layer)}.{t.name} ({t.layer} {t.kind}): "
        + ", ".join(
            f"{c.name} [id {c.id}, {c.role}" + (f", {c.additivity}" if c.additivity else "") + "]"
            for c in t.columns
            if not c.is_system
        )
        for t in schema.tables
    )


def _staging_text(staging: Mapping[str, Sequence[str]]) -> str:
    return "\n".join(f"{name}: {', '.join(columns)}" for name, columns in staging.items())


def _kpi_text(kpis: Sequence[Kpi]) -> str:
    return "\n".join(
        f"- id {k.id}: {k.name}"
        + "".join(
            f"; {label}: {value}"
            for label, value in (
                ("definition", k.definition),
                ("formula", k.formula_text),
                ("unit", k.unit),
                ("aggregation", k.aggregation),
            )
            if value
        )
        for k in kpis
    )


def _task(kpis: Sequence[Kpi], schema: DwSchema, staging: Mapping[str, Sequence[str]]) -> str:
    return (
        "Suggest what each KPI below links to.\n\nThe KPIs:\n"
        + quote_data("kpis", _kpi_text(kpis))
        + "\n\nThe DW Schema (Core and Mart tables with their columns):\n"
        + quote_data("dw schema", _schema_text(schema))
        + "\n\nThe Staging tables (raw copies of the sources) with their columns:\n"
        + quote_data("staging", _staging_text(staging) or "(none)")
    )


class KpiAutoLinkJobs:
    """Starts, reads and runs ``kpi_auto_link`` jobs. Every method that acts for a user
    authorizes through the workspaces module's policy."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        roles: RoleService,
        ai: WorkspaceAiService,
        jobs: JobService,
        suggestions: KpiLinkSuggestionService,
        users: Callable[[uuid.UUID], User | None],
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._jobs = jobs
        self._suggestions = suggestions
        self._users = users

    def start(self, user: User, workspace_id: uuid.UUID, kpi_id: uuid.UUID | None = None) -> Job:
        """Queue a job for every KPI without links (``kpi_id`` ``None``) or for one KPI of the
        KPIs tab (owners and editors who may ask the assistant). 404 for another KPI; 409
        ``kpi_auto_link_unavailable`` without an agent model or before Core or Mart has
        tables; 409 ``kpi_auto_link_running`` while a job runs for the Workspace."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)
        found = self._suggestions.targets(user, workspace_id, kpi_id)
        if found.schema is None or not found.schema.tables:
            raise _unavailable("no_tables")
        try:
            self._roles.gateway_for_role("agent", workspace_id=workspace_id)
        except ApiError:
            raise _unavailable("no_model") from None
        params: dict[str, Any] = (
            {"scope": "all"} if kpi_id is None else {"scope": "kpi", "kpi_id": str(kpi_id)}
        )
        title = "Auto-link KPIs" if kpi_id is None else f"Auto-link: {found.kpis[0].name}"
        with Session(self._engine) as db, db.begin():
            # One job per Workspace: two clicks at once queue one job.
            key = f"kpi_auto_link:{workspace_id}"
            db.execute(sa.select(sa.func.pg_advisory_xact_lock(sa.func.hashtextextended(key, 0))))
            current = self._jobs.latest(workspace_id, KPI_AUTO_LINK_JOB, {}, db=db)
            if current is not None and current.status in ACTIVE:
                raise ApiError(
                    409,
                    "kpi_auto_link_running",
                    "An Auto-link job is already running. One runs at a time.",
                    {"job_id": str(current.id)},
                )
            return self._jobs.submit(
                workspace_id,
                KPI_AUTO_LINK_JOB,
                {**params, "workspace_id": str(workspace_id), "user_id": str(user.id)},
                title=title,
                created_by=user.id,
                priority=PRIORITY_NORMAL,
                db=db,
            )

    def latest(self, user: User, workspace_id: uuid.UUID) -> Job | None:
        """The Workspace's newest Auto-link job (owners and editors), or ``None``."""
        self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
        job = self._jobs.latest(workspace_id, KPI_AUTO_LINK_JOB, {})
        return self._jobs.by_ids([job.id])[job.id] if job is not None else None  # with params

    # -- the job ------------------------------------------------------------------------

    def run(self, params: Mapping[str, Any], ctx: JobContext) -> None:
        """The ``kpi_auto_link`` job handler, as the member who started it. Its result counts
        the suggestions made (``linked``, ``cannot_compute``) and the ones dropped."""
        workspace_id = uuid.UUID(str(params["workspace_id"]))
        kpi_id = uuid.UUID(str(params["kpi_id"])) if params.get("kpi_id") else None
        user = self._users(uuid.UUID(str(params["user_id"])))
        if user is None or not user.is_active:
            raise RuntimeError("The member who started this job can no longer sign in.")
        try:
            self._workspaces.authorize(user, Action.EDIT_KPI, workspace_id)
            self._workspaces.authorize(user, Action.ASK_ASSISTANT, workspace_id)
            found = self._suggestions.targets(user, workspace_id, kpi_id)
            gateway = self._roles.gateway_for_role(
                "agent", workspace_id=workspace_id, user_id=user.id
            )
        except ApiError as exc:
            raise RuntimeError(exc.message) from exc
        if found.schema is None or not found.schema.tables:
            raise RuntimeError(_unavailable("no_tables").message)
        ctx.log(f"Started: {len(found.kpis)} KPIs, {len(found.schema.tables)} DW tables.")
        linked = cannot = dropped = unchanged = 0
        for start in range(0, len(found.kpis), BATCH):
            if ctx.cancelled:
                raise JobCancelledError
            batch = found.kpis[start : start + BATCH]
            ctx.progress(start * 100 // len(found.kpis))
            messages = [
                Message("system", SYSTEM_PROMPT + AUTO_LINK_PROMPT + today_line()),
                Message("user", _task(batch, found.schema, found.staging)),
            ]
            reply: list[str] = []
            try:
                events = gateway.chat(messages, (), False, json_schema=AUTO_LINK_SCHEMA)
                with closing(events):
                    for event in events:
                        if isinstance(event, TextDelta):
                            reply.append(event.text)
                        elif isinstance(event, Done):
                            break
            except (LlmError, ApiError) as exc:
                raise RuntimeError(redact_text(exc.message)) from exc
            answers = parse_auto_link("".join(reply))
            if answers is None:
                dropped += len(batch)
                ctx.log(f"Batch of {len(batch)}: the answer was not valid and was dropped.")
                continue
            ids = {k.id for k in batch}
            valid = [a for a in answers if uuid.UUID(a["kpi_id"]) in ids]
            dropped += len(answers) - len(valid)
            stored = self._suggestions.store(
                user,
                workspace_id,
                ctx.job_id,
                [
                    AutoLinkAnswer(
                        uuid.UUID(a["kpi_id"]),
                        tuple(uuid.UUID(c) for c in a.get("columns", [])),
                        a.get("cannot_compute"),
                        a.get("reason"),
                        tuple(a.get("staging_tables", [])),
                    )
                    for a in valid
                ],
            )
            linked += stored.linked
            cannot += stored.cannot_compute
            dropped += stored.dropped
            unchanged += stored.unchanged
        ctx.log(f"Done: {linked} linked, {cannot} can't be computed, {dropped} dropped.")
        ctx.set_result(
            {"linked": linked, "cannot_compute": cannot, "dropped": dropped, "unchanged": unchanged}
        )
