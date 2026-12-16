"""A Workspace's AI settings: its Workspace Models, the internal-only restriction and the
data-sharing level (spec §6.18, stories 160, 161).

Only owners change them (``Action.CHANGE_AI_SETTINGS``); every change is audited. The
Workspace Models are one embedding model, any number of agent and light models with a
default when chosen, and optional vision and rerank models, chosen from the models an admin enabled
for each Model Role; the gateway resolves every call's model from them
(``RoleService.gateway_for_role``). The restriction
applies to every model role and is enforced in the gateway (``RoleService.metered_gateway``);
the level is exposed as one ``DataSharingPolicy`` that other modules ask before they put data
in a prompt.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from dawam.modules.audit import record_audit
from dawam.modules.auth import User
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError

from .tables import ModelRecord, ProviderRecord, WorkspaceAiSettingsRecord, WorkspaceModelRecord

AUDIT_ENTITY = "workspace_ai_settings"
ROLES = ("agent", "light", "embedding", "vision", "rerank")
ROLES_NEEDING_AGENT = ("light", "vision", "rerank")
AiTurnedOffHook = Callable[[Session, uuid.UUID, datetime, uuid.UUID], None]
ActiveAiJobCount = Callable[[Session, uuid.UUID], int]


class DataSharingLevel(StrEnum):
    """What data the AI may see. Metadata is always shared; the other three are independent
    opt-ins an owner turns on one by one (all off for a new Workspace)."""

    METADATA = "metadata"
    """Always shared."""
    PROFILES = "profiles"
    """Profile statistics."""
    DOCUMENTS = "documents"
    """Document text."""
    SAMPLES = "samples"
    """Sample rows (enables ``run_source_query``); top-N values and min/max need it too."""


@dataclass(frozen=True)
class DataSharingPolicy:
    """The one question other modules ask before sending data to a model:
    ``policy.allows(DataSharingLevel.SAMPLES)``."""

    profiles: bool = False
    documents: bool = False
    samples: bool = False

    def allows(self, needed: DataSharingLevel) -> bool:
        """True for metadata, and for the other kinds only when the owner turned them on."""
        match needed:
            case DataSharingLevel.METADATA:
                return True
            case DataSharingLevel.PROFILES:
                return self.profiles
            case DataSharingLevel.DOCUMENTS:
                return self.documents
            case DataSharingLevel.SAMPLES:
                return self.samples


@dataclass(frozen=True)
class WorkspaceModels:
    """A Workspace's Workspace Models: the models chosen for each Model Role. Every
    non-empty agent or light list has its default; embedding is one model or none."""

    agent: tuple[uuid.UUID, ...] = ()
    default_agent: uuid.UUID | None = None
    light: tuple[uuid.UUID, ...] = ()
    default_light: uuid.UUID | None = None
    """``None``: light tasks use the default agent model."""
    embedding: uuid.UUID | None = None
    """``None``: document search has no embedding model, so it matches text only."""
    vision: uuid.UUID | None = None
    """``None``: scanned pages are read by the self-hosted OCR engine."""
    rerank: uuid.UUID | None = None
    """``None``: search results keep their fused order."""


@dataclass(frozen=True)
class WorkspaceAiSettings:
    workspace_id: uuid.UUID
    internal_only: bool
    policy: DataSharingPolicy
    models: WorkspaceModels
    updated_at: datetime | None
    auto_retrieve: bool = False
    """The first message of a conversation carries the top document passages."""

    @property
    def embedding_model_id(self) -> uuid.UUID | None:
        return self.models.embedding


@dataclass(frozen=True)
class ApprovedModel:
    """A model an owner may choose for a role: tested and enabled for it by an admin."""

    id: uuid.UUID
    name: str
    provider_name: str
    internal: bool


@dataclass(frozen=True)
class ChosenModel:
    """One of the Workspace's models, for display."""

    id: uuid.UUID
    name: str
    provider_name: str
    internal: bool
    is_default: bool
    limited: bool = False
    """Tested and without native tool calling."""
    reasoning: bool = False
    """A reasoning model: members may pick the effort it thinks with."""


