"""Machinery of the permission suite (``test_permission_matrix.py``); the rows live there.

A ``Row`` is one endpoint (method + route path, exactly as FastAPI registered it)
and the outcome every role must get, written from the spec's permission matrix
(§4.3), never from the code's policy. Outcomes are status classes: ``ALLOWED`` (any
2xx) or a denial (401, 403, 404).

To build expectations, use the helper that matches the endpoint:

- ``public()``: everyone, signed in or not;
- ``signed_in()``: every signed-in user (anonymous gets 401);
- ``admin_only()``: system administration; admins only (other users get 403);
- ``workspace(admin=, owner=, editor=, viewer=)``: a Workspace's content, with the
  four columns of the §4.3 matrix row copied as they are. Anonymous gets 401; a
  non-member user, and a non-member admin where the matrix says ❌, get 404 (the
  Workspace's existence is not leaked); a member whose role is ❌ gets 403.

Path parameters are filled by ``PATH_PARAMS`` (name -> function of ``RoleClients``),
which may create what the parameter points at. A ticket whose routes take a new
parameter (e.g. ``{system_id}``) adds a provider there.
"""

from __future__ import annotations

import re
import string
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session
from starlette.routing import BaseRoute, Route

from dawam.modules.auth import AuthService, Invitations
from dawam.modules.files import FileService
from dawam.modules.jobs import InlineJobRunner, JobPausedError, JobService, QueuedJobRunner
from dawam.modules.kpis import KpiService, KpiSuggestion
from dawam.modules.llm import FakeAdapter
from dawam.modules.mail import MailService
from dawam.modules.sources import EXTRACT_JOB, SnapshotService, SourceSystemService
from dawam.modules.sources.internal.connector import ColumnInfo, SourceCatalog, TableInfo
from dawam.modules.warehouse import DataWarehouseService
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.email import EmailMessage, OneTimeLink
from tests.roles import PASSWORD, ROLES, Role, RoleClients

try:
    from fastapi.routing import iter_route_contexts
except ImportError:  # FastAPI before lazily included routers, whose app.routes is flat

    def iter_route_contexts(routes: Any) -> Any:  # type: ignore[no-redef]
        return iter(routes)


class Outcome(Enum):
    ALLOWED = "allowed (2xx)"
    UNAUTHENTICATED = "401"
    FORBIDDEN = "403"
    NOT_FOUND = "404"


ALLOWED = Outcome.ALLOWED
UNAUTHENTICATED = Outcome.UNAUTHENTICATED
FORBIDDEN = Outcome.FORBIDDEN
NOT_FOUND = Outcome.NOT_FOUND

Expectations = Mapping[Role, Outcome]


def outcome_of(status_code: int) -> Outcome | None:
    """The outcome a status code stands for; ``None`` for anything else (e.g. 422)."""
    if 200 <= status_code < 300:
        return ALLOWED
    return {401: UNAUTHENTICATED, 403: FORBIDDEN, 404: NOT_FOUND}.get(status_code)


def public() -> Expectations:
    return dict.fromkeys(ROLES, ALLOWED)


def signed_in() -> Expectations:
    return {**dict.fromkeys(ROLES, ALLOWED), "anonymous": UNAUTHENTICATED}


def admin_only() -> Expectations:
    """System administration (§4.1): admins only, member of any Workspace or not."""
    return {
        **dict.fromkeys(ROLES, FORBIDDEN),
        "anonymous": UNAUTHENTICATED,
        "admin": ALLOWED,
    }


def workspace(*, admin: bool, owner: bool, editor: bool, viewer: bool) -> Expectations:
    """One row of the §4.3 matrix: ``admin`` is its "Admin (non-member)" column."""
    return {
        "anonymous": UNAUTHENTICATED,
        "non_member": NOT_FOUND,
        "viewer": ALLOWED if viewer else FORBIDDEN,
        "editor": ALLOWED if editor else FORBIDDEN,
        "owner": ALLOWED if owner else FORBIDDEN,
        "admin": ALLOWED if admin else NOT_FOUND,
    }


Body = Callable[[RoleClients], Any]


@dataclass(frozen=True)
class Row:
    method: str
    path: str
    """The route path as registered, e.g. ``/api/v1/workspaces/{workspace_id}``."""
    matrix: str
    """What it checks: the §4.3 matrix action, or why the endpoint is public."""
    expect: Expectations
    json: Body | None = field(default=None, kw_only=True)
    """A request body that would succeed for an allowed role."""
    files: Body | None = field(default=None, kw_only=True)
    """Multipart form files (``{"file": (name, bytes, type)}``) for an upload route."""
    query: Mapping[str, str] | Callable[[RoleClients], Mapping[str, str]] | None = field(
        default=None, kw_only=True
    )
    """Query parameters a route requires (or a function of the clients that makes them)."""
    setup: Callable[[RoleClients], object] | None = field(default=None, kw_only=True)
    """Run before the request, for state an allowed role needs to succeed (e.g. a
    second owner, so the owner may leave)."""

    path_params: Mapping[str, Callable[[RoleClients], object]] = field(
        default_factory=dict, kw_only=True
    )
    """Providers for this row's path parameters that replace the shared ``PATH_PARAMS``
    (e.g. a Workspace the row needs in a particular state)."""

    @property
    def key(self) -> tuple[str, str]:
        return (self.method, self.path)

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


