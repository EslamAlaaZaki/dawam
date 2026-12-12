"""Files in a Workspace: the file areas of Source Systems and the Data Warehouse,
uploads, in-browser editing, downloads and zips.

Handlers only translate HTTP to ``FileService`` calls; the service authorizes every
call through the workspaces module's policy, so no handler looks at roles.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from dawam.modules.auth import CurrentUser, User
from dawam.modules.lineage import InventoryFormatParam, PiiInventoryServiceDep
from dawam.modules.sources import DataDictionaryServiceDep, SourceSystemService
from dawam.modules.warehouse import (
    DataWarehouseService,
    MappingExportServiceDep,
    ScoreExportServiceDep,
    ScoreReportFormatQuery,
    SheetFormat,
    SheetLayer,
)
from dawam.modules.workspaces import INSTALLATION, Action, WorkspaceService, can
from dawam.platform.errors import ApiError
from dawam.platform.pagination import DEFAULT_PAGE_SIZE, PageCursor, PageLimit

from .search import DocumentSearchService, Passage, PassageFilters, StageEntry
from .service import FileContent, FileService, FileSuggestion
from .service import SourcedFile as SourcedFileView
from .service import WorkspaceFile as WorkspaceFileView

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["files"])
admin_router = APIRouter(prefix="/admin/llm/document-ai", tags=["files"])


def file_service(request: Request) -> FileService:
    state = request.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    return FileService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(state.engine, workspaces=workspaces, clock=clock),
        warehouses=DataWarehouseService(state.engine, workspaces=workspaces, clock=clock),
        storage=state.storage,
        search=state.document_search,
        clock=clock,
        max_upload_bytes=state.settings.upload_max_bytes,
    )


FileServiceDep = Annotated[FileService, Depends(file_service)]


def installation_admin(user: CurrentUser) -> User:
    if not can(user, Action.MANAGE_SYSTEM_SETTINGS, INSTALLATION):
        raise ApiError(403, "forbidden", "Only admins can do this.")
    return user


InstallationAdmin = Annotated[User, Depends(installation_admin)]


def document_search(request: Request) -> DocumentSearchService:
    return request.app.state.document_search


DocumentSearchDep = Annotated[DocumentSearchService, Depends(document_search)]


class WorkspaceFile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    owner_kind: str = Field(description="`source_system` or `data_warehouse`.")
    owner_id: uuid.UUID
    name: str
    kind: str = Field(
        description="Where it came from: `uploaded`, `generated` (an export a member ran with "
        "a button) or `ai_generated` (a file accepted from Suggested)."
    )
    mime: str = Field(description="The type found in the content, not the one the client sent.")
    size: int = Field(description="Bytes.")
    text_status: str = Field(
        description="`extracted`, `no_text_found` (e.g. a scanned PDF) or `none` (an image, "
        "or a file whose text is not extracted yet)."
    )
    index_status: str = Field(
        description="Where indexing for search is: `queued`, `extracting`, `ocr`, `chunking`, "
        "`embedding`, then `indexed` or `failed`."
    )
    index_error: str | None = Field(description="Why indexing `failed`; null otherwise.")
    index_note: str | None = Field(
        default=None,
        description="Something worth knowing about the last indexing that did not fail it, "
        "e.g. that the self-hosted OCR engine read the scanned pages instead of the Workspace's "
        "vision model; null otherwise.",
    )
    embedding_error: str | None = Field(
        default=None,
        description="Why some or all passages of an `indexed` file have no vector (search "
        "still finds them by full-text); null when every passage is embedded or embedding is "
        "off by the Workspace's settings.",
    )
    text_only: bool = Field(
        default=False,
        description="Indexed, but no passage has a vector: shown as Text only. False for a "
        "partly embedded file (`embedding_error` then says how many passages missed out).",
    )
    updated_by: uuid.UUID | None
    updated_at: datetime


class WorkspaceFilePage(BaseModel):
    items: list[WorkspaceFile]
    next_cursor: str | None = Field(description="The `cursor` of the next page; null on the last.")


def _out(file: WorkspaceFileView) -> WorkspaceFile:
    return WorkspaceFile.model_validate(file)


class FileSourceOut(BaseModel):
    kind: str = Field(description="`source_system` or `data_warehouse`.")
    id: uuid.UUID = Field(description="The Source System's or the Data Warehouse's id.")
    name: str = Field(description="The Source System's name, or `Data Warehouse`.")


class SourcedFile(WorkspaceFile):
    source: FileSourceOut = Field(description="The file area the file is in.")


class SourcedFilePage(BaseModel):
    items: list[SourcedFile]
    next_cursor: str | None = Field(description="The `cursor` of the next page; null on the last.")


def _sourced(item: SourcedFileView) -> SourcedFile:
    return SourcedFile(
        **WorkspaceFile.model_validate(item.file).model_dump(),
        source=FileSourceOut(kind=item.source.kind, id=item.source.id, name=item.source.name),
    )


class SuggestedFile(BaseModel):
    id: uuid.UUID
    source: FileSourceOut = Field(description="The file area the file is suggested for.")
    name: str
    mime: str
    size: int = Field(description="Bytes.")
    action: str = Field(
        description="`added` (a new file), `updated` (it replaces the file of that name) or "
        "`out_of_date` (the file it would replace changed or was deleted after the suggestion; "
        "it can only be rejected). Worked out again each time the rows are read."
    )
    was_new: bool = Field(
        description="It was suggested as a new file; if `action` is `updated`, a file of "
        "that name appeared since."
    )
    current_kind: str | None = Field(
        description="The `kind` of the file of the same name now; null if there is none."
    )
    current_updated_at: datetime | None
    origin: str = Field(description="`chat` or `job`: where the Assistant wrote it.")
    conversation_id: uuid.UUID | None = Field(
        description="The Assistant conversation it came from, if known."
    )
    created_at: datetime


class SuggestedFiles(BaseModel):
    items: list[SuggestedFile]


def _suggested(item: FileSuggestion) -> SuggestedFile:
    return SuggestedFile(
        id=item.id,
        source=FileSourceOut(kind=item.source.kind, id=item.source.id, name=item.source.name),
        name=item.name,
        mime=item.mime,
        size=item.size,
        action=item.action,
        was_new=item.was_new,
        current_kind=item.current_kind,
        current_updated_at=item.current_updated_at,
        origin=item.origin,
        conversation_id=item.conversation_id,
        created_at=item.created_at,
    )


class FoundFile(BaseModel):
    id: uuid.UUID
    path: str = Field(description="The file's name in its area, folders included.")
    source: FileSourceOut
    mime: str
    index_status: str = Field(
        description="`queued`, `extracting`, `ocr`, `chunking`, `embedding`, `indexed` or `failed`."
    )
    mentionable: bool = Field(
        description="It has text (extracted, or an image's description), so it can be "
        "mentioned to the assistant."
    )


class FoundFiles(BaseModel):
    items: list[FoundFile]


@router.get("/files/search", operation_id="searchWorkspaceFiles")
def search_workspace_files(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    q: Annotated[
        str, Query(max_length=255, description="Part of the path (any case); empty lists all.")
    ] = "",
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> FoundFiles:
    """The files of every file area (each Source System's and the Data Warehouse's) whose
    path contains `q`, by path: what a member picks from to @mention files to the
    assistant. Any member; 404 for non-members."""
    return FoundFiles(
        items=[
            FoundFile(
                id=m.file.id,
                path=m.file.name,
                source=FileSourceOut(kind=m.source.kind, id=m.source.id, name=m.source.name),
                mime=m.file.mime,
                index_status=m.file.index_status,
                mentionable=m.mentionable,
            )
            for m in files.find(user, workspace_id, q, limit=limit)
        ]
    )


@router.get("/files", operation_id="listWorkspaceFiles")
def list_workspace_files(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    cursor: PageCursor = None,
) -> SourcedFilePage:
    """The files of every file area, each Source System's and the Data Warehouse's, with
    the area each is in, by name (any member)."""
    page = files.list_workspace(user, workspace_id, limit=limit, cursor=cursor)
    return SourcedFilePage(items=[_sourced(i) for i in page.items], next_cursor=page.next_cursor)


@router.get("/files/suggestions", operation_id="listSuggestedFiles")
def list_suggested_files(
    workspace_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> SuggestedFiles:
    """The files the Assistant wrote that wait to be accepted, in every file area, newest
    first (any member). Nothing is saved until a member accepts one."""
    return SuggestedFiles(items=[_suggested(s) for s in files.list_suggestions(user, workspace_id)])


@router.get("/systems/{system_id}/files/suggestions", operation_id="listSourceSystemSuggestedFiles")
def list_source_system_suggested_files(
    workspace_id: uuid.UUID, system_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> SuggestedFiles:
    """The suggested files of one Source System's file area, newest first (any member)."""
    return SuggestedFiles(
        items=[_suggested(s) for s in files.list_suggestions(user, workspace_id, system_id)]
    )