@dataclass(frozen=True)
class WorkspaceAiView:
    settings: WorkspaceAiSettings
    chosen: dict[str, list[ChosenModel]]
    """The Workspace Models per role, with names."""
    choices: dict[str, list[ApprovedModel]]
    """Per role, every model an owner may choose (an internal-only Workspace takes only
    the internal ones)."""
    embedding_rebuilding: bool
    """The Workspace's documents are being embedded again with its new embedding model;
    search matches text only until they all are (ADR 0006)."""
    internal_agent_available: bool
    """The installation has a tested agent model on an internal provider."""
    banner: bool
    """Show the "not internal-only" banner: the Workspace is not restricted and the
    installation has no internal agent model to restrict it to."""
    active_ai_jobs: int
    """Queued or running jobs that would be cancelled by turning AI off."""


@dataclass(frozen=True)
class NewWorkspaceChoices:
    internal_only: bool
    """A new Workspace starts internal-only: only internal models are offered."""
    choices: dict[str, list[ApprovedModel]]


def _model_rows(
    db: Session, workspace_id: uuid.UUID
) -> list[tuple[WorkspaceModelRecord, ModelRecord, ProviderRecord]]:
    rows = db.execute(
        sa.select(WorkspaceModelRecord, ModelRecord, ProviderRecord)
        .join(ModelRecord, ModelRecord.id == WorkspaceModelRecord.model_id)
        .join(ProviderRecord, ProviderRecord.id == ModelRecord.provider_id)
        .where(WorkspaceModelRecord.workspace_id == workspace_id)
        .order_by(sa.func.lower(ProviderRecord.name), sa.func.lower(ModelRecord.name))
    )
    return [(w, m, p) for w, m, p in rows]


def _models(
    rows: list[tuple[WorkspaceModelRecord, ModelRecord, ProviderRecord]],
) -> WorkspaceModels:
    def ids(role: str) -> tuple[uuid.UUID, ...]:
        return tuple(w.model_id for w, _, _ in rows if w.role == role)

    def default(role: str) -> uuid.UUID | None:
        return next((w.model_id for w, _, _ in rows if w.role == role and w.is_default), None)

    agents = ids("agent")
    return WorkspaceModels(
        agent=agents,
        default_agent=default("agent"),
        light=ids("light") if agents else (),
        default_light=default("light") if agents else None,
        embedding=default("embedding"),
        vision=default("vision") if agents else None,
        rerank=default("rerank") if agents else None,
    )


def load_settings(db: Session, workspace_id: uuid.UUID) -> WorkspaceAiSettings:
    """The Workspace's settings. A Workspace without a row (created before the hook was
    wired, e.g. in a bare test setup) is unrestricted at the lowest level."""
    record = db.get(WorkspaceAiSettingsRecord, workspace_id)
    models = _models(_model_rows(db, workspace_id))
    if record is None:
        return WorkspaceAiSettings(workspace_id, False, DataSharingPolicy(), models, None)
    return WorkspaceAiSettings(
        workspace_id=record.workspace_id,
        internal_only=record.internal_only,
        policy=DataSharingPolicy(
            profiles=record.share_profiles,
            documents=record.share_documents,
            samples=record.share_samples,
        ),
        models=models,
        updated_at=record.updated_at,
        auto_retrieve=record.auto_retrieve,
    )


def default_model_id(db: Session, workspace_id: uuid.UUID, role: str) -> uuid.UUID | None:
    """The Workspace's default for the role, when the role can run."""
    query = sa.select(WorkspaceModelRecord.model_id).where(
        WorkspaceModelRecord.workspace_id == workspace_id,
        WorkspaceModelRecord.role == role,
        WorkspaceModelRecord.is_default.is_(True),
    )
    if role in ROLES_NEEDING_AGENT:
        # Workspaces created before AI could be turned off may still have these models.
        agent = WorkspaceModelRecord.__table__.alias()
        query = query.where(
            sa.exists().where(
                agent.c.workspace_id == workspace_id,
                agent.c.role == "agent",
                agent.c.is_default.is_(True),
            )
        )
    return db.scalar(query)


def lock_model_assignments(db: Session, *, exclusive: bool = False) -> None:
    """Order model retirement before Workspace settings and Assistant writes that reference
    models. Take this lock before any settings, model, conversation or run row locks."""
    lock = sa.func.pg_advisory_xact_lock if exclusive else sa.func.pg_advisory_xact_lock_shared
    db.execute(sa.select(lock(sa.func.hashtextextended("llm:model_assignments", 0))))