def credentials_of(role: Role) -> Body:
    """A sign-in body for ``role``'s user."""
    return lambda roles: {"email": roles.user(role).email, "password": PASSWORD}


def undelivered_link_id(roles: RoleClients) -> uuid.UUID:
    """A link kept for admins (SMTP is off in the suite), made through the mail module."""
    app = roles.app
    mail = MailService(
        app.state.engine,
        app.state.settings,
        sender=app.state.services.email,
        clock=app.state.services.clock,
    )
    now = app.state.services.clock()
    mail.send(
        EmailMessage(to="someone@example.com", subject="Join", body="..."),
        link=OneTimeLink(url="http://x/l", purpose="invitation", expires_at=now + timedelta(1)),
    )
    return mail.undelivered_links()[0].id


def invitation_id(roles: RoleClients) -> uuid.UUID:
    """A pending invitation, made through the auth module (its link is kept for admins)."""
    state = roles.app.state
    invitations = Invitations(
        state.engine, state.settings, mailer=state.mailer, clock=state.services.clock
    )
    return invitations.invite("invitee@example.com", actor_id=roles.user("admin").id).invitation.id


COLLEAGUE_EMAIL = "colleague@example.com"


def colleague_id(roles: RoleClients) -> uuid.UUID:
    """A viewer of the Workspace who is none of the roles, for members to act on; the
    owner adds them through the API."""
    state = roles.app.state
    auth = AuthService(state.engine, state.settings, clock=state.services.clock)
    colleague = auth.find_user_by_email(COLLEAGUE_EMAIL)
    if colleague is None:
        colleague = auth.create_user(
            email=COLLEAGUE_EMAIL, password=PASSWORD, display_name="Colleague", system_role="user"
        )
        response = roles.client("owner").post(
            f"/api/v1/workspaces/{roles.workspace_id}/members",
            json={"email": COLLEAGUE_EMAIL, "role": "viewer"},
        )
        assert response.status_code == 201, response.text
    return colleague.id


def system_id(roles: RoleClients) -> uuid.UUID:
    """A Source System of the Workspace (the owner adds it through the API once)."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/systems"
    listed = owner.get(path).json()["items"]
    if listed:
        return uuid.UUID(listed[0]["id"])
    response = owner.post(path, json={"name": "Core Banking", "code": "cbs"})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def kpi_id(roles: RoleClients) -> uuid.UUID:
    """A KPI of the Workspace (the owner adds it through the API once), or the suggested one
    ``suggested_kpi`` made, which sorts first."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/kpis"
    listed = owner.get(path, params={"review": "all"}).json()["items"]
    if listed:
        return uuid.UUID(listed[0]["id"])
    response = owner.post(path, json={"name": "Customer count"})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def comment_id(roles: RoleClients) -> uuid.UUID:
    """A thread's first comment (the owner adds it through the API once)."""
    owner = roles.client("owner")
    response = owner.post(
        f"/api/v1/workspaces/{roles.workspace_id}/comments",
        json={"object_type": "kpi", "object_id": str(kpi_id(roles)), "body": "Net of fees?"},
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def file_id(roles: RoleClients) -> uuid.UUID:
    """A document in the Source System's file area (the owner uploads it once)."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}/files"
    listed = owner.get(path).json()["items"]
    if listed:
        return uuid.UUID(listed[0]["id"])
    response = owner.post(path, files={"file": ("sad.md", b"# SAD", "text/markdown")})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def deletable_file_id(roles: RoleClients) -> uuid.UUID:
    """A file in the Source System's file area (a fresh one per request, so deleting it in
    one request does not affect the next)."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}/files"
    name = f"gone-{uuid.uuid4().hex[:8]}.md"
    response = owner.post(path, files={"file": (name, b"# Gone", "text/markdown")})
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def file_suggestion_id(roles: RoleClients) -> uuid.UUID:
    """A pending suggested file in the Source System's file area (a fresh one per request,
    so accepting or rejecting it in one request does not affect the next)."""
    state = roles.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    files = FileService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(state.engine, workspaces=workspaces, clock=clock),
        warehouses=DataWarehouseService(state.engine, workspaces=workspaces, clock=clock),
        storage=state.storage,
        search=state.document_search,
        clock=clock,
        max_upload_bytes=state.settings.upload_max_bytes,
    )
    suggestion = files.suggest(
        roles.user("owner"),
        roles.workspace_id,
        system_id(roles),
        name=f"suggested-{uuid.uuid4().hex[:8]}.md",
        data=b"# Suggested",
        origin="chat",
        conversation_id=None,
    )
    return suggestion.id


def source_link_id(roles: RoleClients) -> uuid.UUID:
    """A link of the Source System (a fresh one per request, so deleting it in one
    request does not affect the next)."""
    response = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}/links",
        json={"kind": "jira", "title": "CBS-1", "url": "https://jira.example.com/browse/CBS-1"},
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def source_table_id(roles: RoleClients) -> uuid.UUID:
    """A table of the Source System's Snapshot (the stand-in source's one table)."""
    snapshot = snapshot_id(roles)
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    content = roles.client("owner").get(f"{system}/snapshots/{snapshot}").json()
    return uuid.UUID(content["tables"][0]["id"])


