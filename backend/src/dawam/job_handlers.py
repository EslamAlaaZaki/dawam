"""Every module's background-job handlers, by job type.

A composition root (README rule 4), shared by the two that run jobs: ``dawam.app``
(which needs the handlers to accept a submitted job, and runs them inline in tests) and
``dawam.worker`` (which runs queued jobs). Each ticket that adds a job type (spec §7:
``extract``, ``profile``, ``export``, ...) adds its handler here: to ``JOB_HANDLERS`` if
it needs nothing, or to ``_service_handlers`` if it is a method of a module's service
built on the app's database, settings and clock.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable, Mapping
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant import (
    AI_REVIEW_JOB,
    ASSISTANT_JOB,
    DW_GENERATE_JOB,
    KPI_AUTO_LINK_JOB,
    KPI_SUGGEST_JOB,
    MAPPING_DRAFT_JOB,
    DwGenerationJobs,
    MappingDraftJobs,
    build_assistant_service,
)
from dawam.modules.auth import AuthService
from dawam.modules.files import (
    INDEX_JOB,
    REINDEX_JOB,
    DoclingOcr,
    DoclingParser,
    DocumentAiPolicy,
    DocumentParser,
    DocumentSearchService,
    OcrEngine,
    RegisteredEmbeddingModels,
    RegisteredLightModels,
    RegisteredRerankModels,
    RegisteredVisionModels,
    WorkspaceDocumentAi,
)
from dawam.modules.jobs import (
    FinishedNotice,
    Job,
    JobContext,
    JobHandler,
    JobRunner,
    UnknownJobTypeError,
)
from dawam.modules.llm import (
    UNKNOWN_FEATURE,
    AdapterFactory,
    ProviderService,
    RoleService,
    ai_call_context,
    require_workspace_agent,
    workspace_has_agent,
)
from dawam.modules.sources import (
    CATALOG_SUGGEST_JOB,
    EXTRACT_JOB,
    INFER_JOB,
    PII_AI_JOB,
    PII_SCAN_JOB,
    PROFILE_JOB,
    CatalogSuggestionService,
    PiiAiDetectService,
    PiiScanService,
    ProfilingService,
    RelationshipService,
    SnapshotService,
)
from dawam.modules.warehouse import DDL_RESET_JOB, DdlService
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.config import Settings
from dawam.platform.storage import create_storage
from dawam.wiring import PiiDocuments, source_changes_after_snapshot

JOB_HANDLERS: Mapping[str, JobHandler] = {}

AI_ONLY_JOB_TYPES = (
    AI_REVIEW_JOB,
    ASSISTANT_JOB,
    CATALOG_SUGGEST_JOB,
    DW_GENERATE_JOB,
    KPI_AUTO_LINK_JOB,
    KPI_SUGGEST_JOB,
    MAPPING_DRAFT_JOB,
    PII_AI_JOB,
)
"""Jobs that need an agent model. Relationship inference, PII value scans and
document indexing can still do their deterministic work with AI off."""

AI_FEATURES: Mapping[str, str] = {
    ASSISTANT_JOB: "assistant",
    KPI_SUGGEST_JOB: "kpi_suggestions",
    KPI_AUTO_LINK_JOB: "kpi_suggestions",
    DW_GENERATE_JOB: "dw_generation",
    AI_REVIEW_JOB: "ai_review",
    MAPPING_DRAFT_JOB: "mapping_drafts",
    CATALOG_SUGGEST_JOB: "catalog_suggestions",
    PII_SCAN_JOB: "pii_scan",
    PII_AI_JOB: "pii_scan",
    INFER_JOB: "relationships",
    INDEX_JOB: "file_indexing",
    REINDEX_JOB: "file_indexing",
}
"""The feature a job type's model calls are recorded under (#631); any other type's calls
are ``unknown``, with the job's id all the same."""


_WORKSPACE_JOB_REFS = {
    KPI_AUTO_LINK_JOB: "kpi_link_suggestions",
    AI_REVIEW_JOB: "ai_review",
    DDL_RESET_JOB: "dw_ddl",
    INDEX_JOB: "document_index",
    REINDEX_JOB: "document_index",
}
_SYSTEM_JOB_REFS = {
    PROFILE_JOB: "source_profiling",
    PII_SCAN_JOB: "source_pii",
    PII_AI_JOB: "source_pii",
    INFER_JOB: "source_relationships",
    EXTRACT_JOB: "source_schema",
}