def workspace_has_agent(db: Session, workspace_id: uuid.UUID, *, lock: bool = False) -> bool:
    """For a job or run being queued, keep the answer stable until its transaction commits."""
    if lock:
        db.execute(
            sa.select(WorkspaceAiSettingsRecord.workspace_id)
            .where(WorkspaceAiSettingsRecord.workspace_id == workspace_id)
            .with_for_update(read=True)
        )
    return default_model_id(db, workspace_id, "agent") is not None


def require_workspace_agent(db: Session, workspace_id: uuid.UUID, *, lock: bool = True) -> None:
    """Refuse work without an agent model. Keep a queue transaction and AI settings serialized."""
    if not workspace_has_agent(db, workspace_id, lock=lock):
        raise ApiError(
            409,
            "model_role_unassigned",
            "This Workspace has no agent model. An owner chooses it in the "
            "Workspace's AI settings.",
            {"role": "agent"},
        )


def workspace_model_ids(db: Session, workspace_id: uuid.UUID, role: str) -> set[uuid.UUID]:
    """Every model the Workspace uses for ``role``, its default among them."""
    return set(
        db.scalars(
            sa.select(WorkspaceModelRecord.model_id).where(
                WorkspaceModelRecord.workspace_id == workspace_id,
                WorkspaceModelRecord.role == role,
            )
        )
    )


def workspace_embedding_model_id(engine: sa.Engine, workspace_id: uuid.UUID) -> uuid.UUID | None:
    """The Workspace's embedding model; ``None``: it has none."""
    return workspace_model_id(engine, workspace_id, "embedding")


def workspace_model_id(engine: sa.Engine, workspace_id: uuid.UUID, role: str) -> uuid.UUID | None:
    """The Workspace's default model for ``role``; ``None``: it has none."""
    with Session(engine) as db:
        return default_model_id(db, workspace_id, role)


def workspace_document_sharing(engine: sa.Engine, workspace_id: uuid.UUID) -> tuple[bool, bool]:
    """``(share_documents, internal_only)``: whether the Workspace lets document text and
    page images reach a model, and whether it may use internal providers only."""
    with Session(engine) as db:
        settings = load_settings(db, workspace_id)
    return settings.policy.documents, settings.internal_only


def has_uploaded_documents(db: Session, workspace_id: uuid.UUID) -> bool:
    """Whether the Workspace has any uploaded file (the files module owns them; this only
    reads them, by SQL)."""
    return bool(
        db.scalar(
            sa.text("SELECT EXISTS (SELECT 1 FROM workspace_files WHERE workspace_id = :w)"),
            {"w": workspace_id},
        )
    )


def model_is_internal(db: Session, model_id: uuid.UUID) -> bool:
    internal = db.scalar(
        sa.select(ProviderRecord.is_internal)
        .join(ModelRecord, ModelRecord.provider_id == ProviderRecord.id)
        .where(ModelRecord.id == model_id)
    )
    return bool(internal)


def has_indexed_documents(db: Session, workspace_id: uuid.UUID) -> bool:
    """Whether any of the Workspace's documents carry vectors, which pin its embedding
    model to them until they are embedded again (ADR 0006). The files module owns the
    chunks; this only reads them, by SQL."""
    return bool(
        db.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM document_chunks "
                "WHERE workspace_id = :w AND embedding_model_id IS NOT NULL)"
            ),
            {"w": workspace_id},
        )
    )


def embedding_rebuilding(db: Session, workspace_id: uuid.UUID) -> bool:
    """Whether the Workspace's documents are being embedded again (ADR 0006). The files
    module owns the rebuild; this only reads it, by SQL."""
    return bool(
        db.scalar(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM document_embedding_rebuilds WHERE workspace_id = :w)"
            ),
            {"w": workspace_id},
        )
    )


class EmbeddingModelChangedHook(Protocol):
    def __call__(
        self, db: Session, workspace_id: uuid.UUID, actor_id: uuid.UUID, *, extract: bool = False
    ) -> None:
        """Called inside the transaction that changes the embedding model of a Workspace
        with indexed documents, so its documents are embedded again (ADR 0006), and when
        Documents are newly shared, with ``extract``: every document is then indexed from
        its bytes again, scans and images included. The files module, which imports this
        one, fills it."""
        ...


