"""Auto-link: the AI suggests what each KPI links to, as a background job (spec §6.13).

An owner or editor clicks **Auto-link KPIs** (every live or accepted KPI with no links and no
mark, or whose links or mark were saved against an older DW Schema) or **Auto-link** on one
KPI (``start``); the
Assistant's ``start_kpi_auto_link`` starts the same job. A ``kpi_auto_link`` job (``run`` is its
handler) runs as that member: for a few KPIs at a time the model gets each one's name,
definition, formula text, unit and aggregation, the DW Schema's Core and Mart columns and the
Staging tables' column names, and answers in JSON (``AUTO_LINK_SCHEMA``) with the columns to
link or what the model lacks to compute the KPI. ``KpiLinkSuggestionService.store`` validates
each answer like a save would and keeps it as a waiting suggestion (Link suggestions tab).
Nothing changes until a user accepts. One job per Workspace runs at a time (409
``kpi_auto_link_running``); it starts only once Core or Mart has tables.

An answer that can't be kept is skipped with the reason, and a KPI with one bad column is
skipped whole (#702): a malformed id, a KPI not in the KPIs tab, a missing column, one that
isn't in Core or Mart or that ``check_links`` refuses, no columns and no note, a KPI the
reply left out, or a reply that isn't readable. The skipped KPIs go back to the model, with
their reasons, for at most ``MAX_FIX_ROUNDS`` rounds per batch; it stops early when nothing is
skipped or a round skips the same again. A KPI left out of a fix round is withdrawn. What is
still skipped becomes the Link suggestions tab's Skipped list (``SkippedActionService``): a
run for all KPIs replaces the list, a run for one KPI only that KPI's rows (by its id).
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.auth import User
from dawam.modules.jobs import PRIORITY_NORMAL, Job, JobCancelledError, JobContext, JobService
from dawam.modules.kpis import AutoLinkAnswer, Kpi, KpiLinkSuggestionService
from dawam.modules.llm import (
    Done,
    Gateway,
    LlmError,
    Message,
    RoleService,
    TextDelta,
    WorkspaceAiService,
)
from dawam.modules.warehouse import (
    DwSchema,
    SchemaColumn,
    SkippedAction,
    SkippedActionService,
)
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.errors import ApiError
from dawam.platform.pii_validators import redact_text

from .internal.prompt import SYSTEM_PROMPT, quote_data, today_line
from .internal.structured import AUTO_LINK_SCHEMA, parse_auto_link

KPI_AUTO_LINK_JOB = "kpi_auto_link"
BATCH = 20
"""KPIs per model call."""
ACTIVE = ("queued", "running", "paused")
MAX_FIX_ROUNDS = 2
"""Rounds per batch that send the skipped KPIs back to the model."""
SKIP_ACTION = "link_kpi"
UNREADABLE = "The AI's reply was not readable."
NOT_ANSWERED = "The AI didn't answer this KPI."

AUTO_LINK_PROMPT = """\