DownloadFormat = Annotated[
    Literal["pdf"] | None,
    Query(description="`pdf` renders a Markdown file as a PDF; absent is the original file."),
]


@router.get(
    "/files/suggestions/{suggestion_id}/download",
    operation_id="downloadSuggestedFile",
    response_class=Response,
    responses={
        200: {
            "content": {"application/octet-stream": {}, "application/pdf": {}},
            "description": "The file.",
        }
    },
)
def download_suggested_file(
    workspace_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    format: DownloadFormat = None,
) -> Response:
    """A suggested file's content (any member), always as an attachment: the way to check
    it before accepting. ``format=pdf`` renders a Markdown file as a PDF."""
    if format == "pdf":
        return _download_response(files.suggested_file_pdf(user, workspace_id, suggestion_id))
    return _download_response(files.suggested_file(user, workspace_id, suggestion_id))


@router.post("/files/suggestions/{suggestion_id}/accept", operation_id="acceptSuggestedFile")
def accept_suggested_file(
    workspace_id: uuid.UUID, suggestion_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> WorkspaceFile:
    """Save a suggested file (owners and editors): it overwrites the file of that name with
    no history and is indexed for search. 409 `suggestion_out_of_date` for one that can only
    be rejected."""
    return _out(files.accept_suggestion(user, workspace_id, suggestion_id))


@router.delete(
    "/files/suggestions/{suggestion_id}", operation_id="rejectSuggestedFile", status_code=204
)
def reject_suggested_file(
    workspace_id: uuid.UUID, suggestion_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> Response:
    """Delete a suggested file (owners and editors); nothing is remembered."""
    files.reject_suggestion(user, workspace_id, suggestion_id)
    return Response(status_code=204)


@router.get("/systems/{system_id}/files", operation_id="listSourceSystemFiles")
def list_source_system_files(
    workspace_id: uuid.UUID,
    system_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    cursor: PageCursor = None,
) -> WorkspaceFilePage:
    """The files and documents of a Source System's file area (any member), by name."""
    page = files.list_for_system(user, workspace_id, system_id, limit=limit, cursor=cursor)
    return WorkspaceFilePage(items=[_out(f) for f in page.items], next_cursor=page.next_cursor)


@router.post("/systems/{system_id}/files", operation_id="uploadSourceSystemFile", status_code=201)
def upload_source_system_file(
    workspace_id: uuid.UUID,
    system_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="The document to upload.")],
    user: CurrentUser,
    files: FileServiceDep,
) -> WorkspaceFile:
    """Upload a document to a Source System (owners and editors), as multipart form data.
    PDF, DOCX, XLSX, Markdown, text and PNG/JPEG/GIF/WebP images up to the size limit
    (25 MB by default); the type is checked against the content. A file with the same
    name is overwritten. 413 `file_too_large`, 415 `unsupported_file_type`,
    422 `invalid_file_name`."""
    return _out(
        files.upload(user, workspace_id, system_id, filename=file.filename or "", content=file.file)
    )