def _finished_notice(job: Job) -> FinishedNotice:
    params = job.params or {}
    if job.type == ASSISTANT_JOB:
        return FinishedNotice("assistant_job", job.id)
    if job.type == KPI_SUGGEST_JOB:
        if (system_id := params.get("source_system_id")) is not None:
            return FinishedNotice("system_kpi_suggestions", uuid.UUID(str(system_id)))
        return FinishedNotice("dw_kpi_suggestions", job.workspace_id)
    if job.type in _SYSTEM_JOB_REFS:
        return FinishedNotice(
            _SYSTEM_JOB_REFS[job.type], uuid.UUID(str(params["source_system_id"]))
        )
    return FinishedNotice(_WORKSPACE_JOB_REFS[job.type], job.workspace_id)


def with_ai_call_context(job_type: str, handler: JobHandler) -> JobHandler:
    """``handler``, with every model call it makes recorded for its job and feature."""
    feature = AI_FEATURES.get(job_type, UNKNOWN_FEATURE)

    @functools.wraps(handler)
    def run(params: Mapping[str, Any], ctx: JobContext) -> None:
        with ai_call_context(feature, job_id=ctx.job_id):
            handler(params, ctx)

    return run


@functools.cache
def _docling(accelerator: str) -> DoclingParser:
    return DoclingParser(accelerator)  # type: ignore[arg-type]  # one converter per process


def default_parser(settings: Settings) -> DocumentParser | None:
    """The layout-aware parser the settings name; ``None`` keeps the basic extraction."""
    if settings.document_parser != "docling":
        return None
    return _docling(settings.document_accelerator)


@functools.cache
def _docling_ocr(accelerator: str) -> DoclingOcr:
    return DoclingOcr(accelerator)  # type: ignore[arg-type]  # one converter per process


def default_ocr(settings: Settings) -> OcrEngine | None:
    """The OCR engine the settings name; ``None`` leaves scanned pages unread."""
    if settings.document_ocr == "off":
        return None
    return _docling_ocr(settings.document_accelerator)


def build_document_search(
    runner: JobRunner,
    engine: sa.Engine,
    settings: Settings,
    clock: Clock,
    *,
    llm_adapters: AdapterFactory | None = None,
    document_ai: DocumentAiPolicy | None = None,
    parser: Callable[[], DocumentParser | None] | None = None,
    ocr: Callable[[], OcrEngine | None] | None = None,
) -> DocumentSearchService:
    """The document search service, as the API and the worker build it. ``document_ai``
    defaults to ``WorkspaceDocumentAi``: a Workspace's documents reach a model only when
    its AI privacy settings share them (tests pass a fake policy)."""
    options = {"adapters": llm_adapters} if llm_adapters is not None else {}
    providers = ProviderService(
        engine,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
        **options,
    )
    roles = RoleService(engine, providers=providers, clock=clock)
    return DocumentSearchService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        ai=document_ai or WorkspaceDocumentAi(engine),
        embeddings=RegisteredEmbeddingModels(providers, roles, engine),
        vision=RegisteredVisionModels(providers, roles, engine),
        light=RegisteredLightModels(providers, roles, engine),
        rerank=RegisteredRerankModels(providers, roles, engine),
        jobs=runner,
        storage=create_storage(settings),
        clock=clock,
        parser=parser or (lambda: default_parser(settings)),
        ocr=ocr or (lambda: default_ocr(settings)),
    )