Background job, Auto-link:
- For each KPI in the task, decide which Core or Mart columns it uses, from its words (name, \
definition, formula text, unit, aggregation) and the DW Schema's columns.
- Answer with one entry per KPI: `columns`, the ids of the columns to link (a measure and, \
when the KPI needs them, the columns it is filtered or grouped by). Use only ids from the DW \
Schema. Any Core column is a valid link, so never answer `cannot_compute` just because Mart \
lacks a breakdown.
- The linked columns must join: take them from one fact table and the dimensions its keys \
reach (a key column shows `joins` and the table it points to; a dimension's keys reach \
further), or from facts that share such a key, like the date. A Mart table holds totals: \
link it only when it has every column the KPI needs, its filters and breakdowns included; \
otherwise link the Core fact that has them. For example, a share by channel needs the \
channel and the count from the same table, and a share by customer segment needs a fact \
with the customer key.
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
    """One line per table; a key column names the table it joins (``joins core.dim_x``)."""
    names = {t.id: f"{schema.layer_schemas.get(t.layer, t.layer)}.{t.name}" for t in schema.tables}

    def column(c: SchemaColumn) -> str:
        joins = names.get(c.references_table_id) if c.references_table_id else None
        return (
            f"{c.name} [id {c.id}, {c.role}"
            + (f", {c.additivity}" if c.additivity else "")
            + (f", joins {joins}" if joins else "")
            + "]"
        )

    return "\n".join(
        f"{names[t.id]} ({t.layer} {t.kind}): "
        + ", ".join(column(c) for c in t.columns if not c.is_system)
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


def _fix_task(
    kpis: Sequence[Kpi],
    skips: Sequence[_Skip],
    schema: DwSchema,
    staging: Mapping[str, Sequence[str]],
    fix: int,
) -> str:
    why = "\n".join(f"- id {s.kpi_id}: {s.target}: {s.reason}" for s in skips)
    return (
        _task(kpis, schema, staging)
        + f"\n\nFix round {fix} of {MAX_FIX_ROUNDS}: your answers for these KPIs were skipped:\n"
        + quote_data("skipped", why)
        + "\n\nAnswer again for these KPIs only. Leave out a KPI you can't fix; an empty list "
        "withdraws them all."
    )


@dataclass(frozen=True)
class _Skip:
    kpi_id: uuid.UUID | None
    """``None``: an answer with an id that names no KPI of the batch."""
    target: str
    reason: str


def _uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _read(
    answers: Sequence[dict[str, Any]], names: Mapping[uuid.UUID, str], asked: set[uuid.UUID]
) -> tuple[list[AutoLinkAnswer], list[_Skip]]:
    """The answers for ``asked`` KPIs that are well formed, and the skips: a malformed or
    unknown KPI id, a malformed column id (the KPI whole), a KPI answered twice. An answer for
    a KPI of the batch that was not asked (a fix round) is ignored."""
    kept: dict[uuid.UUID, AutoLinkAnswer] = {}
    skips: list[_Skip] = []
    twice: set[uuid.UUID] = set()
    for raw in answers:
        kpi_id = _uuid(raw.get("kpi_id"))
        if kpi_id is None or kpi_id not in names:
            shown = str(raw.get("kpi_id"))[:100]
            why = "Not a valid KPI id." if kpi_id is None else "No KPI of this run has this id."
            skips.append(_Skip(None, shown, why))
            continue
        if kpi_id not in asked or kpi_id in twice:
            continue
        if kpi_id in kept:
            del kept[kpi_id]
            twice.add(kpi_id)
            skips.append(_Skip(kpi_id, names[kpi_id], "The AI answered this KPI twice."))
            continue
        columns = [_uuid(c) for c in raw.get("columns", [])]
        bad = next(
            (c for c, i in zip(raw.get("columns", []), columns, strict=True) if i is None), None
        )
        if bad is not None:
            twice.add(kpi_id)  # skipped whole: a second answer can't revive it
            skips.append(_Skip(kpi_id, names[kpi_id], f"Not a valid column id: {str(bad)[:100]}."))
            continue
        kept[kpi_id] = AutoLinkAnswer(
            kpi_id,
            tuple(c for c in columns if c is not None),
            raw.get("cannot_compute"),
            raw.get("reason"),
            tuple(raw.get("staging_tables", [])),
        )
    return list(kept.values()), skips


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
        skips: SkippedActionService,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._roles = roles
        self._ai = ai
        self._jobs = jobs
        self._suggestions = suggestions
        self._users = users
        self._skips = skips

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
        the suggestions made (``linked``, ``cannot_compute``), the KPIs skipped (``skipped``)
        and the answers that match the current links (``unchanged``)."""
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
        schema = found.schema
        ctx.log(f"Started: {len(found.kpis)} KPIs, {len(schema.tables)} DW tables.")
        linked = cannot = unchanged = 0
        skipped: list[_Skip] = []
        for start in range(0, len(found.kpis), BATCH):
            if ctx.cancelled:
                raise JobCancelledError
            batch = found.kpis[start : start + BATCH]
            ctx.progress(start * 100 // len(found.kpis))
            names = {k.id: k.name for k in batch}
            asked = list(batch)
            task = _task(asked, schema, found.staging)
            skips: list[_Skip] = []
            for fix in range(MAX_FIX_ROUNDS + 1):
                if fix > 0 and ctx.cancelled:
                    raise JobCancelledError
                try:
                    reply = _ask(gateway, task)
                except (LlmError, ApiError) as exc:
                    if fix == 0:
                        raise RuntimeError(redact_text(exc.message)) from exc
                    ctx.log(f"Fix round {fix}: the model failed; the skipped KPIs stay skipped.")
                    break
                answers = parse_auto_link(reply)
                ids = {k.id for k in asked}
                if answers is None:
                    found_skips = [_Skip(k.id, k.name, UNREADABLE) for k in asked]
                else:
                    valid, found_skips = _read(answers, names, ids)
                    stored = self._suggestions.store(user, workspace_id, ctx.job_id, valid)
                    linked += stored.linked
                    cannot += stored.cannot_compute
                    unchanged += stored.unchanged
                    found_skips += [_Skip(i, names[i], why) for i, why in stored.skipped]
                    if fix == 0:  # a KPI left out of a fix round is withdrawn
                        answered = {_uuid(a.get("kpi_id")) for a in answers}
                        found_skips += [
                            _Skip(k.id, k.name, NOT_ANSWERED) for k in asked if k.id not in answered
                        ]
                # Unknown ids can't be sent back: they stay skipped as they are.
                skipped += [s for s in found_skips if s.kpi_id is None]
                kpi_skips = [s for s in found_skips if s.kpi_id is not None]
                same = {(s.kpi_id, s.reason) for s in kpi_skips} == {
                    (s.kpi_id, s.reason) for s in skips
                }
                skips = kpi_skips
                ctx.log(f"Batch of {len(batch)}, round {fix + 1}: {len(found_skips)} skipped.")
                if not skips or (fix > 0 and same) or fix >= MAX_FIX_ROUNDS:
                    break
                again = {s.kpi_id for s in skips}
                asked = [k for k in batch if k.id in again]
                task = _fix_task(asked, skips, schema, found.staging, fix + 1)
            skipped += skips
        skipped = list(dict.fromkeys(skipped))  # an unknown id sent again in a fix round
        rows = [SkippedAction(SKIP_ACTION, s.target, s.reason, object_id=s.kpi_id) for s in skipped]
        if kpi_id is None:
            self._skips.replace(workspace_id, "auto_link", "kpi", rows)
        else:
            self._skips.replace_objects(
                workspace_id, "auto_link", "kpi", [k.id for k in found.kpis], rows
            )
        ctx.log(f"Done: {linked} linked, {cannot} can't be computed, {len(skipped)} skipped.")
        ctx.set_result(
            {
                "linked": linked,
                "cannot_compute": cannot,
                "skipped": len(skipped),
                "unchanged": unchanged,
            }
        )


def _ask(gateway: Gateway, task: str) -> str:
    messages = [
        Message("system", SYSTEM_PROMPT + AUTO_LINK_PROMPT + today_line()),
        Message("user", task),
    ]
    reply: list[str] = []
    events = gateway.chat(messages, (), False, json_schema=AUTO_LINK_SCHEMA)
    with closing(events):
        for event in events:
            if isinstance(event, TextDelta):
                reply.append(event.text)
            elif isinstance(event, Done):
                break
    return "".join(reply)