def linked_file_id(roles: RoleClients) -> uuid.UUID:
    """A document already linked to the Source System's table (set up through the API
    once), so unlinking it succeeds for an allowed role."""
    owner = roles.client("owner")
    file = file_id(roles)
    table = source_table_id(roles)
    response = owner.post(
        f"/api/v1/workspaces/{roles.workspace_id}/files/{file}/object-links",
        json={"object_type": "table", "object_id": str(table)},
    )
    assert response.status_code in (200, 201), response.text
    return file


def job_id(roles: RoleClients) -> uuid.UUID:
    """A queued job the Workspace's owner started, made through the jobs module (a fresh
    one per request, so cancelling it in one request does not affect the next)."""
    state = roles.app.state
    runner = QueuedJobRunner()
    runner.register("noop", lambda params, ctx: None)
    jobs = JobService(state.engine, runner=runner, clock=state.services.clock)
    return jobs.submit(
        roles.workspace_id,
        "noop",
        {},
        title="Permission matrix job",
        created_by=roles.user("owner").id,
    ).id


def paused_job_id(roles: RoleClients) -> uuid.UUID:
    """A job the Workspace's owner started that is waiting for their answer (a fresh one
    per request, so answering it in one request does not affect the next)."""

    def ask(params, ctx):
        raise JobPausedError("Which one?")

    state = roles.app.state
    runner = QueuedJobRunner()
    runner.register("ask", ask)
    jobs = JobService(state.engine, runner=runner, clock=state.services.clock)
    job = jobs.submit(
        roles.workspace_id,
        "ask",
        {},
        title="Permission matrix paused job",
        created_by=roles.user("owner").id,
    )
    claimed = jobs.claim_next()
    assert claimed is not None and claimed.id == job.id
    jobs.execute(claimed)
    return job.id


def provider_id(roles: RoleClients) -> uuid.UUID:
    """An LLM provider the admin registers through the API (a fresh one per request, so
    deleting it in one request does not affect the next)."""
    response = roles.client("admin").post(
        "/api/v1/admin/llm/providers",
        json={
            "name": f"Provider {uuid.uuid4()}",
            "base_url": "http://llm.test/v1",
            "internal": True,
        },
    )
    assert response.status_code == 201, response.text
    return uuid.UUID(response.json()["id"])


def model_id(roles: RoleClients) -> uuid.UUID:
    """A model of a fresh LLM provider, registered through the API."""
    admin = roles.client("admin")
    response = admin.post(
        f"/api/v1/admin/llm/providers/{provider_id(roles)}/models",
        json={"name": "qwen3", "roles": ["agent"]},
    )
    assert response.status_code == 201, response.text
    model = response.json()["id"]
    return uuid.UUID(model)


def tested_model_id(roles: RoleClients) -> uuid.UUID:
    """A model that passed "Test connection" (against the scripted fake)."""
    use_fake_llm(roles)
    model = model_id(roles)
    response = roles.client("admin").post(f"/api/v1/admin/llm/models/{model}/test")
    assert response.json()["test_ok"] is True, response.text
    return model


def use_fake_llm(roles: RoleClients) -> None:
    """Answer every LLM request with the scripted fake, so "Test connection" needs no server."""
    fake = FakeAdapter()
    roles.app.state.services.llm_adapters = lambda kind, config: fake


class _OneTableSource:
    """A stand-in source database with one table, for ``snapshot_id``; its ``national_id``
    column gets a PII finding."""

    def extract(self) -> SourceCatalog:
        column = ColumnInfo("id", 1, "integer", False, True, None, None)
        national = ColumnInfo("national_id", 2, "text", True, False, None, None)
        table = TableInfo("public", "accounts", "table", 1, None, None, (column, national))
        return SourceCatalog(tables=(table,), routines=(), schemas=("public",))


def snapshot_id(roles: RoleClients) -> uuid.UUID:
    """A Snapshot of the Source System: the owner gives it a Connection through the API,
    then an extraction runs (through the sources module) against a stand-in source."""
    owner = roles.client("owner")
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    listed = owner.get(f"{system}/snapshots").json()["items"]
    if listed:
        return uuid.UUID(listed[0]["id"])
    response = owner.put(
        f"{system}/connection",
        json={
            "host": "127.0.0.1",
            "port": 1,
            "database": "source",
            "username": "reader",
            "allowed_schemas": ["public"],
        },
    )
    assert response.status_code in (200, 201), response.text
    state = roles.app.state
    clock = state.services.clock
    runner = InlineJobRunner()
    snapshots = SnapshotService(
        state.engine,
        workspaces=WorkspaceService(state.engine, clock=clock),
        jobs=runner,
        encryption_key=state.settings.encryption_key.get_secret_value(),
        clock=clock,
        connectors=lambda engine, params: _OneTableSource(),  # type: ignore[arg-type,return-value]
    )
    runner.register(EXTRACT_JOB, snapshots.run_extraction)
    snapshots.start_extraction(roles.user("owner"), roles.workspace_id, system_id(roles))
    [snapshot] = snapshots.list(roles.user("owner"), roles.workspace_id, system_id(roles))
    return snapshot.id


