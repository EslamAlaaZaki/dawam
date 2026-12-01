from __future__ import annotations

import io
import logging
import re
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from dawam.modules.activity import record_activity
from dawam.modules.auth import User
from dawam.modules.sources import SourceSystemService
from dawam.modules.warehouse import DataWarehouseService
from dawam.modules.workspaces import Action, WorkspaceService
from dawam.platform.clock import Clock
from dawam.platform.errors import ApiError
from dawam.platform.pagination import (
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    decode_cursor,
    encode_cursor,
)
from dawam.platform.storage import FileStorage, new_key

from .internal.content import TEXT_TYPES, Unsupported, detect
from .search import DocumentSearchService
from .tables import PATH_MAX_LENGTH, WorkspaceFileRecord, is_text_only

logger = logging.getLogger(__name__)
WAREHOUSE_SOURCE_NAME = "Data Warehouse"
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class WorkspaceFile:
    id: uuid.UUID
    workspace_id: uuid.UUID
    owner_kind: str
    owner_id: uuid.UUID
    name: str
    kind: str
    mime: str
    size: int
    text_status: str
    index_status: str
    index_error: str | None
    index_note: str | None
    embedding_error: str | None
    updated_by: uuid.UUID | None
    updated_at: datetime

    @property
    def text_only(self) -> bool:
        """Indexed, but no passage has a vector (``embedding_error`` says why)."""
        return is_text_only(self.embedding_error)


@dataclass(frozen=True)
class WorkspaceFilePage:
    items: list[WorkspaceFile]
    next_cursor: str | None


@dataclass(frozen=True)
class TextFile:
    file: WorkspaceFile
    content: str


@dataclass(frozen=True)
class FileSource:
    """The file area a file is in: a Source System's, or the Data Warehouse's."""

    kind: str
    """``source_system`` or ``data_warehouse``."""
    id: uuid.UUID
    name: str
    """The Source System's name, or ``Data Warehouse``."""


@dataclass(frozen=True)
class FileMatch:
    """A file found across the Workspace's file areas, with its area."""

    file: WorkspaceFile
    source: FileSource
    mentionable: bool
    """It has text (extracted, or an image's stored description), so it can be mentioned
    to the assistant."""


@dataclass(frozen=True)
class MentionedFile:
    """A file mentioned to the assistant, with its stored text."""

    file: WorkspaceFile
    source: FileSource
    text: str
    """The extracted text; for an image, its stored description."""


@dataclass(frozen=True)
class _Area:
    """A file area: a Source System's or the Data Warehouse's."""

    kind: str
    owner_id: uuid.UUID
    details: dict[str, str]
    """What the activity feed records about the area."""


@dataclass(frozen=True)
class FileContent:
    name: str
    mime: str
    data: bytes


def _view(record: WorkspaceFileRecord) -> WorkspaceFile:
    return WorkspaceFile(
        id=record.id,
        workspace_id=record.workspace_id,
        owner_kind=record.owner_kind,
        owner_id=record.owner_id,
        name=record.path,
        kind=record.kind,
        mime=record.mime,
        size=record.size,
        text_status=record.text_status,
        index_status=record.index_status,
        index_error=record.index_error,
        index_note=record.index_note,
        embedding_error=record.embedding_error,
        updated_by=record.updated_by,
        updated_at=record.updated_at,
    )


def clean_file_name(filename: str) -> str:
    """The name to keep for an upload: the last path segment (browsers and scripts may
    send a whole path), without control characters. Raises 422 ``invalid_file_name``."""
    name = _CONTROL_CHARACTERS.sub("", filename.replace("\\", "/").rsplit("/", 1)[-1]).strip()
    if not name or name in (".", "..") or len(name) > PATH_MAX_LENGTH:
        raise ApiError(
            422,
            "invalid_file_name",
            f"The file needs a name of 1 to {PATH_MAX_LENGTH} characters.",
        )
    return name