@router.post(
    "/systems/{system_id}/files/data-dictionary",
    operation_id="saveDataDictionary",
    status_code=201,
)
def save_data_dictionary(
    workspace_id: uuid.UUID,
    system_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    dictionaries: DataDictionaryServiceDep,
) -> WorkspaceFile:
    """Export the Source System's data dictionary into its file area as
    `data-dictionary-<code>.xlsx` (owners and editors), overwriting the previous one.
    404 before the first Snapshot."""
    export = dictionaries.export(user, workspace_id, system_id)
    return _out(
        files.save_generated(user, workspace_id, system_id, name=export.name, data=export.data)
    )


@router.post(
    "/data-warehouse/files/mapping-sheet", operation_id="saveMappingSheet", status_code=201
)
def save_mapping_sheet(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    exports: MappingExportServiceDep,
    format: SheetFormat = "xlsx",
    layer: SheetLayer = None,
) -> WorkspaceFile:
    """Export the mapping sheet into the Data Warehouse's file area as
    `mapping-sheet-<layer>.<format>` (or `mapping-sheet-data-warehouse.<format>`),
    overwriting the previous one (owners and editors). 404 before the Data Warehouse is
    set up."""
    sheet = exports.export(user, workspace_id, fmt=format, layer=layer)
    return _out(
        files.save_generated_to_warehouse(user, workspace_id, name=sheet.name, data=sheet.data)
    )