def table_id(roles: RoleClients) -> str:
    """The extracted stand-in table's Source Object id."""
    snapshot_id(roles)
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    return roles.client("owner").get(f"{system}/schema").json()["tables"][0]["id"]


def column_id(roles: RoleClients) -> str:
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    return roles.client("owner").get(f"{system}/schema").json()["tables"][0]["columns"][0]["id"]


_RENAME_TARGETS: dict[str, str] = {}
"""The New column row each Removed column row of ``source_change_rename`` pairs with."""


def source_change_id(roles: RoleClients, **values: object) -> str:
    """A Source changes row waiting, written straight into its table (fresh per request,
    since deciding it takes it away): by default a New table row for a source table that is
    gone again, so accepting it adds nothing."""
    ensure_data_warehouse(roles)
    change = uuid.uuid4()
    row = {
        "kind": "new_table",
        "source_table_id": uuid.uuid4(),
        "source_column_id": None,
        "object_label": "stg_cbs_dbo_gone",
    } | values
    with roles.app.state.engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO staging_source_changes (id, data_warehouse_id, source_system_id,"
                " snapshot_id, snapshot_taken_at, kind, status, source_table_id,"
                " source_column_id, object_label, created_at) SELECT :id, d.id, :system,"
                " :snapshot, now(), :kind, 'waiting', :table, :column, :label, now()"
                " FROM data_warehouses d WHERE d.workspace_id = :workspace"
            ),
            {
                "id": change,
                "system": values.get("source_system_id", uuid.uuid4()),
                "snapshot": uuid.uuid4(),
                "kind": row["kind"],
                "table": row["source_table_id"],
                "column": row["source_column_id"],
                "label": row["object_label"],
                "workspace": roles.workspace_id,
            },
        )
    return str(change)


def source_change_rename(roles: RoleClients) -> str:
    """A Removed column row and a New column row of the stand-in table (a fresh rename pair
    each request), so marking them as a rename succeeds; returns the Removed one."""
    _, removed, added = rename_pair(roles)
    pair = {"source_system_id": system_id(roles), "source_table_id": uuid.UUID(table_id(roles))}
    removed_row = source_change_id(
        roles, kind="removed_column", source_column_id=removed, object_label="t.old", **pair
    )
    _RENAME_TARGETS[removed_row] = source_change_id(
        roles, kind="new_column", source_column_id=added, object_label="t.new", **pair
    )
    return removed_row


def source_change_rename_body(roles: RoleClients) -> dict[str, str]:
    """The New column row the last ``source_change_rename`` made."""
    return {"new_change_id": list(_RENAME_TARGETS.values())[-1]}


