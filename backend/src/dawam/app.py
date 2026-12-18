"""Composition root: builds the FastAPI app and wires implementations to ports.

This is the only place that decides which concrete adapters (email sender, job
runner, ...) the app uses; tests pass their own ``Services``.
"""

from __future__ import annotations

import functools
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

import anyio.to_thread
from fastapi import APIRouter, Depends, FastAPI
from sqlalchemy.orm import Session
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import dawam
from dawam import job_handlers, update_check
from dawam.job_handlers import default_ocr, default_parser
from dawam.modules import ALL_MODULES
from dawam.modules.admin import SystemSettingsService
from dawam.modules.assistant import (
    AnswerRunner,
    LiveEvents,
    close_lost_runs,
    configure_injection_check,
    stop_workspace_replies,
)
from dawam.modules.auth import AuthService
from dawam.modules.files import DocumentAiPolicy, DocumentParser, OcrEngine
from dawam.modules.jobs import JobRunner, JobService, QueuedJobRunner
from dawam.modules.kpis import kpi_formulas_check, kpis_for_score
from dawam.modules.llm import (
    AdapterFactory,
    adapter_for,
    fake_adapter_factory,
    on_workspace_created,
)
from dawam.modules.mail import MailService
from dawam.modules.warehouse import (
    ScoreScheduler,
    ScoreService,
    hashed_staging_mappings,
    install_regeneration_clock,
    install_score_recalculation,
    staged_system_check,
    staged_systems_check,
    uninstall_score_recalculation,
)
from dawam.modules.web import Network
from dawam.modules.workspaces import InvitedWorkspaceMembership, WorkspaceService
from dawam.platform import health, meta
from dawam.platform.api_docs import install_api_docs
from dawam.platform.body_limit import BodySizeLimitMiddleware
from dawam.platform.clock import Clock, system_clock
from dawam.platform.config import ConfigError, Settings, load_settings
from dawam.platform.csrf import CsrfCookieMiddleware, require_csrf
from dawam.platform.db import create_engine
from dawam.platform.email import EmailSender, SmtpEmailSender
from dawam.platform.errors import ERROR_RESPONSES, install_error_handlers
from dawam.platform.logs import install_request_id_on_records
from dawam.platform.migrations import upgrade_to_head
from dawam.platform.pii_entities import configure_entity_detector
from dawam.platform.request_context import RequestContextMiddleware
from dawam.platform.security_headers import SecurityHeadersMiddleware
from dawam.platform.storage import create_storage
from dawam.platform.tracing import configure_tracing
from dawam.wiring import downstream as downstream_service
from dawam.wiring import source_changes_after_snapshot

API_PREFIX = "/api/v1"

UPLOAD_PATH = re.compile(
    rf"{API_PREFIX}/workspaces/[^/]+/systems/[^/]+/(files|import/upload|import/validate)"
)
"""The upload routes (files module, Schema Import); their body is size-limited while it streams."""
UPLOAD_OVERHEAD_BYTES = 64 * 1024
"""Allowed on top of the file limit for the multipart framing around the file."""

ANSWER_SHUTDOWN_SECONDS = 10.0
"""How long shutting down waits for the Assistant's running answers; one still running is
then lost, and closed as interrupted at the next start."""

logger = logging.getLogger("dawam.app")


@dataclass
class Services:
    email: EmailSender
    jobs: JobRunner
    clock: Clock = system_clock
    llm_adapters: AdapterFactory | None = None
    """Builds the LLM adapter for a provider; ``None`` uses the real ones (tests pass a fake)."""
    document_ai: DocumentAiPolicy | None = None
    """What each Workspace lets documents share with a model; ``None``: its AI privacy
    settings (``WorkspaceDocumentAi``)."""
    document_parser: DocumentParser | None = None
    """Layout-aware parser for indexed documents; ``None`` uses the one the settings name
    (tests pass a fake)."""
    ocr_engine: OcrEngine | None = None
    """OCR for the scanned pages of indexed PDFs; ``None`` uses the one the settings name
    (tests pass a fake)."""
    web_network: Network | None = None
    """What web search and web fetch reach the internet through; ``None``: the real network
    (tests pass a fake, so no test reaches a search provider or a web page)."""