def _service_handlers(
    runner: JobRunner,
    engine: sa.Engine,
    settings: Settings,
    clock: Clock,
    llm_adapters: AdapterFactory | None,
    document_ai: DocumentAiPolicy | None,
    parser: Callable[[], DocumentParser | None] | None,
    ocr: Callable[[], OcrEngine | None] | None,
) -> dict[str, JobHandler]:
    snapshots = SnapshotService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        jobs=runner,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
        on_snapshot=source_changes_after_snapshot(engine, clock),
    )
    profiling = ProfilingService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        jobs=runner,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
    )
    pii_scans = PiiScanService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        jobs=runner,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
    )
    documents = build_document_search(
        runner,
        engine,
        settings,
        clock,
        llm_adapters=llm_adapters,
        document_ai=document_ai,
        parser=parser,
        ocr=ocr,
    )
    options = {"adapters": llm_adapters} if llm_adapters is not None else {}
    roles = RoleService(
        engine,
        providers=ProviderService(
            engine,
            encryption_key=settings.encryption_key.get_secret_value(),
            clock=clock,
            **options,
        ),
        clock=clock,
    )
    ddl = DdlService(
        engine, workspaces=WorkspaceService(engine, clock=clock), jobs=runner, clock=clock
    )
    pii_documents = PiiDocuments(documents, engine, settings, clock)
    pii_ai = PiiAiDetectService(engine, roles=roles, clock=clock, documents=pii_documents)
    relationships = RelationshipService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        jobs=runner,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
        roles=roles,
        documents=pii_documents,
    )
    catalog = CatalogSuggestionService(
        engine,
        workspaces=WorkspaceService(engine, clock=clock),
        jobs=runner,
        clock=clock,
        roles=roles,
        documents=pii_documents,
        users=AuthService(engine, settings, clock=clock).get_user,
        encryption_key=settings.encryption_key.get_secret_value(),
    )
    runner.on_abandoned(INDEX_JOB, documents.abandon_index)
    runner.on_abandoned(REINDEX_JOB, documents.abandon_reindex)
    for job_type in (*_WORKSPACE_JOB_REFS, *_SYSTEM_JOB_REFS, ASSISTANT_JOB, KPI_SUGGEST_JOB):
        runner.on_finished(job_type, _finished_notice)
    runner.on_finished(CATALOG_SUGGEST_JOB, catalog.finished_notice)
    runner.on_finished(DW_GENERATE_JOB, DwGenerationJobs.finished_notice)
    runner.on_finished(MAPPING_DRAFT_JOB, MappingDraftJobs.finished_notice)
    assistant = build_assistant_service(
        engine,
        settings,
        clock,
        jobs=runner,
        storage=create_storage(settings),
        document_search=documents,
        llm_adapters=llm_adapters,
    )
    return {
        ASSISTANT_JOB: assistant.run_job,
        KPI_SUGGEST_JOB: assistant.kpi_suggestions().run,
        KPI_AUTO_LINK_JOB: assistant.kpi_auto_link().run,
        DW_GENERATE_JOB: assistant.dw_generation().run,
        AI_REVIEW_JOB: assistant.ai_review().run,
        MAPPING_DRAFT_JOB: assistant.mapping_drafts().run,
        EXTRACT_JOB: snapshots.run_extraction,
        PROFILE_JOB: profiling.run_profiling,
        PII_SCAN_JOB: pii_scans.run_scan,
        PII_AI_JOB: pii_ai.run_detection,
        INFER_JOB: relationships.run_inference,
        CATALOG_SUGGEST_JOB: catalog.run,
        INDEX_JOB: documents.run_index,
        REINDEX_JOB: documents.run_reindex,
        DDL_RESET_JOB: ddl.run_reset,
    }


def register_job_handlers(
    runner: JobRunner,
    *,
    engine: sa.Engine,
    settings: Settings,
    clock: Clock,
    llm_adapters: AdapterFactory | None = None,
    document_ai: DocumentAiPolicy | None = None,
    parser: Callable[[], DocumentParser | None] | None = None,
    ocr: Callable[[], OcrEngine | None] | None = None,
) -> None:
    """Register every handler on ``runner``. A type the runner already has is left alone:
    tests build several apps on one shared runner, and the first app's handlers serve all."""
    handlers = {
        **_service_handlers(
            runner, engine, settings, clock, llm_adapters, document_ai, parser, ocr
        ),
        **JOB_HANDLERS,
    }
    for job_type, handler in handlers.items():
        try:
            runner.handler(job_type)
        except UnknownJobTypeError:
            runner.register(job_type, with_ai_call_context(job_type, handler))
    for job_type in AI_ONLY_JOB_TYPES:
        runner.on_queue(
            job_type, _skip_pii_without_agent if job_type == PII_AI_JOB else require_workspace_agent
        )


def _skip_pii_without_agent(db: Session, workspace_id: uuid.UUID) -> str | None:
    """Detect PII still returns both job results even if only the value scan can run."""
    if not workspace_has_agent(db, workspace_id, lock=True):
        return "Skipped: this Workspace has no agent model, so the AI did not review the tables."
    return None