@router.post("/data-warehouse/files/score-report", operation_id="saveScoreReport", status_code=201)
def save_score_report(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    exports: ScoreExportServiceDep,
    format: ScoreReportFormatQuery = "md",
) -> WorkspaceFile:
    """Export the score report into the Data Warehouse's file area as
    `score-report.<format>`, overwriting the previous one (owners and editors). 404 before
    the Data Warehouse is set up."""
    report = exports.export(user, workspace_id, fmt=format)
    return _out(
        files.save_generated_to_warehouse(user, workspace_id, name=report.name, data=report.data)
    )


@router.post(
    "/data-warehouse/files/pii-inventory", operation_id="savePiiInventory", status_code=201
)
def save_pii_inventory(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    inventories: PiiInventoryServiceDep,
    format: InventoryFormatParam = "xlsx",
) -> WorkspaceFile:
    """Export the PII inventory into the Data Warehouse's file area as
    `pii-inventory.<format>`, overwriting the previous one (owners and editors). 404 before
    the Data Warehouse is set up."""
    inventory = inventories.export(user, workspace_id, fmt=format)
    return _out(
        files.save_generated_to_warehouse(
            user, workspace_id, name=inventory.name, data=inventory.data
        )
    )


ScoreReportDownloadFormat = Annotated[
    Literal["pdf", "md", "xlsx"],
    Query(description="`pdf`, `md` (Markdown) or `xlsx` (Summary, Layers, Tables, Failed checks)."),
]
InventoryDownloadFormat = Annotated[
    Literal["pdf", "xlsx", "md"],
    Query(description="`pdf`, `xlsx` (three sheets) or `md` (Markdown tables)."),
]
_REPORT_MIMES: dict[str, dict[str, Any]] = {
    "content": {
        "text/markdown": {},
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {},
        "application/pdf": {},
    }
}


@router.get(
    "/data-warehouse/score/report",
    operation_id="downloadScoreReport",
    tags=["score"],
    response_class=Response,
    responses={200: {**_REPORT_MIMES, "description": "The score report."}},
)
def download_score_report(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    exports: ScoreExportServiceDep,
    format: ScoreReportDownloadFormat = "md",
) -> Response:
    """The latest score as a report (any member): the overall, per-Layer and per-table
    scores, and every failed check with its severity, object and fix hint. `pdf` renders the
    Markdown as a PDF (`score-report.pdf`). To keep a copy, save it to the file area with
    `POST .../files/score-report`. 404 before the Data Warehouse is set up."""
    report = exports.export(user, workspace_id, fmt="md" if format == "pdf" else format)
    if format == "pdf":
        return _download_response(files.markdown_pdf(workspace_id, report.name, report.data))
    return _download_response(FileContent(name=report.name, mime=report.mime, data=report.data))


@router.get(
    "/pii/inventory/export",
    operation_id="downloadPiiInventory",
    tags=["lineage"],
    response_class=Response,
    responses={200: {**_REPORT_MIMES, "description": "The PII inventory."}},
)
def download_pii_inventory(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    inventories: PiiInventoryServiceDep,
    format: InventoryDownloadFormat = "xlsx",
) -> Response:
    """The PII inventory (any member): the accepted PII source columns and the DW columns
    they feed, with category, hashing (`pseudonymised` or `not hashed`), handling note and
    reviewer, never values. PII-influenced tables are listed on their own sheet or section.
    `pdf` renders the Markdown as a PDF (`pii-inventory.pdf`). To keep a copy, save it to the
    file area with `POST .../data-warehouse/files/pii-inventory`."""
    inventory = inventories.export(user, workspace_id, fmt="md" if format == "pdf" else format)
    if format == "pdf":
        return _download_response(files.markdown_pdf(workspace_id, inventory.name, inventory.data))
    return _download_response(
        FileContent(name=inventory.name, mime=inventory.mime, data=inventory.data)
    )