def ensure_data_warehouse(roles: RoleClients) -> None:
    """Sets the Data Warehouse up through the API unless it already is."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"
    if not owner.get(path).json()["set_up"]:
        response = owner.post(path, json={"target_platform": "postgresql"})
        assert response.status_code == 201, response.text


def mapping_draft_ready(roles: RoleClients) -> None:
    """An agent model and a Core table to map, so a mapping draft run may start."""
    agent_model(roles)
    dw_table_id(roles)


def agent_model(roles: RoleClients) -> None:
    """A set-up Data Warehouse and a Workspace agent model answered by the fake provider, so a
    DW generation run may start."""
    from tests.llm.test_roles_budgets import register, use_models

    use_fake_llm(roles)
    ensure_data_warehouse(roles)
    agent = register(roles.client("admin"), f"agent-{uuid.uuid4().hex[:6]}")
    response = use_models(roles.client("owner"), roles.workspace_id, agent)
    assert response.status_code == 200, response.text


def dw_suggestion_id(roles: RoleClients) -> uuid.UUID:
    """A pending DW suggestion (a description change of the Core fact), fresh per request so
    accepting or rejecting it in one request does not affect the next."""
    from dawam.modules.warehouse.tables import (
        DataWarehouseRecord,
        DwSuggestionRecord,
        DwTableRecord,
    )

    table = uuid.UUID(dw_table_id(roles))
    with Session(roles.app.state.engine) as db, db.begin():
        record = db.get(DwTableRecord, table)
        assert record is not None
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        ).one()
        suggestion = DwSuggestionRecord(
            id=uuid.uuid4(),
            data_warehouse_id=warehouse.id,
            layer="core",
            kind="change",
            position=0,
            table_id=table,
            table_name=record.name,
            object_type="dw_table",
            operation="update",
            object_id=table,
            payload={"description": "Sales facts", "provenance": "generation"},
            base_values={"description": record.description},
            depends_on=[],
            created_at=datetime.now(UTC),
        )
        db.add(suggestion)
        return suggestion.id


def mapping_suggestion_id(roles: RoleClients) -> uuid.UUID:
    """A waiting mapping suggestion (an empty table rule for the Core fact, so accepting it
    changes nothing), fresh per request so one request does not affect the next."""
    from dawam.modules.warehouse.tables import (
        DataWarehouseRecord,
        DwTableRecord,
        MappingSuggestionRecord,
    )

    table = uuid.UUID(dw_table_id(roles))
    with Session(roles.app.state.engine) as db, db.begin():
        record = db.get(DwTableRecord, table)
        assert record is not None
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        ).one()
        suggestion = MappingSuggestionRecord(
            id=uuid.uuid4(),
            data_warehouse_id=warehouse.id,
            layer="core",
            kind="rule",
            position=0,
            table_id=table,
            table_name=record.name,
            payload={"integration_rule": None, "match_keys": []},
            base_values={"integration_rule": None, "match_keys": []},
            depends_on=[],
            created_at=datetime.now(UTC),
        )
        db.add(suggestion)
        return suggestion.id


def dw_table_id(roles: RoleClients) -> str:
    """A fact in the Core model (the owner adds it once, after setting the warehouse up)."""
    ensure_data_warehouse(roles)
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables"
    listed = owner.get(path, params={"layer": "core"}).json()["items"]
    if listed:
        return listed[0]["id"]
    response = owner.post(
        path,
        json={
            "layer": "core",
            "name": "fact_sales",
            "kind": "fact",
            "grain": "One row per order line",
            "fact_type": "transactional",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def dw_model_table(roles: RoleClients) -> str:
    """A Core table as ``core.table`` (``dw_table_id`` adds one unless there is one), for a
    cross-system AI KPI suggestion to be based on."""
    dw_table_id(roles)
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables"
    listed = roles.client("owner").get(path, params={"layer": "core"}).json()["items"]
    return f"core.{listed[0]['name']}"


def dw_model_column(roles: RoleClients) -> str:
    """That fact's measure as ``core.table.column``, for a cross-system AI KPI suggestion's
    formula to read."""
    column = dw_column_id(roles)
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables/{dw_table_id(roles)}"
    found = roles.client("owner").get(path).json()
    name = next(c["name"] for c in found["columns"] if c["id"] == column)
    return f"core.{found['name']}.{name}"


def dw_column_id(roles: RoleClients) -> str:
    """A measure of that fact."""
    table = dw_table_id(roles)
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables/{table}"
    # Not one of DAWAM's audit columns, which nobody edits, deletes or maps per branch.
    columns = [c for c in owner.get(path).json()["columns"] if not c["is_system"]]
    if columns:
        return columns[0]["id"]
    response = owner.post(
        f"{path}/columns",
        json={"name": "amount", "data_type": {"type": "integer"}, "role": "measure"},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def dw_index_id(roles: RoleClients) -> str:
    """An index of that fact on that measure (added again after a delete)."""
    table = dw_table_id(roles)
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables/{table}"
    column = dw_column_id(roles)
    owner = roles.client("owner")
    indexes = owner.get(path).json()["indexes"]
    if indexes:
        return indexes[0]["id"]
    response = owner.post(f"{path}/indexes", json={"columns": [column]})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def no_dw_index(roles: RoleClients) -> None:
    """No index yet, so adding one on the fact's measure succeeds."""
    dw_table_id(roles)
    with roles.app.state.engine.begin() as connection:
        connection.execute(sa.text("delete from dw_indexes"))


def staging_table_name(roles: RoleClients) -> str:
    """A Staging Table for a Core branch to read (inserted directly: only source analysis
    makes them)."""
    table = dw_table_id(roles)
    now = datetime.now(UTC)
    with roles.app.state.engine.begin() as connection:
        if not connection.execute(
            sa.text("select 1 from dw_tables where layer = 'staging' and name = 'stg_crm'")
        ).first():
            connection.execute(
                sa.text(
                    "insert into dw_tables (id, data_warehouse_id, layer, name, kind,"
                    " is_aggregate, is_conformed, description, created_at, updated_at, version)"
                    " select :id, data_warehouse_id, 'staging', 'stg_crm', 'staging', false,"
                    " false, '', :now, :now, 1 from dw_tables where id = :t"
                ),
                {"id": uuid.uuid4(), "t": table, "now": now},
            )
    return "stg_crm"


def branch_id(roles: RoleClients) -> str:
    """A branch of that fact's mapping, inserted directly."""
    table = dw_table_id(roles)
    staging_table_name(roles)
    with roles.app.state.engine.begin() as connection:
        found = connection.execute(
            sa.text(
                "select b.id from mapping_branches b join table_mappings m on m.id = "
                "b.table_mapping_id where m.dw_table_id = :t"
            ),
            {"t": table},
        ).first()
        if found:
            return str(found[0])
        mapping_id, new_id, now = uuid.uuid4(), uuid.uuid4(), datetime.now(UTC)
        connection.execute(
            sa.text(
                "insert into table_mappings (id, dw_table_id, match_keys, notes, created_at,"
                " updated_at, version) values (:m, :t, '[]', '', :now, :now, 0)"
            ),
            {"m": mapping_id, "t": table, "now": now},
        )
        connection.execute(
            sa.text(
                "insert into mapping_branches (id, table_mapping_id, ordinal, name,"
                " driving_input, joins, filters, created_at, updated_at, version) values"
                " (:b, :m, 1, 'CRM', 'stg_crm', '', '', :now, :now, 1)"
            ),
            {"b": new_id, "m": mapping_id, "now": now},
        )
    return str(new_id)