def default_services() -> Services:
    # Jobs are queued in Postgres for the worker process; tests run them inline.
    return Services(email=SmtpEmailSender(), jobs=QueuedJobRunner())


def create_app(settings: Settings | None = None, *, services: Services | None = None) -> FastAPI:
    settings = settings or load_settings()
    services = services or default_services()
    if settings.fake_llm:
        logger.warning("DAWAM_FAKE_LLM is on: every LLM provider is a fake. Tests only.")
        services.llm_adapters = services.llm_adapters or fake_adapter_factory
    install_request_id_on_records()
    if settings.otel_endpoint:
        configure_tracing(settings)
    configure_injection_check(settings.injection_check_enabled)
    if settings.pii_ner_enabled:
        configure_entity_detector(settings)
    engine = create_engine(settings.database_url)
    # The Assistant's answers run in this process and stream their events through Redis.
    assistant_live = LiveEvents.from_url(settings.redis_url)
    assistant_runner = AnswerRunner(assistant_live)
    # The worker registers the same handlers: a job is submitted here and run there.
    job_handlers.register_job_handlers(
        services.jobs,
        engine=engine,
        settings=settings,
        clock=services.clock,
        # Looked up when a job runs: tests swap in a fake provider after the app is built.
        llm_adapters=lambda kind, config: (services.llm_adapters or adapter_for)(kind, config),
        document_ai=services.document_ai,
        parser=lambda: services.document_parser or default_parser(settings),
        ocr=lambda: services.ocr_engine or default_ocr(settings),
    )

    # Regeneration offers are timed like the change that caused them.
    install_regeneration_clock(engine, services.clock)
    # Every committed design change rescores the Data Warehouse, debounced (warehouse).
    scoring = ScoreService(
        engine,
        workspaces=WorkspaceService(engine, clock=services.clock),
        clock=services.clock,
        kpis=kpis_for_score,
    )
    install_score_recalculation(
        engine,
        ScoreScheduler(
            scoring.recalculate,
            debounce_seconds=settings.score_debounce_seconds,
            on_failure=scoring.record_failure,
        ),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Streaming answers hold a thread while they wait on the provider: size the pool.
        anyio.to_thread.current_default_thread_limiter().total_tokens = settings.request_threads
        if settings.run_migrations_on_startup:
            upgrade_to_head(engine)
        try:
            AuthService(engine, settings, clock=services.clock).ensure_bootstrap_admin()
        except ConfigError as exc:
            logger.error(
                "startup failed: DAWAM is not configured correctly", extra={"problem": str(exc)}
            )
            raise
        # Answers that were running when a process died are closed as interrupted. Best effort:
        # every list, read and send runs the same check, so a database that is not reachable or
        # not migrated yet (or Redis being down) must not stop the app from starting.
        try:
            close_lost_runs(engine, assistant_live, services.clock)
        except Exception:
            logger.warning("startup: could not close lost assistant answers", exc_info=True)
        yield
        assistant_runner.wait(ANSWER_SHUTDOWN_SECONDS)
        uninstall_score_recalculation(engine)
        engine.dispose()

    app = FastAPI(
        title="DAWAM",
        version=dawam.__version__,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=None,  # served by install_api_docs, under its own CSP
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.services = services
    app.state.engine = engine
    app.state.assistant_live = assistant_live
    app.state.assistant_runner = assistant_runner
    app.state.score_kpis = kpis_for_score  # the score's DW-wide KPI checks read the KPIs
    # PII cannot be removed from a column a staging mapping hashes (sources asks warehouse).
    app.state.pii_hashed_mappings = hashed_staging_mappings
    # Indexing and searching uploaded documents (files); the worker builds the same service.
    app.state.document_search = job_handlers.build_document_search(
        services.jobs,
        engine,
        settings,
        services.clock,
        llm_adapters=services.llm_adapters,
        document_ai=services.document_ai,
        parser=lambda: services.document_parser or default_parser(settings),
        ocr=lambda: services.ocr_engine or default_ocr(settings),
    )
    # Where uploaded files live (local volume or S3-compatible bucket).
    app.state.storage = create_storage(settings)
    # Sign-up (auth) asks the admin module's system settings who may register.
    app.state.registration_policy = SystemSettingsService(engine)
    # The one email-delivery service; auth reaches it here, as its Mailer port.
    app.state.mailer = MailService(engine, settings, sender=services.email, clock=services.clock)
    # Accepting an invitation into a Workspace (auth) joins it through the workspaces module.
    app.state.invited_membership = InvitedWorkspaceMembership(clock=services.clock)

    # Archiving a Workspace (workspaces) cancels its jobs: workspaces cannot import jobs.
    jobs = JobService(engine, runner=services.jobs, clock=services.clock)
    app.state.on_workspace_archived = jobs.cancel_for_workspace
    cancellable = ("queued", "running")

    def count_ai_jobs(db: Session, workspace_id: uuid.UUID) -> int:
        return jobs.count_for_workspace(
            db, workspace_id, job_types=job_handlers.AI_ONLY_JOB_TYPES, statuses=cancellable
        )

    def turn_ai_off(
        db: Session, workspace_id: uuid.UUID, at: datetime, actor_id: uuid.UUID
    ) -> None:
        jobs.cancel_for_workspace(
            db,
            workspace_id,
            at,
            actor_id,
            job_types=job_handlers.AI_ONLY_JOB_TYPES,
            statuses=cancellable,
            cause="ai_turned_off",
        )
        stop_workspace_replies(db, workspace_id)

    app.state.active_ai_job_count = count_ai_jobs
    app.state.on_ai_turned_off = turn_ai_off
    # A structural change (a direct edit, or an accepted suggestion) is applied downstream at
    # once: warehouse cannot import propagation, which imports it.
    downstream = downstream_service(engine, services.clock)
    app.state.downstream = downstream
    app.state.on_applied = downstream.after_applied
    # A staged system's System Code is locked: sources cannot import warehouse.
    app.state.system_has_staging = staged_system_check(engine)
    app.state.systems_with_staging = staged_systems_check(engine)
    # The target platform locks while KPIs hold formula SQL: warehouse cannot read KPIs.
    app.state.workspace_has_kpi_formulas = kpi_formulas_check(engine)
    # A new Snapshot (Schema Import) lists its Source changes: sources cannot import warehouse.
    app.state.on_snapshot_created = source_changes_after_snapshot(engine, services.clock)

    # A new Workspace gets its AI settings (llm) as it is created: workspaces cannot import llm.
    app.state.on_workspace_created = on_workspace_created
    # A new embedding model (llm) has the documents embedded again (files): llm cannot import files.
    app.state.on_embedding_model_changed = app.state.document_search.start_reembed

    install_error_handlers(app)
    app.add_middleware(CsrfCookieMiddleware)
    # Uploads are cut off while they stream, not after Starlette has spooled them all.
    app.add_middleware(
        BodySizeLimitMiddleware,
        path=UPLOAD_PATH,
        limit=lambda: settings.upload_max_bytes + UPLOAD_OVERHEAD_BYTES,
    )
    app.add_middleware(RequestContextMiddleware)
    # Added after the others, so it is outside them and also covers the 500s
    # RequestContextMiddleware renders.
    app.add_middleware(
        SecurityHeadersMiddleware, hsts_max_age_seconds=settings.hsts_max_age_seconds
    )
    # Outermost: everything inside sees the real client address and scheme. Only a
    # request from DAWAM_FORWARDED_ALLOW_IPS (in Compose, the `edge` proxy) may set
    # them through X-Forwarded-For / X-Forwarded-Proto; anyone else's are ignored.
    app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.forwarded_allow_ips)

    app.include_router(_api_router())
    app.include_router(health.router)
    install_api_docs(app, f"{API_PREFIX}/docs")
    return app


@functools.cache
def _api_router() -> APIRouter:
    """Every module's routes under /api/v1, built once per process.

    The routes hold no per-app state, and FastAPI caches what it derives from them on
    this router: a new app (one per test) then includes them for free instead of
    re-deriving every route, about half a second each time.
    """
    # Every state-changing API request needs the double-submit CSRF token.
    api = APIRouter(
        prefix=API_PREFIX, responses=ERROR_RESPONSES, dependencies=[Depends(require_csrf)]
    )
    api.include_router(meta.router)
    api.include_router(update_check.router)
    for module in ALL_MODULES:
        router = getattr(module, "router", None)
        if router is not None:
            api.include_router(router)
    return api