def _download_response(content: FileContent) -> Response:
    return Response(
        content.data,
        media_type=content.mime,
        headers={
            "Content-Disposition": _attachment(content.name),
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _attachment(name: str) -> str:
    """A ``Content-Disposition: attachment`` value for ``name`` (RFC 6266 / 5987)."""
    fallback = "".join(
        c if c.isascii() and c.isprintable() and c not in '"\\%' else "_" for c in name
    )
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


@router.get(
    "/files/{file_id}/download",
    operation_id="downloadFile",
    response_class=Response,
    responses={
        200: {
            "content": {"application/octet-stream": {}, "application/pdf": {}},
            "description": "The file.",
        }
    },
)
def download_file(
    workspace_id: uuid.UUID,
    file_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    format: DownloadFormat = None,
) -> Response:
    """A file's content (any member), always as an attachment, never shown inline.
    ``format=pdf`` renders a Markdown file as a PDF (422 ``not_convertible`` for others)."""
    if format == "pdf":
        return _download_response(files.download_pdf(user, workspace_id, file_id))
    return _download_response(files.download(user, workspace_id, file_id))


_ZIP_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"content": {"application/zip": {}}, "description": "The area's files as a zip."}
}


@router.get(
    "/systems/{system_id}/files/download",
    operation_id="downloadSourceSystemFiles",
    response_class=Response,
    responses=_ZIP_RESPONSES,
)
def download_source_system_files(
    workspace_id: uuid.UUID, system_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> Response:
    """The whole file area of a Source System as a zip (any member)."""
    return _download_response(files.zip_system_area(user, workspace_id, system_id))


@router.get("/data-warehouse/files", operation_id="listDataWarehouseFiles")
def list_data_warehouse_files(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    files: FileServiceDep,
    limit: PageLimit = DEFAULT_PAGE_SIZE,
    cursor: PageCursor = None,
) -> WorkspaceFilePage:
    """The files of the Data Warehouse's file area (any member), by name. 404 until the
    Data Warehouse is set up."""
    page = files.list_for_warehouse(user, workspace_id, limit=limit, cursor=cursor)
    return WorkspaceFilePage(items=[_out(f) for f in page.items], next_cursor=page.next_cursor)


@router.post("/data-warehouse/files", operation_id="uploadDataWarehouseFile", status_code=201)
def upload_data_warehouse_file(
    workspace_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="The file to upload.")],
    user: CurrentUser,
    files: FileServiceDep,
) -> WorkspaceFile:
    """Upload a file to the Data Warehouse's file area (owners and editors), as multipart
    form data; same types and limits as a Source System upload."""
    return _out(
        files.upload_to_warehouse(
            user, workspace_id, filename=file.filename or "", content=file.file
        )
    )


@router.get(
    "/data-warehouse/files/download",
    operation_id="downloadDataWarehouseFiles",
    response_class=Response,
    responses=_ZIP_RESPONSES,
)
def download_data_warehouse_files(
    workspace_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> Response:
    """The whole file area of the Data Warehouse as a zip (any member)."""
    return _download_response(files.zip_warehouse_area(user, workspace_id))


class TextContent(BaseModel):
    file: WorkspaceFile
    content: str = Field(description="The file's text (UTF-8).")


class TextUpdate(BaseModel):
    content: str = Field(description="The new text; it overwrites the file in place.")


@router.get("/files/{file_id}/content", operation_id="readFileText")
def read_file_text(
    workspace_id: uuid.UUID, file_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> TextContent:
    """A text file's content for editing (any member). 415 `not_editable` for a binary
    file (PDF, DOCX, XLSX, images)."""
    text = files.read_text(user, workspace_id, file_id)
    return TextContent(file=_out(text.file), content=text.content)


@router.put("/files/{file_id}/content", operation_id="saveFileText")
def save_file_text(
    workspace_id: uuid.UUID,
    file_id: uuid.UUID,
    body: TextUpdate,
    user: CurrentUser,
    files: FileServiceDep,
) -> WorkspaceFile:
    """Overwrite a Markdown, SQL, YAML, CSV, JSON or text file in place (owners and
    editors); there is no version history. 413 `file_too_large`, 415 `not_editable`."""
    return _out(files.write_text(user, workspace_id, file_id, content=body.content))


@router.put("/files/{file_id}/replace", operation_id="replaceFile")
def replace_file(
    workspace_id: uuid.UUID,
    file_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="The new content, of the same type.")],
    user: CurrentUser,
    files: FileServiceDep,
) -> WorkspaceFile:
    """Replace a file's content with an upload (owners and editors), keeping its name; the
    upload's own name is ignored but its content must be of the type the file's name says.
    413 `file_too_large`, 415 `unsupported_file_type`."""
    return _out(files.replace(user, workspace_id, file_id, content=file.file))