def read_limited(stream: BinaryIO, max_bytes: int) -> bytes:
    """All of ``stream``, or 413 ``file_too_large`` if it is longer than ``max_bytes``."""
    data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ApiError(
            413,
            "file_too_large",
            f"The file is larger than the {max_bytes // (1024 * 1024)} MB limit.",
            {"max_bytes": max_bytes},
        )
    return data


class FileService:
    """Files in a Workspace's file areas. Every method authorizes through the workspaces
    module's policy first, so callers add no checks of their own."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        workspaces: WorkspaceService,
        systems: SourceSystemService,
        warehouses: DataWarehouseService,
        storage: FileStorage,
        search: DocumentSearchService,
        clock: Clock,
        max_upload_bytes: int,
    ) -> None:
        self._engine = engine
        self._workspaces = workspaces
        self._systems = systems
        self._warehouses = warehouses
        self._storage = storage
        self._search = search
        self._clock = clock
        self.max_upload_bytes = max_upload_bytes

    def upload(
        self,
        user: User,
        workspace_id: uuid.UUID,
        system_id: uuid.UUID,
        *,
        filename: str,
        content: BinaryIO,
    ) -> WorkspaceFile:
        """Put a file in a Source System's file area (owners and editors); its text is
        extracted and indexed for search. A file with the same name there is overwritten in place
        (spec §6.17). 404 for a system not in the Workspace, 413 ``file_too_large``,
        415 ``unsupported_file_type``, 422 ``invalid_file_name``."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        area = self._system_area(user, workspace_id, system_id)
        return self._put(user, workspace_id, area, filename=filename, content=content)

    def save_generated(
        self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID, *, name: str, data: bytes
    ) -> WorkspaceFile:
        """Save a file an exporter produced into a Source System's file area (owners and
        editors), overwriting one of the same name (spec §6.15: every export can be saved).
        The file is marked ``generated``, so it belongs to the system's Outputs."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        area = self._system_area(user, workspace_id, system_id)
        return self._put(
            user, workspace_id, area, filename=name, content=io.BytesIO(data), kind="generated"
        )

    def upload_to_warehouse(
        self, user: User, workspace_id: uuid.UUID, *, filename: str, content: BinaryIO
    ) -> WorkspaceFile:
        """Like ``upload``, into the Data Warehouse's file area (404 before set up)."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        area = self._warehouse_area(user, workspace_id)
        return self._put(user, workspace_id, area, filename=filename, content=content)

    def save_generated_to_warehouse(
        self, user: User, workspace_id: uuid.UUID, *, name: str, data: bytes
    ) -> WorkspaceFile:
        """Like ``save_generated``, into the Data Warehouse's file area (404 before set up)."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        area = self._warehouse_area(user, workspace_id)
        return self._put(
            user, workspace_id, area, filename=name, content=io.BytesIO(data), kind="generated"
        )

    def _system_area(self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID) -> _Area:
        system = self._systems.get(user, workspace_id, system_id)
        return _Area("source_system", system.id, {"system_code": system.code})

    def _warehouse_area(self, user: User, workspace_id: uuid.UUID) -> _Area:
        warehouse = self._warehouses.get(user, workspace_id)
        if warehouse is None:
            raise ApiError(404, "not_found", "The Data Warehouse is not set up yet.")
        return _Area("data_warehouse", warehouse.id, {})

    def _put(
        self,
        user: User,
        workspace_id: uuid.UUID,
        area: _Area,
        *,
        filename: str,
        content: BinaryIO,
        kind: str = "uploaded",
    ) -> WorkspaceFile:
        name = clean_file_name(filename)
        data = read_limited(content, self.max_upload_bytes)
        try:
            file_type = detect(name, data)
        except Unsupported as exc:
            raise ApiError(415, "unsupported_file_type", str(exc)) from None

        key = new_key()
        self._storage.put(key, data)
        replaced_key: str | None = None
        try:
            with Session(self._engine) as db, db.begin():
                record = db.scalars(
                    sa.select(WorkspaceFileRecord)
                    .where(
                        WorkspaceFileRecord.workspace_id == workspace_id,
                        WorkspaceFileRecord.owner_kind == area.kind,
                        WorkspaceFileRecord.owner_id == area.owner_id,
                        WorkspaceFileRecord.path == name,
                    )
                    .with_for_update()
                ).first()
                replacing = record is not None
                if record is None:
                    record = WorkspaceFileRecord(
                        id=uuid.uuid4(),
                        workspace_id=workspace_id,
                        owner_kind=area.kind,
                        owner_id=area.owner_id,
                        path=name,
                    )
                    db.add(record)
                else:
                    replaced_key = record.storage_key
                record.kind = kind
                self._store(db, record, user, file_type.mime, key, data)
                record_activity(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    verb="file.replaced" if replacing else "file.uploaded",
                    object_type="file",
                    object_id=record.id,
                    object_label=name,
                    details={**area.details, "size": len(data)},
                    at=record.updated_at,
                )
                view = _view(record)
        except IntegrityError:
            self._storage.delete(key)
            raise ApiError(
                409, "file_conflict", "Someone uploaded a file with that name at the same time."
            ) from None
        except BaseException:
            self._storage.delete(key)
            raise
        if replaced_key is not None:
            self._storage.delete(replaced_key)
        self._search.queue_index(workspace_id, view.id)
        return view

    def _store(
        self,
        db: Session,
        record: WorkspaceFileRecord,
        user: User,
        mime: str,
        key: str,
        data: bytes,
    ) -> None:
        """Keep the new bytes. Their text is extracted and indexed by the
        ``index_document`` job, so the file is ``queued`` until then."""
        record.mime = mime
        record.storage_key = key
        record.size = len(data)
        record.extracted_text = None
        record.text_status = "none"
        record.index_status = "queued"
        record.index_error = None
        record.index_note = None
        record.embedding_error = None
        record.updated_by = user.id
        record.updated_at = self._clock()
        db.flush()

    def _overwrite(
        self,
        user: User,
        workspace_id: uuid.UUID,
        file_id: uuid.UUID,
        data: bytes,
        *,
        text_only: bool,
    ) -> WorkspaceFile:
        """Overwrite an existing file's bytes in place (same id, name and area)."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        with Session(self._engine) as db:
            record = db.get(WorkspaceFileRecord, file_id)
            if record is None or record.workspace_id != workspace_id:
                raise _not_found()
            name, mime = record.path, record.mime
        if text_only and mime not in {t.mime for t in TEXT_TYPES}:
            raise _not_editable()
        try:
            file_type = detect(name, data)
        except Unsupported as exc:
            raise ApiError(415, "unsupported_file_type", str(exc)) from None
        if text_only and file_type not in TEXT_TYPES:
            raise _not_editable()

        key = new_key()
        self._storage.put(key, data)
        try:
            with Session(self._engine) as db, db.begin():
                record = db.scalars(
                    sa.select(WorkspaceFileRecord)
                    .where(WorkspaceFileRecord.id == file_id)
                    .with_for_update()
                ).first()
                if record is None:
                    raise _not_found()
                old_key = record.storage_key
                self._store(db, record, user, file_type.mime, key, data)
                record_activity(
                    db,
                    workspace_id=workspace_id,
                    actor_id=user.id,
                    verb="file.replaced",
                    object_type="file",
                    object_id=record.id,
                    object_label=name,
                    details={"size": len(data)},
                    at=record.updated_at,
                )
                view = _view(record)
        except BaseException:
            self._storage.delete(key)
            raise
        self._storage.delete(old_key)
        self._search.queue_index(workspace_id, view.id)
        return view

    def replace(
        self, user: User, workspace_id: uuid.UUID, file_id: uuid.UUID, *, content: BinaryIO
    ) -> WorkspaceFile:
        """Replace a file's content (owners and editors), keeping its name: the new bytes
        must be of the type that name says. 404, 413, 415 ``unsupported_file_type``."""
        data = read_limited(content, self.max_upload_bytes)
        return self._overwrite(user, workspace_id, file_id, data, text_only=False)

    def delete(self, user: User, workspace_id: uuid.UUID, file_id: uuid.UUID) -> None:
        """Delete a file (owners and editors): its row, and with it by foreign key a
        document's search passages, their embeddings and its table and column links; then
        its stored bytes once that has committed. A queued index job for it finds nothing
        and stops. 404 for a file not in the Workspace."""
        self._workspaces.authorize(user, Action.UPLOAD_FILE, workspace_id)
        with Session(self._engine) as db, db.begin():
            record = db.scalars(
                sa.select(WorkspaceFileRecord)
                .where(
                    WorkspaceFileRecord.id == file_id,
                    WorkspaceFileRecord.workspace_id == workspace_id,
                )
                .with_for_update()
            ).first()
            if record is None:
                raise _not_found()
            key, name = record.storage_key, record.path
            record_activity(
                db,
                workspace_id=workspace_id,
                actor_id=user.id,
                verb="file.deleted",
                object_type="file",
                object_id=record.id,
                object_label=name,
                details={},
                at=self._clock(),
            )
            db.execute(sa.delete(WorkspaceFileRecord).where(WorkspaceFileRecord.id == file_id))
        self._storage.delete(key)

    def read_text(self, user: User, workspace_id: uuid.UUID, file_id: uuid.UUID) -> TextFile:
        """A text file's content for the browser editor (any member). 415
        ``not_editable`` for a binary file."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            record = db.get(WorkspaceFileRecord, file_id)
            if record is None or record.workspace_id != workspace_id:
                raise _not_found()
            view, key = _view(record), record.storage_key
        if view.mime not in {t.mime for t in TEXT_TYPES}:
            raise _not_editable()
        try:
            data = self._storage.get(key)
        except KeyError:
            raise _not_found() from None
        return TextFile(file=view, content=data.decode("utf-8-sig", errors="replace"))

    def write_text(
        self, user: User, workspace_id: uuid.UUID, file_id: uuid.UUID, *, content: str
    ) -> WorkspaceFile:
        """Save edited text over a text file, in place (owners and editors, no history).
        413 ``file_too_large``, 415 ``not_editable`` for a binary file."""
        data = read_limited(io.BytesIO(content.encode()), self.max_upload_bytes)
        return self._overwrite(user, workspace_id, file_id, data, text_only=True)

    def zip_system_area(
        self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID
    ) -> FileContent:
        """Every file of a Source System's file area as one zip (any member)."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        system = self._systems.get(user, workspace_id, system_id)
        area = self._system_area(user, workspace_id, system_id)
        return self._zip(workspace_id, area, f"{system.code}-files.zip")

    def zip_warehouse_area(self, user: User, workspace_id: uuid.UUID) -> FileContent:
        """Every file of the Data Warehouse's file area as one zip (any member)."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        area = self._warehouse_area(user, workspace_id)
        return self._zip(workspace_id, area, "data-warehouse-files.zip")

    def _zip(self, workspace_id: uuid.UUID, area: _Area, name: str) -> FileContent:
        with Session(self._engine) as db:
            rows = [
                (r.path, r.storage_key)
                for r in db.scalars(
                    sa.select(WorkspaceFileRecord)
                    .where(
                        WorkspaceFileRecord.workspace_id == workspace_id,
                        WorkspaceFileRecord.owner_kind == area.kind,
                        WorkspaceFileRecord.owner_id == area.owner_id,
                    )
                    .order_by(WorkspaceFileRecord.path)
                )
            ]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for path, key in rows:
                try:
                    archive.writestr(path, self._storage.get(key))
                except KeyError:
                    continue
        return FileContent(name=name, mime="application/zip", data=buffer.getvalue())

    def list_for_system(
        self,
        user: User,
        workspace_id: uuid.UUID,
        system_id: uuid.UUID,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> WorkspaceFilePage:
        """The files of a Source System's file area, any member, ordered by name."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        area = self._system_area(user, workspace_id, system_id)
        return self._list(workspace_id, area, limit, cursor)

    def find_in_system(
        self, user: User, workspace_id: uuid.UUID, system_id: uuid.UUID, name: str
    ) -> WorkspaceFile | None:
        """The file a Source System's file area would store under ``name`` (cleaned as an
        upload's name is), or ``None``; any member."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        area = self._system_area(user, workspace_id, system_id)
        return self._find(workspace_id, area, name)

    def _find(self, workspace_id: uuid.UUID, area: _Area, name: str) -> WorkspaceFile | None:
        with Session(self._engine) as db:
            record = db.scalars(
                sa.select(WorkspaceFileRecord).where(
                    WorkspaceFileRecord.workspace_id == workspace_id,
                    WorkspaceFileRecord.owner_kind == area.kind,
                    WorkspaceFileRecord.owner_id == area.owner_id,
                    WorkspaceFileRecord.path == clean_file_name(name),
                )
            ).first()
            return None if record is None else _view(record)

    def find_in_warehouse(
        self, user: User, workspace_id: uuid.UUID, name: str
    ) -> WorkspaceFile | None:
        """Like ``find_in_system``, in the Data Warehouse's file area."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        area = self._warehouse_area(user, workspace_id)
        return self._find(workspace_id, area, name)

    def list_for_warehouse(
        self,
        user: User,
        workspace_id: uuid.UUID,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> WorkspaceFilePage:
        """The files of the Data Warehouse's file area, any member, ordered by name."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        area = self._warehouse_area(user, workspace_id)
        return self._list(workspace_id, area, limit, cursor)

    def _list(
        self, workspace_id: uuid.UUID, area: _Area, limit: int, cursor: str | None
    ) -> WorkspaceFilePage:
        query = (
            sa.select(WorkspaceFileRecord)
            .where(
                WorkspaceFileRecord.workspace_id == workspace_id,
                WorkspaceFileRecord.owner_kind == area.kind,
                WorkspaceFileRecord.owner_id == area.owner_id,
            )
            .order_by(WorkspaceFileRecord.path)
            .limit(limit + 1)
        )
        if cursor is not None:
            (after,) = decode_cursor(cursor, 1)
            query = query.where(WorkspaceFileRecord.path > after)
        with Session(self._engine) as db:
            records = list(db.scalars(query))
        next_cursor = encode_cursor(records[limit - 1].path) if len(records) > limit else None
        return WorkspaceFilePage(items=[_view(r) for r in records[:limit]], next_cursor=next_cursor)

    # -- across the file areas ---------------------------------------------------------

    def _sources(self, user: User, workspace_id: uuid.UUID) -> dict[uuid.UUID, FileSource]:
        """The Workspace's file areas by owner id: its present Source Systems (a soft-deleted
        one's files stay hidden) and the Data Warehouse once set up."""
        sources: dict[uuid.UUID, FileSource] = {}
        cursor = None
        while True:
            page = self._systems.list(user, workspace_id, limit=MAX_PAGE_SIZE, cursor=cursor)
            for system in page.items:
                sources[system.id] = FileSource("source_system", system.id, system.name)
            cursor = page.next_cursor
            if cursor is None:
                break
        warehouse = self._warehouses.get(user, workspace_id)
        if warehouse is not None:
            sources[warehouse.id] = FileSource(
                "data_warehouse", warehouse.id, WAREHOUSE_SOURCE_NAME
            )
        return sources

    @staticmethod
    def _in_areas(
        workspace_id: uuid.UUID, sources: dict[uuid.UUID, FileSource]
    ) -> sa.Select[tuple[WorkspaceFileRecord, bool]]:
        """The Workspace's files in ``sources``, each with whether it has text (the text
        itself is not loaded)."""
        return (
            sa.select(WorkspaceFileRecord, WorkspaceFileRecord.extracted_text.is_not(None))
            .options(defer(WorkspaceFileRecord.extracted_text))
            .where(
                WorkspaceFileRecord.workspace_id == workspace_id,
                WorkspaceFileRecord.owner_id.in_(list(sources)),
            )
        )

    def find(
        self, user: User, workspace_id: uuid.UUID, query: str = "", *, limit: int = 20
    ) -> list[FileMatch]:
        """The files of every file area whose path contains ``query`` (any case), by path;
        any member. Each says whether it can be mentioned to the assistant."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        sources = self._sources(user, workspace_id)
        if not sources:
            return []
        statement = self._in_areas(workspace_id, sources)
        needle = query.strip()
        if needle:
            escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            statement = statement.where(WorkspaceFileRecord.path.ilike(f"%{escaped}%", escape="\\"))
        statement = statement.order_by(WorkspaceFileRecord.path, WorkspaceFileRecord.id).limit(
            limit
        )
        with Session(self._engine) as db:
            rows = db.execute(statement).all()
            return [FileMatch(_view(r), sources[r.owner_id], bool(has)) for r, has in rows]

    def found_by_id(
        self, user: User, workspace_id: uuid.UUID, file_ids: list[uuid.UUID]
    ) -> dict[uuid.UUID, FileMatch]:
        """Those of ``file_ids`` that are still files of the Workspace (in an area that is
        not hidden), any member; a missing id is simply left out."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        if not file_ids:
            return {}
        sources = self._sources(user, workspace_id)
        if not sources:
            return {}
        statement = self._in_areas(workspace_id, sources).where(
            WorkspaceFileRecord.id.in_(file_ids)
        )
        with Session(self._engine) as db:
            return {
                r.id: FileMatch(_view(r), sources[r.owner_id], bool(has))
                for r, has in db.execute(statement).all()
            }

    def mentioned(
        self,
        user: User,
        workspace_id: uuid.UUID,
        file_ids: list[uuid.UUID],
        *,
        skip_unavailable: bool = False,
    ) -> list[MentionedFile]:
        """The files a member mentions to the assistant, with their stored text, in the order
        given (any member). 404 ``not_found`` for a file not in the Workspace, 422
        ``file_has_no_text`` for one without text (not indexed yet, a scan without text, an
        image without a description). With ``skip_unavailable`` (files mentioned earlier)
        such files are left out instead."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        if not file_ids:
            return []
        sources = self._sources(user, workspace_id)
        with Session(self._engine) as db:
            records = {
                r.id: r
                for r in db.scalars(
                    sa.select(WorkspaceFileRecord).where(
                        WorkspaceFileRecord.workspace_id == workspace_id,
                        WorkspaceFileRecord.id.in_(file_ids),
                    )
                )
                if r.owner_id in sources
            }
            found: list[MentionedFile] = []
            for file_id in file_ids:
                record = records.get(file_id)
                if skip_unavailable and (record is None or record.extracted_text is None):
                    continue
                if record is None:
                    raise _not_found()
                if record.extracted_text is None:
                    raise ApiError(
                        422,
                        "file_has_no_text",
                        f"{record.path} has no text to send to the assistant yet.",
                        {"file_id": str(file_id)},
                    )
                found.append(
                    MentionedFile(_view(record), sources[record.owner_id], record.extracted_text)
                )
            return found

    def download(self, user: User, workspace_id: uuid.UUID, file_id: uuid.UUID) -> FileContent:
        """A file's bytes, any member. A file of another Workspace is as missing as one
        that does not exist: 404 ``not_found``."""
        self._workspaces.authorize(user, Action.VIEW_WORKSPACE, workspace_id)
        with Session(self._engine) as db:
            record = db.get(WorkspaceFileRecord, file_id)
            if record is None or record.workspace_id != workspace_id:
                raise _not_found()
            name, mime, key = record.path, record.mime, record.storage_key
        try:
            data = self._storage.get(key)
        except KeyError:
            raise _not_found() from None
        return FileContent(name=name, mime=mime, data=data)


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "File not found.")


def _not_editable() -> ApiError:
    return ApiError(
        415, "not_editable", "Only Markdown, SQL, YAML, CSV, JSON and text files can be edited."
    )