def enabled_models(db: Session, role: str) -> list[ApprovedModel]:
    """The models an admin enabled for ``role`` that passed "Test connection"."""
    rows = db.execute(
        sa.select(ModelRecord, ProviderRecord)
        .join(ProviderRecord, ProviderRecord.id == ModelRecord.provider_id)
        .where(sa.literal(role) == sa.any_(ModelRecord.roles), ModelRecord.test_ok.is_(True))
        .order_by(sa.func.lower(ProviderRecord.name), sa.func.lower(ModelRecord.name))
    )
    return [ApprovedModel(m.id, m.name, p.name, p.is_internal) for m, p in rows]


def _internal_agent_available(db: Session) -> bool:
    return any(m.internal for m in enabled_models(db, "agent"))


def _invalid(message: str, field: str, code: str) -> ApiError:
    return ApiError(422, code, message, {"field": field})


@dataclass(frozen=True)
class _Fields:
    """The request fields errors name: creation and the settings form differ."""

    agent: str
    default_agent: str
    light: str
    default_light: str
    embedding: str = "embedding_model_id"
    vision: str = "vision_model_id"
    rerank: str = "rerank_model_id"


CREATE_FIELDS = _Fields("agent_model_id", "agent_model_id", "light_model_id", "light_model_id")
UPDATE_FIELDS = _Fields(
    "agent_model_ids", "default_agent_model_id", "light_model_ids", "default_light_model_id"
)


def _check_role(
    db: Session, role: str, ids: tuple[uuid.UUID, ...], field: str, *, internal_only: bool
) -> list[ApprovedModel]:
    """Refuse a model not enabled (and tested) for ``role``, or an external one for an
    internal-only Workspace. Returns what this Workspace may choose for the role."""
    enabled = {m.id: m for m in enabled_models(db, role)}
    for model_id in ids:
        if model_id not in enabled:
            raise _invalid(
                f"That model is not enabled for the {role} role.", field, "invalid_model_role"
            )
        if internal_only and not enabled[model_id].internal:
            raise _invalid(
                "An internal-only Workspace uses only models on internal providers.",
                field,
                "model_not_allowed",
            )
    return [m for m in enabled.values() if m.internal or not internal_only]


def _default(ids: tuple[uuid.UUID, ...], default: uuid.UUID | None, field: str) -> uuid.UUID | None:
    if default is None and len(ids) == 1:
        return ids[0]
    if (ids and default not in ids) or (not ids and default is not None):
        raise _invalid(
            "Mark one of the chosen models as the default.", field, "invalid_default_model"
        )
    return default


def validated_models(
    db: Session,
    *,
    internal_only: bool,
    agent: list[uuid.UUID],
    default_agent: uuid.UUID | None,
    light: list[uuid.UUID],
    default_light: uuid.UUID | None,
    embedding: uuid.UUID | None,
    fields: _Fields,
    embedding_required: bool,
    vision: uuid.UUID | None = None,
    rerank: uuid.UUID | None = None,
) -> WorkspaceModels:
    """Check role eligibility, provider restrictions and one default per non-empty list.
    Only embedding can be assigned in a Workspace without an agent model."""
    agent_ids, light_ids = tuple(dict.fromkeys(agent)), tuple(dict.fromkeys(light))
    if not agent_ids:
        for role, selected, field in (
            ("light", light_ids, fields.light),
            ("vision", vision, fields.vision),
            ("rerank", rerank, fields.rerank),
        ):
            if selected:
                raise ApiError(
                    400,
                    "agent_model_required_for_role",
                    f"Choose an agent model before assigning a {role} model.",
                    {"field": field},
                )
    _check_role(db, "agent", agent_ids, fields.agent, internal_only=internal_only)
    _check_role(db, "light", light_ids, fields.light, internal_only=internal_only)
    offered_embedding = _check_role(
        db,
        "embedding",
        (embedding,) if embedding is not None else (),
        fields.embedding,
        internal_only=internal_only,
    )
    if embedding_required and embedding is None and offered_embedding:
        raise _invalid("Choose the embedding model.", fields.embedding, "embedding_model_required")
    _check_role(
        db,
        "vision",
        (vision,) if vision is not None else (),
        fields.vision,
        internal_only=internal_only,
    )
    _check_role(
        db,
        "rerank",
        (rerank,) if rerank is not None else (),
        fields.rerank,
        internal_only=internal_only,
    )
    return WorkspaceModels(
        agent=agent_ids,
        default_agent=_default(agent_ids, default_agent, fields.default_agent),
        light=light_ids,
        default_light=_default(light_ids, default_light, fields.default_light),
        embedding=embedding,
        vision=vision,
        rerank=rerank,
    )


