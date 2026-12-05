"""Builds the ``AssistantService`` with all the services its tools call.

Shared by the HTTP API (a chat) and the worker (an assistant job, which runs the same agent
loop), so both assemble the assistant the same way.
"""

from __future__ import annotations

import sqlalchemy as sa

from dawam.modules.activity import ActivityService
from dawam.modules.auth import AuthService
from dawam.modules.changesets import ChangeSetService, ObjectHandlers
from dawam.modules.collaboration import CommentService
from dawam.modules.files import DocumentSearchService, FileService
from dawam.modules.jobs import JobRunner, JobService
from dawam.modules.kpis import KpiLinkSuggestionService, KpiService, kpis_for_score
from dawam.modules.lineage import LineageService
from dawam.modules.llm import AdapterFactory, ProviderService, RoleService, WorkspaceAiService
from dawam.modules.memory import MemoryService
from dawam.modules.notifications import NotificationService
from dawam.modules.sources import (
    CatalogSuggestionService,
    ConnectionService,
    DataDictionaryService,
    PiiService,
    ProfilingService,
    RelationshipService,
    SnapshotService,
    SourceQueryService,
    SourceSystemService,
)
from dawam.modules.warehouse import (
    DataWarehouseService,
    DdlService,
    DwSuggestionService,
    EvaluationService,
    GenerationService,
    MappingDraftService,
    MappingExportService,
    MappingService,
    MappingSuggestionService,
    ModelService,
    ScoreService,
    SkippedActionService,
    StagingMappingsService,
    ValidationService,
)
from dawam.modules.web import Network, WebService
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.config import Settings
from dawam.platform.storage import FileStorage

from .dw_generation import DwGenerationJobs
from .internal.tools import ToolRegistry, ToolServices
from .kpi_auto_link import KpiAutoLinkJobs
from .mapping_drafts import MappingDraftJobs
from .service import AssistantService, readable_conversations