@router.delete("/files/{file_id}", operation_id="deleteFile", status_code=204)
def delete_file(
    workspace_id: uuid.UUID, file_id: uuid.UUID, user: CurrentUser, files: FileServiceDep
) -> Response:
    """Delete a file (owners and editors), with a document's search passages, their
    embeddings and its table and column links. There is no undo."""
    files.delete(user, workspace_id, file_id)
    return Response(status_code=204)


class DocumentPassage(BaseModel):
    file_id: uuid.UUID
    document: str = Field(description="The document's name: the citation's first half.")
    section: str = Field(description="The heading (or `Part N`) the passage sits under.")
    text: str
    score: float = Field(description="Relative rank: higher is a better match.")
    source_system_id: uuid.UUID
    document_type: str | None = Field(default=None, description="`pdf`, `xlsx`, `md`...")
    language: str | None = Field(default=None, description="`ar` or `en`.")
    page: int | None = Field(default=None, description="The page of a PDF passage.")
    sheet: str | None = Field(default=None, description="The worksheet of a spreadsheet passage.")
    tags: list[str] = Field(default_factory=list, description="Labels: the document's folders.")


class DocumentSearchResults(BaseModel):
    items: list[DocumentPassage]


class ReindexStarted(BaseModel):
    job_id: uuid.UUID = Field(
        description="The `reindex_documents` job: follow it at `GET /jobs/{job_id}`."
    )
    status: str


def _passage(passage: Passage) -> DocumentPassage:
    return DocumentPassage(
        file_id=passage.file_id,
        document=passage.document,
        section=passage.section,
        text=passage.text,
        score=passage.score,
        source_system_id=passage.source_system_id,
        document_type=passage.document_type,
        language=passage.language,
        page=passage.page,
        sheet=passage.sheet,
        tags=list(passage.tags),
    )


@router.get("/documents/search", operation_id="searchDocuments")
def search_documents(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    search: DocumentSearchDep,
    q: Annotated[str, Query(max_length=500, description="What to look for.")] = "",
    system_id: Annotated[uuid.UUID | None, Query(description="Only this Source System.")] = None,
    limit: Annotated[
        int | None,
        Query(ge=1, le=50, description="Left out: the Workspace's Document AI `top_k`."),
    ] = None,
    document_type: Annotated[str | None, Query(description="Only this type, e.g. `pdf`.")] = None,
    language: Annotated[str | None, Query(description="Only `ar` or `en` passages.")] = None,
    page: Annotated[int | None, Query(ge=1, description="Only this PDF page.")] = None,
    sheet: Annotated[str | None, Query(description="Only this worksheet.")] = None,
    tag: Annotated[str | None, Query(description="Only documents with this label.")] = None,
) -> DocumentSearchResults:
    """Search the Workspace's uploaded documents (any member). Full-text search with Arabic
    normalisation, combined with vector search when the Workspace shares documents (AI privacy)
    includes documents and its internal-only setting allows the embedding provider. Each
    result is a cited passage: the document and its section."""
    filters = PassageFilters(document_type, language, page, sheet, tag)
    passages = search.search(
        user, workspace_id, q, system_id=system_id, limit=limit, filters=filters
    )
    return DocumentSearchResults(items=[_passage(p) for p in passages])


class TraceEntry(BaseModel):
    rank: int = Field(description="Position in this stage, from 1.")
    file_id: uuid.UUID
    document: str
    section: str
    text: str
    score: float = Field(
        description="This stage's own number: `ts_rank_cd` (full-text), cosine similarity "
        "(vector), fused RRF score, or the rerank model's score."
    )
    above_floor: bool | None = Field(
        default=None,
        description="Full-text and vector only: whether the score clears the relevance floor.",
    )


class RetrievalTrace(BaseModel):
    queries: list[str] = Field(description="The query as typed, then any rewrites.")
    vector_used: bool = Field(description="False when the Workspace's policy keeps vectors off.")
    reranked: bool = Field(description="Whether a rerank model reordered the fused results.")
    full_text: list[TraceEntry]
    vector: list[TraceEntry]
    fused: list[TraceEntry]
    reranked_results: list[TraceEntry]
    final: list[TraceEntry] = Field(description="What a real search returns.")