def pii_finding_id(roles: RoleClients) -> str:
    """The name-rule finding on the stand-in table's ``national_id`` column."""
    snapshot_id(roles)
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    return roles.client("owner").get(f"{system}/pii-findings").json()["items"][0]["id"]


def pii_column_id(roles: RoleClients, state: str = "suggested") -> str:
    """The stand-in table's ``national_id`` column, its PII review reset to ``state``:
    ``suggested`` or ``rejected`` (its findings), or ``accepted`` (flagged sensitive too),
    so every allowed role's decision succeeds."""
    finding = pii_finding_id(roles)
    sensitive = state == "accepted"
    with roles.app.state.engine.begin() as connection:
        column = connection.execute(
            sa.text("select src_column_id from pii_findings where id = :f"), {"f": finding}
        ).scalar_one()
        connection.execute(
            sa.text(
                "update pii_findings set status = :s, confidence_at_rejection = null"
                " where src_column_id = :c"
            ),
            {"s": state, "c": column},
        )
        connection.execute(
            sa.text(
                "update src_columns set is_sensitive = :on,"
                " pii_category = case when :on then 'direct_identifier' end,"
                " pii_added_by = null, pii_added_at = null where id = :c"
            ),
            {"on": sensitive, "c": column},
        )
    return str(column)


def pii_staging_column_id(roles: RoleClients) -> str:
    """The staging column of the stand-in table's ``national_id``, accepted as PII (the
    owner accepts it and generates the Staging Layer through the API)."""
    column = pii_column_id(roles)
    owner = roles.client("owner")
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    response = owner.post(
        f"{system}/pii-columns/{column}/accept", json={"category": "direct_identifier"}
    )
    assert response.status_code == 200, response.text
    ensure_data_warehouse(roles)
    staging = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/staging"
    response = owner.post(f"{staging}/generate")
    assert response.status_code == 200, response.text
    with roles.app.state.engine.connect() as connection:
        return str(
            connection.execute(
                sa.text("select c.id from dw_columns c where c.source_column_id = :c"),
                {"c": column},
            ).scalar_one()
        )


def pii_rule_id(roles: RoleClients) -> str:
    """A fresh custom PII rule (so deleting one does not affect the next request)."""
    response = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/pii-rules",
        json={
            "name": f"r_{uuid.uuid4().hex[:12]}",
            "keywords": ["emp_no"],
            "category": "direct_identifier",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def rename_pair(roles: RoleClients) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    """A rename candidate and its removed and added column, written straight into the
    stand-in table (fresh per request, so confirming one does not affect the next):
    ``(candidate_id, removed_id, added_id)``."""
    snapshot = snapshot_id(roles)
    table = uuid.UUID(table_id(roles))
    removed, added, candidate = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    column = sa.text(
        "INSERT INTO src_columns (id, table_id, name, current_definition, status, version) "
        "VALUES (:id, :table, :name, '{}', :status, 1)"
    )
    with roles.app.state.engine.begin() as conn:
        conn.execute(
            column, {"id": removed, "table": table, "name": "old", "status": "source_removed"}
        )
        conn.execute(column, {"id": added, "table": table, "name": "new", "status": "present"})
        conn.execute(
            sa.text(
                "INSERT INTO rename_candidates (id, snapshot_id, object_type, old_object_id, "
                "new_object_id, new_name, confidence, status) VALUES (:id, :snapshot, 'column', "
                ":old, :new, 'new', 0.9, 'suggested')"
            ),
            {"id": candidate, "snapshot": snapshot, "old": removed, "new": added},
        )
    return candidate, removed, added


def relationship_id(roles: RoleClients) -> str:
    """A suggested relationship between the stand-in table's two columns, written straight
    into the table (reset to ``suggested`` on every request)."""
    snapshot_id(roles)
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    columns = roles.client("owner").get(f"{system}/schema").json()["tables"][0]["columns"]
    ids = {c["name"]: c["id"] for c in columns}
    with roles.app.state.engine.begin() as conn:
        return str(
            conn.execute(
                sa.text(
                    "INSERT INTO relationships (id, from_column_id, to_column_id, origin, "
                    "confidence, evidence, status, version, detected_at) VALUES (:id, :f, :t, "
                    "'inferred', 0.8, '{}', 'suggested', 1, now()) "
                    "ON CONFLICT (from_column_id, to_column_id) DO UPDATE SET status = 'suggested' "
                    "RETURNING id"
                ),
                {"id": uuid.uuid4(), "f": ids["national_id"], "t": ids["id"]},
            ).scalar_one()
        )


def catalog_suggestion_id(roles: RoleClients) -> str:
    """A pending data catalog suggestion (the stand-in table's description), written straight
    into the table and reset to ``pending`` on every request, with the description cleared."""
    table = table_id(roles)
    with roles.app.state.engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE src_tables SET description = NULL WHERE id = :t"), {"t": table}
        )
        found = conn.execute(
            sa.text("SELECT id FROM catalog_suggestions WHERE src_table_id = :t"), {"t": table}
        ).scalar()
        if found is not None:
            conn.execute(
                sa.text(
                    "UPDATE catalog_suggestions SET status = 'pending', edited_value = NULL, "
                    "decided_by = NULL, decided_at = NULL WHERE id = :id"
                ),
                {"id": found},
            )
            return str(found)
        return str(
            conn.execute(
                sa.text(
                    "INSERT INTO catalog_suggestions (id, source_system_id, src_table_id, field, "
                    "value, status, created_at) VALUES (:id, :s, :t, 'description', "
                    "'Stand-in rows.', 'pending', now()) RETURNING id"
                ),
                {"id": uuid.uuid4(), "s": system_id(roles), "t": table},
            ).scalar_one()
        )