def build_assistant_service(
    engine: sa.Engine,
    settings: Settings,
    clock: Clock,
    *,
    jobs: JobRunner,
    storage: FileStorage,
    document_search: DocumentSearchService,
    change_set_handlers: ObjectHandlers,
    llm_adapters: AdapterFactory | None = None,
    web_network: Network | None = None,
) -> AssistantService:
    workspaces = WorkspaceService(engine, clock=clock)
    systems = SourceSystemService(engine, workspaces=workspaces, clock=clock)
    providers = ProviderService(
        engine,
        encryption_key=settings.encryption_key.get_secret_value(),
        clock=clock,
        **({"adapters": llm_adapters} if llm_adapters else {}),
    )
    encryption_key = settings.encryption_key.get_secret_value()
    warehouses = DataWarehouseService(engine, workspaces=workspaces, clock=clock)
    model = ModelService(engine, workspaces=workspaces, clock=clock)
    snapshots = SnapshotService(
        engine, workspaces=workspaces, jobs=jobs, encryption_key=encryption_key, clock=clock
    )
    ai = WorkspaceAiService(engine, workspaces=workspaces, clock=clock)
    change_sets = ChangeSetService(
        engine,
        workspaces=workspaces,
        handlers=change_set_handlers,
        notifications=NotificationService(engine, clock=clock),
        clock=clock,
        conversations=readable_conversations(engine),
    )
    roles = RoleService(engine, providers=providers, clock=clock)
    kpis = KpiService(engine, workspaces=workspaces, systems=systems, clock=clock)
    jobs_service = JobService(engine, runner=jobs, clock=clock)
    generation = GenerationService(engine, workspaces=workspaces)
    users = AuthService(engine, settings, clock=clock).get_user
    tools = ToolRegistry(
        workspaces,
        ToolServices(
            kpis=kpis,
            change_sets=change_sets,
            files=FileService(
                engine,
                workspaces=workspaces,
                systems=systems,
                warehouses=DataWarehouseService(engine, workspaces=workspaces, clock=clock),
                storage=storage,
                search=document_search,
                clock=clock,
                max_upload_bytes=settings.upload_max_bytes,
            ),
            snapshots=SnapshotService(
                engine,
                workspaces=workspaces,
                jobs=jobs,
                encryption_key=encryption_key,
                clock=clock,
            ),
            profiling=ProfilingService(
                engine,
                workspaces=workspaces,
                jobs=jobs,
                encryption_key=encryption_key,
                clock=clock,
            ),
            pii=PiiService(engine, workspaces=workspaces, clock=clock),
            documents=document_search,
            validation=ValidationService(
                engine,
                workspaces=workspaces,
                mappings=MappingService(engine, workspaces=workspaces, clock=clock),
            ),
            source_queries=SourceQueryService(
                engine,
                workspaces=workspaces,
                encryption_key=encryption_key,
                clock=clock,
            ),
            jobs=jobs_service,
            scores=ScoreService(engine, workspaces=workspaces, clock=clock, kpis=kpis_for_score),
            evaluations=EvaluationService(
                engine,
                workspaces=workspaces,
                model=ModelService(engine, workspaces=workspaces, clock=clock),
                clock=clock,
            ),
            lineage=LineageService(engine, workspaces=workspaces),
            generation=generation,
            mapping_drafts=MappingDraftService(engine, workspaces=workspaces),
            relationships=RelationshipService(
                engine,
                workspaces=workspaces,
                jobs=jobs,
                encryption_key=encryption_key,
                clock=clock,
            ),
            ddl=DdlService(warehouses, model),
            mapping_exports=MappingExportService(
                engine,
                warehouses,
                model,
                MappingService(engine, workspaces=workspaces, clock=clock),
            ),
            dictionaries=DataDictionaryService(snapshots, systems),
            systems=systems,
            connections=ConnectionService(
                engine, workspaces=workspaces, encryption_key=encryption_key, clock=clock
            ),
            model=model,
            mappings=MappingService(engine, workspaces=workspaces, clock=clock),
            staging_mappings=StagingMappingsService(engine, workspaces=workspaces),
            catalog_suggestions=CatalogSuggestionService(
                engine, workspaces=workspaces, jobs=jobs, clock=clock
            ),
            comments=CommentService(
                engine,
                workspaces=workspaces,
                auth=AuthService(engine, settings, clock=clock),
                notifications=NotificationService(engine, clock=clock),
                clock=clock,
            ),
            activity=ActivityService(engine, auth=AuthService(engine, settings, clock=clock)),
            web=WebService(
                engine,
                encryption_key=encryption_key,
                clock=clock,
                network=web_network,
                internal_only=lambda workspace_id: ai.settings(workspace_id).internal_only,
                jina_api_key=(
                    settings.jina_api_key.get_secret_value() if settings.jina_api_key else None
                ),
                crawl4ai_url=settings.crawl4ai_url,
                crawl4ai_api_token=(
                    settings.crawl4ai_api_token.get_secret_value()
                    if settings.crawl4ai_api_token
                    else None
                ),
            ),
            memory=MemoryService(engine, workspaces=workspaces, change_sets=change_sets),
            dw_generation=DwGenerationJobs(
                engine,
                workspaces=workspaces,
                roles=roles,
                ai=ai,
                jobs=jobs_service,
                generation=generation,
                suggestions=DwSuggestionService(engine, workspaces=workspaces, clock=clock),
                kpis=kpis,
                users=users,
                link_suggestions=KpiLinkSuggestionService(
                    engine, workspaces=workspaces, kpis=kpis, clock=clock
                ),
                skips=SkippedActionService(engine, workspaces=workspaces, clock=clock),
            ),
            mapping_draft_jobs=MappingDraftJobs(
                engine,
                workspaces=workspaces,
                roles=roles,
                ai=ai,
                jobs=jobs_service,
                drafts=MappingDraftService(engine, workspaces=workspaces),
                suggestions=MappingSuggestionService(engine, workspaces=workspaces, clock=clock),
                users=users,
                skips=SkippedActionService(engine, workspaces=workspaces, clock=clock),
            ),
            kpi_auto_link_jobs=KpiAutoLinkJobs(
                engine,
                workspaces=workspaces,
                roles=roles,
                ai=ai,
                jobs=jobs_service,
                suggestions=KpiLinkSuggestionService(
                    engine, workspaces=workspaces, kpis=kpis, clock=clock
                ),
                users=users,
                skips=SkippedActionService(engine, workspaces=workspaces, clock=clock),
            ),
        ),
        source_query_seconds=settings.assistant_source_query_seconds,
    )
    return AssistantService(
        engine,
        workspaces=workspaces,
        roles=roles,
        ai=ai,
        tools=tools,
        clock=clock,
        max_tool_calls=settings.assistant_max_tool_calls,
        max_job_tool_calls=settings.assistant_job_max_tool_calls,
        job_supervisor=settings.assistant_job_supervisor,
        users=users,
    )