def _stage(entries: list[StageEntry]) -> list[TraceEntry]:
    return [TraceEntry(rank=i, **vars(e)) for i, e in enumerate(entries, start=1)]


@router.get("/documents/search/explain", operation_id="explainDocumentSearch")
def explain_document_search(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    search: DocumentSearchDep,
    q: Annotated[str, Query(max_length=500, description="What to look for.")] = "",
    system_id: Annotated[uuid.UUID | None, Query(description="Only this Source System.")] = None,
    limit: Annotated[int | None, Query(ge=1, le=50)] = None,
) -> RetrievalTrace:
    """The retrieval playground (any member): runs a real search with the Workspace's
    effective Document AI settings and returns each stage's ranking and scores (full-text,
    vector, fused, reranked, final). Permissions and AI privacy apply as in search."""
    t = search.explain(user, workspace_id, q, system_id=system_id, limit=limit)
    return RetrievalTrace(
        queries=t.queries,
        vector_used=t.vector_used,
        reranked=t.reranked,
        full_text=_stage(t.full_text),
        vector=_stage(t.vector),
        fused=_stage(t.fused),
        reranked_results=_stage(t.reranked_results),
        final=_stage(t.final),
    )


@router.post("/documents/reindex", operation_id="reindexDocuments", status_code=202)
def reindex_documents(
    workspace_id: uuid.UUID, user: CurrentUser, search: DocumentSearchDep
) -> ReindexStarted:
    """Index every document of the Workspace again (owners and editors), as a background
    job: run it after the embedding model or its dimension changes. While a re-index is
    queued or running, that job is returned instead of a second one."""
    job = search.start_reindex(user, workspace_id)
    return ReindexStarted(job_id=job.id, status=job.status)


class ReindexAllStarted(BaseModel):
    job_ids: list[uuid.UUID] = Field(
        description="One `reindex_documents` job per Workspace that has files."
    )


@admin_router.post("/reindex", operation_id="reindexAllDocuments", status_code=202)
def reindex_all_documents(
    _admin: InstallationAdmin, search: DocumentSearchDep
) -> ReindexAllStarted:
    """Index the documents of every Workspace again (admins only), as one background job
    per Workspace: offered after the installation's Document AI settings change."""
    return ReindexAllStarted(job_ids=[j.id for j in search.start_reindex_everywhere(_admin)])


class FileIndexStatus(BaseModel):
    file_id: uuid.UUID
    name: str
    source_kind: str = Field(
        description="Whose file area the file is in: `source_system` or `data_warehouse`."
    )
    source_name: str | None = Field(
        description="The Source System's name; null for the Data Warehouse."
    )
    index_status: str = Field(
        description="`queued`, `extracting`, `ocr`, `chunking`, `embedding`, then `indexed` "
        "or `failed`."
    )
    index_error: str | None = Field(description="Why indexing `failed`; null otherwise.")
    index_note: str | None = Field(description="Something worth knowing that did not fail it.")
    embedding_error: str | None = Field(
        description="Why some or all passages have no vector; null otherwise."
    )
    text_only: bool = Field(description="Indexed, but no passage has a vector.")
    chunk_count: int = Field(description="Passages the file is cut into.")
    embedded_count: int = Field(description="Passages that have a vector.")
    stale_count: int = Field(
        description="Embedded passages whose vector was made by a model other than the one in "
        "use: a re-index replaces them."
    )
    updated_at: datetime


class DocumentIndexStatus(BaseModel):
    items: list[FileIndexStatus]


@router.get("/documents/index-status", operation_id="getDocumentIndexStatus")
def get_document_index_status(
    workspace_id: uuid.UUID, user: CurrentUser, search: DocumentSearchDep
) -> DocumentIndexStatus:
    """Where indexing stands for each file of the Workspace (any member): status, passages,
    embedding coverage, stale vectors and the last error."""
    rows = search.index_overview(user, workspace_id)
    return DocumentIndexStatus(items=[FileIndexStatus(**vars(row)) for row in rows])


@router.post("/documents/{file_id}/reindex", operation_id="reindexDocument", status_code=202)
def reindex_document(
    workspace_id: uuid.UUID, file_id: uuid.UUID, user: CurrentUser, search: DocumentSearchDep
) -> None:
    """Index one file again (owners and editors), in the background; its status on
    `GET /documents/index-status` follows."""
    search.reindex_file(user, workspace_id, file_id)