def _store_models(db: Session, workspace_id: uuid.UUID, models: WorkspaceModels) -> None:
    db.execute(
        sa.delete(WorkspaceModelRecord).where(WorkspaceModelRecord.workspace_id == workspace_id)
    )
    rows = [
        *((m, "agent", m == models.default_agent) for m in models.agent),
        *((m, "light", m == models.default_light) for m in models.light),
        *([(models.embedding, "embedding", True)] if models.embedding is not None else []),
        *([(models.vision, "vision", True)] if models.vision is not None else []),
        *([(models.rerank, "rerank", True)] if models.rerank is not None else []),
    ]
    db.add_all(
        WorkspaceModelRecord(workspace_id=workspace_id, model_id=m, role=role, is_default=d)
        for m, role, d in rows
    )
    db.flush()


def new_workspace_settings(
    db: Session, workspace_id: uuid.UUID, at: datetime
) -> WorkspaceAiSettingsRecord:
    """The settings a new Workspace starts with. Decided here, in code, not by a database
    default: internal-only when the installation has a tested internal agent model,
    otherwise not (the Workspace then shows a banner)."""
    return WorkspaceAiSettingsRecord(
        workspace_id=workspace_id,
        internal_only=_internal_agent_available(db),
        share_profiles=False,
        share_documents=False,
        share_samples=False,
        auto_retrieve=False,
        updated_at=at,
    )


def on_workspace_created(
    db: Session,
    workspace_id: uuid.UUID,
    at: datetime,
    *,
    embedding_model_id: uuid.UUID | None = None,
    agent_model_id: uuid.UUID | None = None,
    light_model_id: uuid.UUID | None = None,
) -> None:
    """The ``WorkspaceCreatedHook`` the composition root sets: gives the new Workspace its
    AI settings and Workspace Models in the transaction that creates it. The embedding
    model is required when the Workspace could choose one. Without an agent model, AI
    starts off. A refused model fails the creation."""
    lock_model_assignments(db)
    record = new_workspace_settings(db, workspace_id, at)
    db.add(record)
    db.flush()
    models = validated_models(
        db,
        internal_only=record.internal_only,
        agent=[agent_model_id] if agent_model_id else [],
        default_agent=agent_model_id,
        light=[light_model_id] if light_model_id else [],
        default_light=light_model_id,
        embedding=embedding_model_id,
        fields=CREATE_FIELDS,
        embedding_required=True,
    )
    _store_models(db, workspace_id, models)


def new_workspace_choices(engine: sa.Engine) -> NewWorkspaceChoices:
    """What the "New workspace" form offers for each role. A new Workspace starts
    internal-only when the installation has an internal agent model, so then only
    internal models are offered."""
    with Session(engine) as db:
        internal_only = _internal_agent_available(db)
        return NewWorkspaceChoices(
            internal_only,
            {
                role: [m for m in enabled_models(db, role) if m.internal or not internal_only]
                for role in ROLES
            },
        )