def conversation_id(roles: RoleClients) -> uuid.UUID:
    """An assistant conversation the owner started and shared with the Workspace, so every
    member may read it while only the owner may post to it."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/assistant/conversations"
    created = owner.post(path, json={})
    assert created.status_code == 201, created.text
    shared = owner.patch(f"{path}/{created.json()['id']}", json={"shared_with_workspace": True})
    assert shared.status_code == 200, shared.text
    return uuid.UUID(created.json()["id"])


def failed_conversation_id(roles: RoleClients) -> uuid.UUID:
    """A conversation like ``conversation_id`` whose last answer failed, so it may be retried,
    written straight into the tables (no model is called)."""
    cid = conversation_id(roles)
    question = uuid.uuid4()
    now = datetime.now(UTC)
    with roles.app.state.engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO assistant_messages (id, conversation_id, position, role, "
                "sender_user_id, content, created_at) VALUES (:id, :c, 1, 'user', :u, 'x', :now)"
            ),
            {"id": question, "c": cid, "u": roles.user("owner").id, "now": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO assistant_runs (id, conversation_id, user_message_id, status, "
                "cancel_requested, tool_calls, input_tokens, output_tokens, duration_ms, "
                "error_code, started_at, finished_at) VALUES (:id, :c, :q, 'failed', false, "
                "'[]', 0, 0, 0, 'internal_error', :now, :now)"
            ),
            {"id": uuid.uuid4(), "c": cid, "q": question, "now": now},
        )
    return cid


def run_id(roles: RoleClients) -> uuid.UUID:
    """A finished run with an answer in the conversation ``conversation_id`` just made (it
    resolves first, being earlier in the path), written straight into the tables (no
    model is called)."""
    owner = roles.user("owner")
    with roles.app.state.engine.begin() as conn:
        has_conversation = conn.execute(
            sa.text("SELECT 1 FROM assistant_conversations WHERE workspace_id = :w LIMIT 1"),
            {"w": roles.workspace_id},
        ).first()
    if has_conversation is None:  # paths without a conversation, e.g. the admin run explorer
        conversation_id(roles)
    question, answer, run = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    now = datetime.now(UTC)
    message = sa.text(
        "INSERT INTO assistant_messages (id, conversation_id, position, role, sender_user_id, "
        "content, created_at) VALUES (:id, :c, :p, :r, :u, 'x', :now)"
    )
    with roles.app.state.engine.begin() as conn:
        cid = conn.execute(
            sa.text(
                "SELECT id FROM assistant_conversations WHERE workspace_id = :w "
                "ORDER BY created_at DESC LIMIT 1"
            ),
            {"w": roles.workspace_id},
        ).scalar_one()
        conn.execute(
            message, {"id": question, "c": cid, "p": 1, "r": "user", "u": owner.id, "now": now}
        )
        conn.execute(
            message, {"id": answer, "c": cid, "p": 2, "r": "assistant", "u": None, "now": now}
        )
        conn.execute(
            sa.text(
                "INSERT INTO assistant_runs (id, conversation_id, user_message_id, "
                "answer_message_id, status, cancel_requested, tool_calls, input_tokens, "
                "output_tokens, duration_ms, started_at, finished_at) VALUES (:id, :c, :q, :a, "
                "'completed', false, '[]', 0, 0, 0, :now, :now)"
            ),
            {"id": run, "c": cid, "q": question, "a": answer, "now": now},
        )
    return run


def suggested_kpi(roles: RoleClients) -> None:
    """An AI-suggested KPI waiting for review, made through the kpis module (create-only:
    it is made once); ``kpi_id`` names it."""
    state = roles.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    roles.client("owner")  # the owner is a member from now on
    based_on = dw_model_column(roles)  # a Data Warehouse suggestion is cross-system
    KpiService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(state.engine, workspaces=workspaces, clock=clock),
        clock=clock,
    ).suggest(
        roles.user("owner"),
        roles.workspace_id,
        [
            KpiSuggestion(
                name="A suggested KPI",
                rationale="The ledger points to it.",
                based_on=(based_on,),
            )
        ],
    )


def ai_job_key(roles: RoleClients) -> str:
    """A day of the Workspace's document searches in the background AI explorer: one search
    call written straight into ``llm_usage`` (no model is called)."""
    now = datetime.now(UTC)
    with roles.app.state.engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO llm_usage (id, created_at, role, model_name, workspace_id, "
                "prompt_tokens, completion_tokens, estimated, feature) "
                "VALUES (:id, :now, 'embedding', 'm', :w, 1, 0, true, 'search')"
            ),
            {"id": uuid.uuid4(), "now": now, "w": roles.workspace_id},
        )
    return f"search:{roles.workspace_id}:{now.date()}"


AI_REVIEW_FINDING_ID = uuid.UUID("7f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b")


def ai_review_id(roles: RoleClients) -> uuid.UUID:
    """A fresh latest AI review of the set-up Data Warehouse, with one finding
    (``AI_REVIEW_FINDING_ID``) to dismiss or restore."""
    from dawam.modules.warehouse.tables import AiEvaluationRecord, DataWarehouseRecord

    ensure_data_warehouse(roles)
    with Session(roles.app.state.engine) as db, db.begin():
        warehouse = db.scalars(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        ).one()
        record = AiEvaluationRecord(
            id=uuid.uuid4(),
            data_warehouse_id=warehouse,
            area_scores={"core": {"score": 96, "reason": "Lost 4.5 on Coverage (1 high)."}},
            findings=[
                {
                    "id": str(AI_REVIEW_FINDING_ID),
                    "title": "Grain is ambiguous",
                    "detail": "fact_loan's grain is unclear.",
                    "category": "Coverage",
                    "topic": "",
                    "severity": "high",
                    "area": "core",
                    "table_id": None,
                    "table": None,
                    "suggestion": "",
                }
            ],
            scoring_version=3,
            tables_read=1,
            kpis_read=0,
            truncated=False,
            created_at=datetime.now(UTC),
        )
        db.add(record)
        return record.id


PATH_PARAMS: dict[str, Callable[[RoleClients], object]] = {
    "review_id": ai_review_id,
    "finding_id": lambda roles: AI_REVIEW_FINDING_ID,
    "conversation_id": conversation_id,
    "run_id": run_id,
    "key": ai_job_key,
    "candidate_id": lambda roles: rename_pair(roles)[0],
    "workspace_id": lambda roles: roles.workspace_id,
    "link_id": undelivered_link_id,
    "user_id": lambda roles: roles.user("non_member").id,
    "invitation_id": invitation_id,
    "member_id": colleague_id,
    "system_id": system_id,
    "job_id": job_id,
    "notification_id": lambda roles: uuid.uuid4(),
    "kpi_id": kpi_id,
    "index": lambda roles: 0,
    "comment_id": comment_id,
    "file_id": file_id,
    "snapshot_id": snapshot_id,
    "source_link_id": source_link_id,
    "object_type": lambda roles: "table",
    "object_id": source_table_id,
    "table_id": table_id,
    "column_id": column_id,
    "dw_table_id": dw_table_id,
    "layer": lambda roles: "core",
    "suggestion_id": dw_suggestion_id,
    "dw_column_id": dw_column_id,
    "dw_index_id": dw_index_id,
    "branch_id": branch_id,
    "relationship_id": relationship_id,
    "rule_id": pii_rule_id,
    "provider_id": provider_id,
    "model_id": model_id,
}
"""How to fill each path parameter. Add one when a route introduces a new name."""


def request_path(row: Row, roles: RoleClients) -> str:
    names = [name for _, name, _, _ in string.Formatter().parse(row.path) if name]
    providers = {**PATH_PARAMS, **row.path_params}
    unknown = [name for name in names if name not in providers]
    if unknown:
        raise AssertionError(
            f"{row}: no provider for path parameter(s) {unknown}; add them to "
            "PATH_PARAMS in tests/authz/matrix.py"
        )
    return row.path.format(**{name: providers[name](roles) for name in names})


def send(row: Row, role: Role, roles: RoleClients) -> Any:
    client = roles.client(role)
    if row.setup is not None:
        row.setup(roles)
    path = request_path(row, roles)
    json = row.json(roles) if row.json is not None else None
    files = row.files(roles) if row.files is not None else None
    query = row.query(roles) if callable(row.query) else row.query
    return client.request(row.method, path, json=json, files=files, params=query)


_IGNORED_METHODS = frozenset({"HEAD", "OPTIONS"})


def registered_routes(app: FastAPI) -> set[tuple[str, str]]:
    """Every (method, path) the app serves, found by walking its routes."""
    found: set[tuple[str, str]] = set()
    for route in iter_route_contexts(app.routes):
        original: BaseRoute = getattr(route, "original_route", route)
        if not isinstance(original, APIRoute | Route):
            raise AssertionError(
                f"{original!r} is not a plain route, so the permission suite cannot list "
                "its endpoints; teach registered_routes in tests/authz/matrix.py about it"
            )
        for method in (route.methods or set()) - _IGNORED_METHODS:
            # A converter (``{path:path}``) is filled like any other parameter.
            found.add((method, re.sub(r":\w+}", "}", route.path)))
    return found


def describe(keys: Iterable[tuple[str, str]]) -> str:
    return "\n".join(f"  {method} {path}" for method, path in sorted(keys))