class WorkspaceAiService:
    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        clock: Clock,
        on_embedding_changed: EmbeddingModelChangedHook | None = None,
        on_ai_turned_off: AiTurnedOffHook | None = None,
        active_ai_job_count: ActiveAiJobCount | None = None,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._clock = clock
        self._on_embedding_changed = on_embedding_changed
        self._on_ai_turned_off = on_ai_turned_off
        self._active_ai_job_count = active_ai_job_count

    def settings(self, workspace_id: uuid.UUID) -> WorkspaceAiSettings:
        """The settings, for server-side callers. Authorizes nothing: callers have."""
        with Session(self._engine) as db:
            return load_settings(db, workspace_id)

    def policy(self, workspace_id: uuid.UUID) -> DataSharingPolicy:
        """The Workspace's data-sharing policy, for server-side callers."""
        return self.settings(workspace_id).policy

    def check_chat_model(
        self, workspace_id: uuid.UUID, model_id: uuid.UUID, *, db: Session | None = None
    ) -> None:
        """A model a member may pick for a message: one of the Workspace's agent models.
        422 ``model_not_allowed`` otherwise."""
        settings = (
            load_settings(db, workspace_id) if db is not None else self.settings(workspace_id)
        )
        if model_id not in settings.models.agent:
            raise _invalid(
                "That model is not one of this Workspace's agent models.",
                "model_id",
                "model_not_allowed",
            )

    def usable_model_id(self, workspace_id: uuid.UUID, model_id: uuid.UUID) -> bool:
        """Whether a remembered pick can still be used: a chat model the Workspace may use."""
        try:
            self.check_chat_model(workspace_id, model_id)
        except ApiError:
            return False
        return True

    def model_names(
        self, ids: set[uuid.UUID], *, db: Session | None = None
    ) -> dict[uuid.UUID, str]:
        """Display names of the models that still exist."""
        if db is None:
            with Session(self._engine) as own:
                return self.model_names(ids, db=own)
        return {
            model_id: name
            for model_id, name in db.execute(
                sa.select(ModelRecord.id, ModelRecord.name).where(ModelRecord.id.in_(ids))
            )
        }

    def get(self, user: User, workspace_id: uuid.UUID) -> WorkspaceAiView:
        """The settings and what an owner may choose from, for any member."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            return self._view(db, workspace_id)

    def update(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        internal_only: bool,
        share_profiles: bool | None = None,
        share_documents: bool | None = None,
        share_samples: bool | None = None,
        agent_model_ids: list[uuid.UUID] | None = None,
        default_agent_model_id: uuid.UUID | None = None,
        light_model_ids: list[uuid.UUID] | None = None,
        default_light_model_id: uuid.UUID | None = None,
        embedding_model_id: uuid.UUID | None = None,
        vision_model_id: uuid.UUID | None = None,
        rerank_model_id: uuid.UUID | None = None,
        auto_retrieve: bool | None = None,
        sent_model_fields: set[str] | None = None,
        confirmed_ai_job_count: int | None = None,
    ) -> WorkspaceAiView:
        """Owners only, while the Workspace is active. Replaces the settings and the
        Workspace Models (``validated_models``). Changing the embedding model of a Workspace
        with indexed documents embeds them again in the background (ADR 0006). A save
        with no agent model cancels AI work in the same transaction unless the active job
        count exceeds ``confirmed_ai_job_count``. When ``sent_model_fields`` is provided,
        omitted models keep their saved value."""
        self._workspaces.authorize(user, Action.CHANGE_AI_SETTINGS, workspace_id)
        with Session(self._engine) as db, db.begin():
            lock_model_assignments(db)
            record = db.scalars(
                sa.select(WorkspaceAiSettingsRecord)
                .where(WorkspaceAiSettingsRecord.workspace_id == workspace_id)
                .with_for_update()
            ).first()
            now = self._clock()
            if record is None:
                record = new_workspace_settings(db, workspace_id, now)
                db.add(record)
                db.flush()
            current = load_settings(db, workspace_id).models
            if sent_model_fields is not None:
                if "agent_model_ids" not in sent_model_fields:
                    agent_model_ids = list(current.agent)
                    if "default_agent_model_id" not in sent_model_fields:
                        default_agent_model_id = current.default_agent
                if "light_model_ids" not in sent_model_fields:
                    light_model_ids = list(current.light)
                    if "default_light_model_id" not in sent_model_fields:
                        default_light_model_id = current.default_light
                if "embedding_model_id" not in sent_model_fields:
                    embedding_model_id = current.embedding
                if "vision_model_id" not in sent_model_fields:
                    vision_model_id = current.vision
                if "rerank_model_id" not in sent_model_fields:
                    rerank_model_id = current.rerank
            if (
                internal_only
                and not record.internal_only
                and enabled_models(db, "agent")
                and not _internal_agent_available(db)
            ):
                raise _invalid(
                    "An internal-only Workspace needs an agent model on an internal provider.",
                    "internal_only",
                    "no_internal_model",
                )
            models = validated_models(
                db,
                internal_only=internal_only,
                agent=agent_model_ids or [],
                default_agent=default_agent_model_id,
                light=light_model_ids or [],
                default_light=default_light_model_id,
                embedding=embedding_model_id,
                fields=UPDATE_FIELDS,
                embedding_required=False,
                vision=vision_model_id,
                rerank=rerank_model_id,
            )
            if (
                not models.agent
                and confirmed_ai_job_count is not None
                and self._active_ai_job_count is not None
            ):
                active_jobs = self._active_ai_job_count(db, workspace_id)
                if active_jobs > confirmed_ai_job_count:
                    raise ApiError(
                        409,
                        "ai_jobs_changed",
                        "More AI jobs are queued or running in this Workspace.",
                        {"active_ai_jobs": active_jobs},
                    )
            reembed = models.embedding != current.embedding and has_indexed_documents(
                db, workspace_id
            )
            old = _audited(record, current)
            was_sharing_documents = record.share_documents
            record.internal_only = internal_only
            if share_profiles is not None:
                record.share_profiles = share_profiles
            if share_documents is not None:
                record.share_documents = share_documents
            if share_samples is not None:
                record.share_samples = share_samples
            if auto_retrieve is not None:
                record.auto_retrieve = auto_retrieve
            record.updated_at = now
            _store_models(db, workspace_id, models)
            if not models.agent and self._on_ai_turned_off is not None:
                self._on_ai_turned_off(db, workspace_id, now, user.id)
            # Documents uploaded while they were not shared are indexed from their bytes
            # again now (embedded, scans read, images described), by the reindex job.
            newly_shared = (
                share_documents is True
                and not was_sharing_documents
                and has_uploaded_documents(db, workspace_id)
            )
            if (reembed or newly_shared) and self._on_embedding_changed is not None:
                if newly_shared:
                    self._on_embedding_changed(db, workspace_id, user.id, extract=True)
                else:
                    self._on_embedding_changed(db, workspace_id, user.id)
            new = _audited(record, models)
            changed = sorted(k for k in new if new[k] != old[k])
            if changed:
                record_audit(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    entity_type=AUDIT_ENTITY,
                    entity_id=workspace_id,
                    action=None,
                    object_name=None,
                    old={k: old[k] for k in changed},
                    new={k: new[k] for k in changed},
                    at=now,
                )
                record_activity(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    verb="workspace.ai_settings_changed",
                    object_type="workspace",
                    object_id=workspace_id,
                    details={"changed": changed},
                    at=now,
                )
            return self._view(db, workspace_id)

    def _view(self, db: Session, workspace_id: uuid.UUID) -> WorkspaceAiView:
        settings = load_settings(db, workspace_id)
        internal_available = _internal_agent_available(db)
        chosen: dict[str, list[ChosenModel]] = {role: [] for role in ROLES}
        for w, m, p in _model_rows(db, workspace_id):
            if not settings.models.agent and w.role in ROLES_NEEDING_AGENT:
                continue
            chosen[w.role].append(
                ChosenModel(
                    m.id,
                    m.name,
                    p.name,
                    p.is_internal,
                    w.is_default,
                    m.test_ok is True and m.supports_tools is False,
                    m.reasoning_enabled,
                )
            )
        return WorkspaceAiView(
            settings=settings,
            chosen=chosen,
            choices={role: enabled_models(db, role) for role in ROLES},
            embedding_rebuilding=embedding_rebuilding(db, workspace_id),
            internal_agent_available=internal_available,
            banner=not settings.internal_only and not internal_available,
            active_ai_jobs=(
                self._active_ai_job_count(db, workspace_id) if self._active_ai_job_count else 0
            ),
        )


def _audited(record: WorkspaceAiSettingsRecord, models: WorkspaceModels) -> dict[str, object]:
    def ids(values: tuple[uuid.UUID, ...]) -> list[str]:
        return sorted(map(str, values))

    def one(value: uuid.UUID | None) -> str | None:
        return str(value) if value else None

    return {
        "internal_only": record.internal_only,
        "share_profiles": record.share_profiles,
        "share_documents": record.share_documents,
        "share_samples": record.share_samples,
        "auto_retrieve": record.auto_retrieve,
        "agent_model_ids": ids(models.agent),
        "default_agent_model_id": one(models.default_agent),
        "light_model_ids": ids(models.light),
        "default_light_model_id": one(models.default_light),
        "embedding_model_id": one(models.embedding),
        "vision_model_id": one(models.vision),
        "rerank_model_id": one(models.rerank),
    }
