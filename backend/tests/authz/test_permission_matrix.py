"""The permission suite (spec §10): every endpoint by every role, against the §4.3 matrix.

``ROWS`` has one row per endpoint the app registers, and the suite fails if a
route has none. Adding an endpoint means adding its row here: copy the matching
§4.3 row into ``workspace(...)`` (or use ``public()`` / ``signed_in()``), and give a
``json`` body that an allowed role would succeed with. See ``tests/authz/matrix.py``.
"""

from __future__ import annotations

import uuid
from collections import Counter

import pytest
from fastapi import FastAPI

from dawam.modules.auth import AuthService, Invitations, PasswordResets, UserAdministration
from dawam.modules.kpis import AutoLinkAnswer, KpiLinkSuggestionService, KpiService
from dawam.modules.mail import MailService
from dawam.modules.sources import SourceSystemService
from dawam.modules.workspaces import WorkspaceService
from tests.authz.matrix import (
    NOT_FOUND,
    Row,
    admin_only,
    agent_model,
    ai_review_id,
    catalog_suggestion_id,
    colleague_id,
    credentials_of,
    deletable_file_id,
    describe,
    dw_column_id,
    dw_table_id,
    ensure_data_warehouse,
    failed_conversation_id,
    file_suggestion_id,
    kpi_id,
    linked_file_id,
    mapping_draft_ready,
    mapping_suggestion_id,
    no_dw_index,
    outcome_of,
    paused_job_id,
    pii_column_id,
    pii_staging_column_id,
    public,
    registered_routes,
    relationship_id,
    rename_pair,
    send,
    signed_in,
    snapshot_id,
    source_change_id,
    source_change_rename,
    source_change_rename_body,
    source_table_id,
    staging_table_name,
    suggested_kpi,
    system_id,
    table_id,
    use_fake_llm,
    workspace,
)
from tests.roles import PASSWORD, ROLES, Role, RoleClients


def _second_owner(roles: RoleClients) -> None:
    """Makes the colleague an owner too, so the owner is not the last one and may leave."""
    response = roles.client("owner").patch(
        f"/api/v1/workspaces/{roles.workspace_id}/members/{colleague_id(roles)}",
        json={"role": "owner"},
    )
    assert response.status_code == 200, response.text


def _two_systems(roles: RoleClients) -> None:
    """A second Source System, so cross-system KPIs may be suggested."""
    agent_model(roles)
    system_id(roles)
    path = f"/api/v1/workspaces/{roles.workspace_id}/systems"
    roles.client("owner").post(path, json={"name": "CRM", "code": "crm"})  # 409 if there


def _catalog_suggestions_ready(roles: RoleClients) -> None:
    """Catalog suggestions need both a Snapshot and an agent model."""
    snapshot_id(roles)
    agent_model(roles)


def _link_suggestion(roles: RoleClients) -> None:
    """A KPI with a waiting Auto-link suggestion for a Core measure."""
    state = roles.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    kpis = KpiService(
        state.engine,
        workspaces=workspaces,
        systems=SourceSystemService(state.engine, workspaces=workspaces, clock=clock),
        clock=clock,
    )
    stored = KpiLinkSuggestionService(
        state.engine, workspaces=workspaces, kpis=kpis, clock=clock
    ).store(
        roles.user("owner"),
        roles.workspace_id,
        uuid.uuid4(),
        [AutoLinkAnswer(kpi_id(roles), (uuid.UUID(dw_column_id(roles)),))],
    )
    assert stored.linked == 1


def _archive(roles: RoleClients) -> None:
    """Archives the Workspace (as the owner), for rows that act on an archived one."""
    state = roles.app.state
    WorkspaceService(state.engine, clock=state.services.clock).archive(
        roles.user("owner"), roles.workspace_id
    )


def _orphaned_workspace_id(roles: RoleClients):
    """A Workspace whose only owner has been deactivated, made through the services."""
    state = roles.app.state
    clock = state.services.clock
    owner = AuthService(state.engine, state.settings, clock=clock).create_user(
        email="departed@example.com",
        password=PASSWORD,
        display_name="Departed",
        system_role="user",
    )
    workspace = WorkspaceService(state.engine, clock=clock).create(owner, name="Orphaned")
    UserAdministration(state.engine, clock=clock).update_user(
        owner.id, is_active=False, actor_id=roles.user("admin").id
    )
    return workspace.id


def _open_registration_and_sign_up(roles: RoleClients) -> dict[str, str]:
    """Sign-up is closed by default: an admin opens it first, through the API."""
    response = roles.client("admin").put(
        "/api/v1/admin/settings",
        json={"registration": {"enabled": True, "allowed_email_domains": []}},
    )
    assert response.status_code == 200, response.text
    return {"email": "newcomer@example.com", "password": PASSWORD, "display_name": "New"}


def _set_up_data_warehouse(roles: RoleClients) -> None:
    """Sets the Data Warehouse up first, so there is something to edit."""
    response = roles.client("owner").post(
        f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse",
        json={"target_platform": "postgresql"},
    )
    assert response.status_code == 201, response.text


def _set_up_disabled_check(roles: RoleClients) -> None:
    """Sets the Data Warehouse up and switches one check off, so there is one to switch on."""
    _set_up_data_warehouse(roles)
    response = roles.client("owner").put(
        f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/score/disabled-checks/fact_has_grain",
        json={"reason": "Not applicable here"},
    )
    assert response.status_code == 200, response.text


CONNECTION_BODY = {
    "host": "127.0.0.1",
    "port": 1,
    "database": "source",
    "username": "reader",
    "password": "reader-secret",
    "allowed_schemas": ["public"],
}


def save_a_connection(roles: RoleClients) -> None:
    """Gives the Source System a Connection, so there is one to see."""
    response = roles.client("owner").put(
        f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}/connection",
        json=CONNECTION_BODY,
    )
    assert response.status_code in (200, 201), response.text


def save_a_connection_then_archive(roles: RoleClients) -> None:
    """A Connection in an archived Workspace: seeing it is still allowed (owners only)."""
    save_a_connection(roles)
    _archive(roles)


SMTP_SETTINGS = {
    "host": "smtp.example.com",
    "port": 25,
    "security": "none",
    "sender": "dawam@example.com",
    "username": None,
}


LLM_PROVIDER_BODY = {"name": "Local vLLM", "base_url": "http://llm.test/v1", "internal": True}


def _web_provider(roles: RoleClients) -> None:
    """Registers SearXNG (as the admin) on a closed local port: a test of it fails at once,
    and nothing outside is reached."""
    response = roles.client("admin").put(
        "/api/v1/admin/web/providers/searxng", json={"base_url": "http://127.0.0.1:9"}
    )
    assert response.status_code == 200, response.text


def _mail(roles: RoleClients) -> MailService:
    state = roles.app.state
    return MailService(
        state.engine, state.settings, sender=state.services.email, clock=state.services.clock
    )


def smtp_test_body(roles: RoleClients) -> dict:
    """SMTP is saved first (the suite's outbox stands in for the server)."""
    _mail(roles).save_smtp_settings(**SMTP_SETTINGS)
    return {"to": "someone@example.com"}


class _LinkCatcher:
    def __init__(self) -> None:
        self.url = ""

    def send(self, message, *, link=None):
        self.url = link.url
        return "sent"

    def withdraw_links(self, *, recipient, purpose):
        pass


def reset_body(roles: RoleClients) -> dict:
    """A fresh reset token for the owner's account, caught from its link."""
    state = roles.app.state
    catcher = _LinkCatcher()
    PasswordResets(
        state.engine, state.settings, mailer=catcher, clock=state.services.clock
    ).request_reset(roles.user("owner").email)
    return {"token": catcher.url.rsplit("token=", 1)[1], "password": "a brand new password"}


def invitation_token(roles: RoleClients) -> str:
    """A fresh invitation token, caught from its link (the admin invites, through the
    auth module)."""
    state = roles.app.state
    catcher = _LinkCatcher()
    Invitations(state.engine, state.settings, mailer=catcher, clock=state.services.clock).invite(
        "invitee@example.com", actor_id=roles.user("admin").id
    )
    return catcher.url.rsplit("token=", 1)[1]


def member_user(roles: RoleClients, role: Role):
    """The role's user, who becomes a member of the Workspace once its client exists."""
    roles.client(role)
    return roles.user(role)


def _suggestion_key(roles: RoleClients) -> str:
    """The key of a rule-based KPI suggestion: a Core fact with an additive measure."""
    owner = roles.client("owner")
    base = f"/api/v1/workspaces/{roles.workspace_id}"
    table = dw_table_id(roles)
    path = f"{base}/data-warehouse/tables/{table}"
    if not any(c["name"] == "revenue" for c in owner.get(path).json()["columns"]):
        response = owner.post(
            f"{path}/columns",
            json={
                "name": "revenue",
                "data_type": {"type": "integer"},
                "role": "measure",
                "additivity": "additive",
            },
        )
        assert response.status_code == 201, response.text
    items = owner.get(f"{base}/kpis/suggestions").json()["items"]
    return next(s["key"] for s in items if s["kind"] == "sum")


def _deleted_system_id(roles: RoleClients) -> uuid.UUID:
    """A soft-deleted Source System (a fresh one per request: the owner adds and deletes
    it through the API)."""
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/systems"
    response = owner.post(path, json={"name": "Retired", "code": f"r{uuid.uuid4().hex[:8]}"})
    assert response.status_code == 201, response.text
    system = response.json()["id"]
    assert owner.delete(f"{path}/{system}").status_code == 204
    return uuid.UUID(system)


def _deleted_dw_table_id(roles: RoleClients) -> str:
    """A soft-deleted Core table (a fresh one per request, through the API)."""
    ensure_data_warehouse(roles)
    owner = roles.client("owner")
    path = f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/tables"
    response = owner.post(
        path, json={"layer": "core", "name": f"dim_{uuid.uuid4().hex[:8]}", "kind": "dimension"}
    )
    assert response.status_code == 201, response.text
    table = response.json()["id"]
    assert owner.delete(f"{path}/{table}").status_code == 204
    return table


def _stand_in_pair(roles: RoleClients) -> dict[str, str]:
    """The body adding the stand-in table's ``national_id`` → ``id`` pair by hand (the pair
    ``relationship_id`` keeps as suggested, so adding it succeeds for every allowed role)."""
    system = f"/api/v1/workspaces/{roles.workspace_id}/systems/{system_id(roles)}"
    columns = roles.client("owner").get(f"{system}/schema").json()["tables"][0]["columns"]
    ids = {c["name"]: c["id"] for c in columns}
    return {"from_column_id": ids["national_id"], "to_column_id": ids["id"]}


OWNERS_ONLY_HIDDEN = {
    **workspace(admin=False, owner=True, editor=False, viewer=False),
    "editor": NOT_FOUND,
    "viewer": NOT_FOUND,
}
"""An owners-only page that answers 404 to the other members too (the audit log)."""


ROWS: list[Row] = [
    # Probes, API docs and version: no data, open to all.
    Row("GET", "/healthz", "liveness probe", public()),
    Row("GET", "/readyz", "readiness probe", public()),
    Row("GET", "/api/v1/openapi.json", "API description", public()),
    Row("GET", "/api/v1/docs", "API docs page", public()),
    Row("GET", "/api/v1/version", "what is running", public()),
    Row("GET", "/api/v1/version/updates", "is a newer DAWAM out", signed_in()),
    # Authentication.
    Row("POST", "/api/v1/auth/login", "sign in", public(), json=credentials_of("owner")),
    Row("POST", "/api/v1/auth/logout", "sign out", public()),
    Row("GET", "/api/v1/me", "the signed-in user", signed_in()),
    Row(
        "PATCH",
        "/api/v1/me",
        "edit my display name (story 8)",
        signed_in(),
        json=lambda roles: {"display_name": "Renamed"},
    ),
    Row(
        "POST",
        "/api/v1/auth/password/change",
        "change my password (story 7)",
        signed_in(),
        json=lambda roles: {"current_password": PASSWORD, "new_password": "a new passphrase"},
    ),
    Row("POST", "/api/v1/auth/logout-all", "sign out everywhere (story 5)", signed_in()),
    Row("GET", "/api/v1/auth/registration", "is sign-up open? (story 1)", public()),
    Row(
        "POST",
        "/api/v1/auth/register",
        "sign up while self-registration is open (story 1)",
        public(),
        json=_open_registration_and_sign_up,
    ),
    # Administration.
    Row("GET", "/api/v1/admin/settings", "registration settings (story 20)", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/settings",
        "registration settings (story 20)",
        admin_only(),
        json=lambda roles: {"registration": {"enabled": True, "allowed_email_domains": []}},
    ),
    # LLM gateway: providers, models, setup (stories 155, 156, 158).
    Row("GET", "/api/v1/admin/llm/providers", "list LLM providers", admin_only()),
    Row(
        "POST",
        "/api/v1/admin/llm/providers",
        "register an LLM provider (story 155)",
        admin_only(),
        json=lambda roles: LLM_PROVIDER_BODY,
    ),
    Row("GET", "/api/v1/admin/llm/providers/{provider_id}", "open an LLM provider", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/llm/providers/{provider_id}",
        "edit an LLM provider (story 155)",
        admin_only(),
        json=lambda roles: LLM_PROVIDER_BODY,
    ),
    Row(
        "DELETE",
        "/api/v1/admin/llm/providers/{provider_id}",
        "remove an LLM provider",
        admin_only(),
    ),
    Row(
        "GET",
        "/api/v1/admin/llm/providers/{provider_id}/available-models",
        "list a provider's available models (story 281)",
        admin_only(),
    ),
    Row(
        "POST",
        "/api/v1/admin/llm/providers/{provider_id}/models",
        "register a model (story 155)",
        admin_only(),
        json=lambda roles: {"name": "qwen3", "roles": ["agent"]},
    ),
    Row(
        "PUT",
        "/api/v1/admin/llm/models/{model_id}",
        "edit a model's context window (story 155)",
        admin_only(),
        json=lambda roles: {"context_window": 32768},
    ),
    Row(
        "PUT",
        "/api/v1/admin/llm/models/{model_id}/roles",
        "set a model's roles",
        admin_only(),
        json=lambda roles: {"roles": ["agent", "light"]},
    ),
    Row("DELETE", "/api/v1/admin/llm/models/{model_id}", "remove a model", admin_only()),
    Row("GET", "/api/v1/admin/llm/models/{model_id}/usage", "where a model is used", admin_only()),
    Row(
        "POST",
        "/api/v1/admin/llm/models/{model_id}/removal",
        "remove a model with replacements",
        admin_only(),
        json=lambda roles: {},
    ),
    Row(
        "POST",
        "/api/v1/admin/llm/models/{model_id}/test",
        "test connection (story 156)",
        admin_only(),
        setup=use_fake_llm,
    ),
    Row("GET", "/api/v1/admin/llm/setup", "AI setup status (story 158)", admin_only()),
    # Document AI settings of the installation (24.1).
    Row("GET", "/api/v1/admin/llm/document-ai", "see the Document AI settings", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/llm/document-ai",
        "set the Document AI settings and owners' bounds",
        admin_only(),
        json=lambda roles: {"version": 0, "values": {}},
    ),
    Row(
        "POST",
        "/api/v1/admin/llm/document-ai/reindex",
        "re-index every Workspace's documents",
        admin_only(),
    ),
    Row("GET", "/api/v1/admin/llm/fallbacks", "see the model fallback lists", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/llm/fallbacks/{role}",
        "set a role's model fallback list",
        admin_only(),
        path_params={"role": lambda roles: "agent"},
        json=lambda roles: {"model_ids": []},
    ),
    # Token budgets and AI usage (stories 159, 162).
    Row("GET", "/api/v1/admin/llm/budgets", "see the token budgets (story 159)", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/llm/budgets/installation",
        "set the installation's token budget (story 159)",
        admin_only(),
        json=lambda roles: {"monthly_token_budget": 1000},
    ),
    Row(
        "PUT",
        "/api/v1/admin/llm/budgets/workspaces/{workspace_id}",
        "set a Workspace's token budget (story 159)",
        admin_only(),
        json=lambda roles: {"monthly_token_budget": 1000},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/llm/budgets/workspaces/{workspace_id}",
        "remove a Workspace's token budget (story 159)",
        admin_only(),
    ),
    Row(
        "PUT",
        "/api/v1/admin/llm/budgets/installation/cost",
        "set the installation's currency budget (roadmap 27.5)",
        admin_only(),
        json=lambda roles: {"amount": "10", "currency": "USD"},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/llm/budgets/installation/cost",
        "remove the installation's currency budget (roadmap 27.5)",
        admin_only(),
    ),
    Row(
        "PUT",
        "/api/v1/admin/llm/budgets/workspaces/{workspace_id}/cost",
        "set a Workspace's currency budget (roadmap 27.5)",
        admin_only(),
        json=lambda roles: {"amount": "10", "currency": "USD"},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/llm/budgets/workspaces/{workspace_id}/cost",
        "remove a Workspace's currency budget (roadmap 27.5)",
        admin_only(),
    ),
    Row(
        "GET",
        "/api/v1/admin/llm/usage",
        "AI usage per Workspace and user (story 162)",
        admin_only(),
    ),
    Row("GET", "/api/v1/admin/llm/prices", "see the model price table", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/llm/prices",
        "set a model's price",
        admin_only(),
        json=lambda roles: {
            "model_name": "m",
            "currency": "USD",
            "input_per_million": "1",
            "output_per_million": "2",
            "cached_input_per_million": "0.5",
        },
    ),
    Row(
        "DELETE",
        "/api/v1/admin/llm/prices",
        "remove a model's price",
        admin_only(),
        query={"model_name": "m"},
    ),
    # User management (stories 14-19, 15a) and the security-event log (story 23).
    Row("GET", "/api/v1/admin/users", "list, search and filter users", admin_only()),
    Row(
        "POST",
        "/api/v1/admin/users",
        "create a user with a temporary password",
        admin_only(),
        json=lambda roles: {
            "email": "new-user@example.com",
            "display_name": "New User",
            "system_role": "user",
            "temporary_password": "temporary password 1",
        },
    ),
    Row(
        "PATCH",
        "/api/v1/admin/users/{user_id}",
        "promote, demote, deactivate, reactivate",
        admin_only(),
        json=lambda roles: {"is_active": True},
    ),
    Row(
        "POST",
        "/api/v1/admin/users/{user_id}/force-reset",
        "force a password reset",
        admin_only(),
    ),
    Row("GET", "/api/v1/admin/security-events", "review security events", admin_only()),
    Row("GET", "/api/v1/admin/assistant/runs", "browse assistant runs", admin_only()),
    Row("GET", "/api/v1/admin/assistant/runs/{run_id}", "open an assistant run", admin_only()),
    Row("GET", "/api/v1/admin/ai/jobs", "browse background AI jobs", admin_only()),
    Row("GET", "/api/v1/admin/ai/jobs/{key}", "open a background AI job", admin_only()),
    # Every Workspace's metadata, and the orphan rescue (§4.3, stories 21, 22).
    Row(
        "GET",
        "/api/v1/admin/workspaces",
        "See Workspace in list (metadata only)",
        admin_only(),
    ),
    Row(
        "POST",
        "/api/v1/admin/workspaces/{workspace_id}/reassign-owner",
        "Reassign ownership of an orphaned Workspace (no active owner)",
        admin_only(),
        json=lambda roles: {"user_id": str(roles.user("non_member").id)},
        path_params={"workspace_id": _orphaned_workspace_id},
    ),
    # The signed-in user's own notifications.
    Row("GET", "/api/v1/notifications", "my unread notifications", signed_in()),
    Row("POST", "/api/v1/notifications/read-all", "mark my notifications read", signed_in()),
    Row(
        "POST",
        "/api/v1/notifications/{notification_id}/read",
        "mark one of my notifications read (an id that is not mine changes nothing)",
        signed_in(),
    ),
    # Invitations (stories 10, 15).
    Row(
        "POST",
        "/api/v1/admin/users/invite",
        "invite someone by email",
        admin_only(),
        json=lambda roles: {"email": "invitee@example.com"},
    ),
    Row("GET", "/api/v1/admin/invitations", "see pending invitations", admin_only()),
    Row(
        "DELETE",
        "/api/v1/admin/invitations/{invitation_id}",
        "revoke an invitation",
        admin_only(),
    ),
    Row(
        "POST",
        "/api/v1/auth/invitations/lookup",
        "who an invitation is for: the token is the credential (story 10)",
        public(),
        json=lambda roles: {"token": invitation_token(roles)},
    ),
    Row(
        "POST",
        "/api/v1/auth/invitations/accept",
        "accept an invitation: the token is the credential (story 10)",
        public(),
        json=lambda roles: {
            "token": invitation_token(roles),
            "display_name": "Invitee",
            "password": "a brand new password",
        },
    ),
    Row(
        "POST",
        "/api/v1/auth/password/forgot",
        "forgot password: same answer for any email (story 6)",
        public(),
        json=lambda roles: {"email": roles.user("owner").email},
    ),
    Row(
        "POST",
        "/api/v1/auth/password/reset",
        "reset password: the token is the credential (story 6)",
        public(),
        json=reset_body,
    ),
    # Email (admin only: story 24, §6.1 "Without SMTP").
    Row("GET", "/api/v1/admin/smtp", "see SMTP settings", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/smtp",
        "configure SMTP",
        admin_only(),
        json=lambda roles: SMTP_SETTINGS,
    ),
    Row("DELETE", "/api/v1/admin/smtp", "turn SMTP off", admin_only()),
    Row(
        "POST",
        "/api/v1/admin/smtp/test",
        "send a test email",
        admin_only(),
        json=smtp_test_body,
    ),
    Row("GET", "/api/v1/admin/undelivered-links", "see links to share", admin_only()),
    # Web access for the assistant (admin only: ADR 0008).
    Row("GET", "/api/v1/admin/web", "see web access settings", admin_only()),
    Row(
        "PUT",
        "/api/v1/admin/web",
        "turn web access on or off",
        admin_only(),
        json=lambda roles: {"enabled": False},
    ),
    Row(
        "POST",
        "/api/v1/admin/web/readers",
        "create a custom page reader",
        admin_only(),
        json=lambda roles: {
            "name": "Test",
            "base_url": "https://example.org/{url}",
            "config": {"method": "GET", "format": "text"},
        },
    ),
    Row(
        "POST",
        "/api/v1/admin/web/readers/test",
        "test a reader draft",
        admin_only(),
        json=lambda roles: {"kind": "jina"},
    ),
    Row(
        "PUT",
        "/api/v1/admin/web/readers/{kind}",
        "save a page reader",
        admin_only(),
        json=lambda roles: {},
        path_params={"kind": lambda roles: "jina"},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/web/readers/{kind}",
        "remove a page reader",
        admin_only(),
        path_params={"kind": lambda roles: "jina"},
    ),
    Row(
        "POST",
        "/api/v1/admin/web/readers/{kind}/test",
        "test a page reader",
        admin_only(),
        path_params={"kind": lambda roles: "builtin"},
    ),
    Row(
        "POST",
        "/api/v1/admin/web/providers",
        "create a custom search provider",
        admin_only(),
        json=lambda roles: {
            "name": "Test",
            "base_url": "https://example.org",
            "config": {
                "method": "GET",
                "query_field": "q",
                "results_path": "items",
                "link_path": "url",
                "title_path": "title",
                "text_path": "text",
            },
        },
    ),
    Row(
        "POST",
        "/api/v1/admin/web/providers/test",
        "test a search provider draft",
        admin_only(),
        json=lambda roles: {"kind": "searxng", "base_url": "http://127.0.0.1:9"},
    ),
    Row(
        "PUT",
        "/api/v1/admin/web/providers/{kind}",
        "register a search provider",
        admin_only(),
        json=lambda roles: {"base_url": "http://127.0.0.1:9"},
        path_params={"kind": lambda roles: "searxng"},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/web/providers/{kind}",
        "remove a search provider",
        admin_only(),
        setup=_web_provider,
        path_params={"kind": lambda roles: "searxng"},
    ),
    Row(
        "POST",
        "/api/v1/admin/web/providers/{kind}/test",
        "test a search provider",
        admin_only(),
        setup=_web_provider,
        path_params={"kind": lambda roles: "searxng"},
    ),
    Row(
        "DELETE",
        "/api/v1/admin/undelivered-links/{link_id}",
        "remove a link to share",
        admin_only(),
    ),
    # Workspaces.
    Row("GET", "/api/v1/workspaces", "list my Workspaces (story 28)", signed_in()),
    Row(
        "POST",
        "/api/v1/workspaces",
        "a user can create Workspaces (§4.1, story 27)",
        signed_in(),
        json=lambda roles: {"name": "Another", "description": "", "domain": ""},
    ),
    Row(
        "GET",
        "/api/v1/ai/new-workspace-models",
        "see the models offered when creating a Workspace",
        signed_in(),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}",
        "Open Workspace content",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/activity",
        "Open Workspace content (activity feed, story 38)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/audit",
        "View the audit log (owners only; others never learn it is there)",
        OWNERS_ONLY_HIDDEN,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/audit/actors",
        "View the audit log (owners only; others never learn it is there)",
        OWNERS_ONLY_HIDDEN,
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}",
        "Rename / edit Workspace details",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"version": roles.workspace["version"], "name": "Renamed"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/archive",
        "Archive / unarchive Workspace",
        workspace(admin=True, owner=True, editor=False, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/unarchive",
        "Archive / unarchive Workspace",
        workspace(admin=True, owner=True, editor=False, viewer=False),
        setup=_archive,
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}",
        "Delete Workspace (typed name; admin only if archived)",
        workspace(admin=True, owner=True, editor=False, viewer=False),
        json=lambda roles: {"name": roles.workspace["name"]},
        setup=_archive,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/members",
        "Open Workspace content (the member list)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/members",
        "Add / remove members, change roles",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"email": roles.user("non_member").email, "role": "viewer"},
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/members/{member_id}",
        "Add / remove members, change roles",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"role": "editor"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/members/{member_id}",
        "Add / remove members, change roles",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/leave",
        "Leave a Workspace (any member, story 34)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_second_owner,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/transfer-ownership",
        "Transfer ownership",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"user_id": str(colleague_id(roles))},
    ),
    # AI settings of a Workspace (stories 160, 161).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/ai-settings",
        "Open Workspace content (read the AI settings)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/ai-settings",
        "Choose the Workspace Models, data-sharing level and internal-only restriction",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"internal_only": False, "share_profiles": True},
    ),
    # Document AI overrides of a Workspace (24.1).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/document-ai",
        "Open Workspace content (read the Document AI settings)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/document-ai",
        "Override the Workspace's Document AI settings",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"version": 0, "overrides": {"top_k": 5}},
    ),
    # The assistant's chat (stories 141, 149, 151, 152). Asking is open to every member; the
    # conversation of the path is the owner's, shared with the Workspace: everyone reads it,
    # only the starter renames or shares it; the starter, or an Owner or Editor in a shared
    # conversation, posts and stops (Viewers only read).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations",
        "See conversations other members shared with the Workspace (list)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/search",
        "See conversations other members shared with the Workspace (search them)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        query={"q": "report"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations",
        "Ask the assistant questions (start a conversation)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        json=lambda roles: {},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}",
        "See conversations other members shared with the Workspace (open one)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}",
        "Ask the assistant questions (rename or share your own conversation)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"title": "Renamed"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}",
        "Delete a conversation (only one they started)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}/messages",
        "Ask the assistant questions (post as the starter, or as an Owner or Editor in a "
        "shared conversation)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"content": "Which tables hold customer data?"},
        setup=agent_model,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}/retry",
        "Ask the assistant questions (ask a failed answer again where you may post: the "
        "starter, or an Owner or Editor in a shared conversation)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"conversation_id": failed_conversation_id},
        setup=agent_model,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}/stream",
        "See conversations other members shared with the Workspace (follow its answer)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}/stop",
        "Ask the assistant questions (stop a response you may post to: the starter, or an "
        "Owner or Editor in a shared conversation)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/assistant/conversations/{conversation_id}/runs/{run_id}/feedback",
        "Ask the assistant questions (rate an answer in a conversation you can read)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        json=lambda roles: {"rating": "up"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/feedback",
        "View members' feedback on answers (Owners and admins)",
        workspace(admin=True, owner=True, editor=False, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/assistant/feedback/eval-candidates",
        "View members' feedback on answers (export as eval-case candidates)",
        workspace(admin=True, owner=True, editor=False, viewer=False),
    ),
    # Data Warehouse.
    Row(
        "GET",
        "/api/v1/data-warehouse/platforms",
        "identifier limits and reserved words per target platform (story 87)",
        signed_in(),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse",
        "Open Workspace content (the Data Warehouse setup)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse",
        "Set up the Data Warehouse",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"target_platform": "postgresql"},
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse",
        "Set up the Data Warehouse (settings other than the platform)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
        json=lambda roles: {"version": 1, "naming_rules": {"case_style": "upper"}},
    ),
    # Core and Mart model editor (stories 89-93a; §4.3 "Edit KPIs, DW Schema, mappings").
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables",
        "Open Workspace content (list the DW Schema's tables)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables",
        "Edit KPIs, DW Schema, mappings (create a table)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=ensure_data_warehouse,
        json=lambda roles: {"layer": "core", "name": "dim_customer", "kind": "dimension"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        "Open Workspace content (a table and its columns)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        "Edit KPIs, DW Schema, mappings (edit a table)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "description": "Sales facts"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/delete-impact",
        "Open Workspace content (what deleting a table does downstream)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}/delete-impact",
        "Open Workspace content (what deleting a column does downstream)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/edit-impact",
        "Edit KPIs, DW Schema, mappings (what a table rename does downstream)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"name": "renamed"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}/edit-impact",
        "Edit KPIs, DW Schema, mappings (what a column edit does downstream)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"name": "renamed"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        "Soft-delete DW tables (an owner confirms the permanent delete)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns",
        "Edit KPIs, DW Schema, mappings (add a column)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {
            "name": "quantity",
            "data_type": {"type": "integer"},
            "role": "measure",
            "additivity": "additive",
        },
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}",
        "Edit KPIs, DW Schema, mappings (edit a column)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "additivity": "additive"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}",
        "Edit KPIs, DW Schema, mappings (delete a column)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes",
        "Edit KPIs, DW Schema, mappings (add an index)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=no_dw_index,
        json=lambda roles: {"columns": [dw_column_id(roles)]},
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes/{dw_index_id}",
        "Edit KPIs, DW Schema, mappings (edit an index)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "columns": [dw_column_id(roles)]},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes/{dw_index_id}",
        "Edit KPIs, DW Schema, mappings (delete an index)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/generated",
        "Edit KPIs, DW Schema, mappings (add the generated date dimension)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=ensure_data_warehouse,
        json=lambda roles: {"kind": "date"},
    ),
    # Staging generation (spec §6.7).
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/generate",
        "Edit KPIs, DW Schema, mappings (generate the Staging Layer)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=ensure_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes",
        "Open Workspace content (the Source changes waiting for Staging)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=ensure_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes/impact",
        "Open Workspace content (what accepting a Source change does; changes nothing)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        json=lambda roles: {"change_ids": [source_change_id(roles)]},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes/accept",
        "Edit KPIs, DW Schema, mappings (accept a Source change)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"change_ids": [source_change_id(roles)]},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes/reject",
        "Edit KPIs, DW Schema, mappings (reject a Source change)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"change_ids": [source_change_id(roles)]},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes/{change_id}/rename",
        "Edit KPIs, DW Schema, mappings (mark a removed column as renamed)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"change_id": source_change_rename},
        json=source_change_rename_body,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/mappings",
        "Open Workspace content (the Staging Layer's mappings)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=ensure_data_warehouse,
    ),
    # Hashing an accepted PII column in its staging mapping (story 138).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/columns/{dw_column_id}/mapping",
        "Open Workspace content (a staging column's mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        path_params={"dw_column_id": pii_staging_column_id},
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/columns/{dw_column_id}/mapping",
        "Edit KPIs, DW Schema, mappings (hash a PII column in its staging mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"dw_column_id": pii_staging_column_id},
        json=lambda roles: {"mapping_type": "hashed", "version": 1},
    ),
    # Column mappings and lineage (stories 99, 100, 104).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping",
        "Open Workspace content (a table's mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping",
        "Edit KPIs, DW Schema, mappings (edit a table's mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 0},
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping/columns/{dw_column_id}",
        "Edit KPIs, DW Schema, mappings (save a column mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"mapping_type": "unmapped", "rule_text": "Not in the source"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping/branches",
        "Edit KPIs, DW Schema, mappings (add a mapping branch)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"name": "CRM", "driving_input": staging_table_name(roles)},
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping/branches/{branch_id}",
        "Edit KPIs, DW Schema, mappings (edit a mapping branch)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping/branches/{branch_id}",
        "Edit KPIs, DW Schema, mappings (delete a mapping branch)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/mapping/branches/{branch_id}/columns/{dw_column_id}",
        "Edit KPIs, DW Schema, mappings (save a branch column mapping)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"mapping_type": "not_in_branch"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/lineage/columns/{dw_column_id}",
        "Open Workspace content (a column's lineage)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # Lineage graph (stories 79, 110, 111, 112).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/lineage",
        "View lineage, scores, AI evaluation findings, exports, audit log (a node's lineage)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        query=lambda roles: {"node": dw_column_id(roles)},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/pii",
        "View lineage, scores, AI evaluation findings, exports, audit log (the PII view)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # PII inventory export (story 140).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/pii/inventory/export",
        "View lineage, scores, AI evaluation findings, exports, audit log (the PII inventory)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files/pii-inventory",
        "Upload, edit, delete Workspace files (save the PII inventory)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # DDL files (story 97, ADR 0016).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/files",
        "Open Workspace content (the DDL files)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/files/{path}",
        "Open Workspace content (a DDL file)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
        path_params={"path": lambda roles: "run-all.sql"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/zip",
        "Open Workspace content (the DDL files as a zip)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/reset",
        "Reset the DDL files",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # Mapping validation and coverage (stories 104-106).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/validation",
        "Open Workspace content (mapping validation)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/coverage",
        "Open Workspace content (mapping coverage)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    # DW score (stories 114-118, 121).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score",
        "View lineage, scores, AI evaluation findings, exports, audit log (the DW score)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/history",
        "View lineage, scores, AI evaluation findings, exports, audit log (the score trend)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/recalculate",
        "Edit KPIs, DW Schema, mappings (score the Data Warehouse again)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # Disabled checks (story 119).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/disabled-checks",
        "View lineage, scores, AI evaluation findings, exports, audit log (disabled checks)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/disabled-checks/{check_code}",
        "Disable score checks",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"reason": "Not applicable here"},
        setup=_set_up_data_warehouse,
        path_params={"check_code": lambda roles: "fact_has_grain"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/disabled-checks/{check_code}",
        "Disable score checks",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        setup=_set_up_disabled_check,
        path_params={"check_code": lambda roles: "fact_has_grain"},
    ),
    # AI review (story 122): any member reads the reviews; owners and editors run one (needs
    # the warehouse and an agent model).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations",
        "View lineage, scores, AI evaluation findings, exports, audit log (AI reviews)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations/report",
        "View lineage, scores, AI evaluation findings, exports, audit log (AI review report)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=ai_review_id,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations",
        "Edit KPIs, DW Schema, mappings (run an AI review)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=agent_model,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations/{review_id}/findings/{finding_id}/dismiss",
        "Edit KPIs, DW Schema, mappings (dismiss an AI review finding)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"reason": "Not a problem here"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations/{review_id}/findings/{finding_id}/restore",
        "Edit KPIs, DW Schema, mappings (restore an AI review finding)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/stars",
        "View lineage, scores, AI evaluation findings, exports, audit log (the star health cards)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    # Mapping sheet export (story 108).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-sheet",
        "Open Workspace content (the mapping sheet)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files/mapping-sheet",
        "Upload, edit, delete Workspace files (save the mapping sheet)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # Score report export (story 124).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/report",
        "View lineage, scores, AI evaluation findings, exports, audit log (the score report)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files/score-report",
        "Upload, edit, delete Workspace files (save the score report)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # Documentation pack export (story 128).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/documentation-pack",
        "Open Workspace content (the documentation pack)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files/documentation-pack",
        "Upload, edit, delete Workspace files (save the documentation pack)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
    ),
    # Source Systems (story 39). Changing a System Code is owner-only: the PATCH row
    # sends no code; tests/sources/test_source_systems.py covers the code change.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems",
        "Open Workspace content (list Source Systems)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems",
        "Create Source Systems",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"name": "CRM", "code": "crm"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}",
        "Open Workspace content (a Source System)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}",
        "Edit Source Schema enhancements & documents (a Source System's details)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {
            "version": 1,
            "description": "The core banking system",
            "business_owner": "Head of Retail",
        },
    ),
    # KPIs (stories 73, 74; §4.3 "Edit KPIs, DW Schema, mappings").
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis",
        "Open Workspace content (list KPIs)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpis",
        "Edit KPIs (document one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"name": "Customer count"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}",
        "Open Workspace content (a KPI)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}",
        "Edit KPIs (edit one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "unit": "customers"},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}/links",
        "Open Workspace content (a KPI's links)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/coverage",
        "Open Workspace content (how far the model supports the KPIs)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/linkable-columns",
        "Open Workspace content (the columns a KPI can link to)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}/links",
        "Edit KPIs (link one to DW columns)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "dw_column_ids": []},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}",
        "Edit KPIs (delete one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/suggestions",
        "Open Workspace content (rule-based KPI suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpis/suggestions/accept",
        "Edit KPIs (accept a suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"key": _suggestion_key(roles)},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpis/suggestions/dismiss",
        "Edit KPIs (dismiss a suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"key": _suggestion_key(roles)},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}/accept",
        "Edit KPIs (accept a suggested one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=suggested_kpi,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}/reject",
        "Edit KPIs (reject a suggested one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=suggested_kpi,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpis/{kpi_id}/feasibility",
        "Open Workspace content (a KPI's feasibility)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # Comments and mentions (stories 107, 125, 126; §4.3 "Comment": viewers too, admins not).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/comments",
        "Open Workspace content (list an object's comment threads)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        query={"object_type": "kpi", "object_id": "00000000-0000-0000-0000-000000000001"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/comments",
        "Comment (add a comment or reply)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        json=lambda roles: {
            "object_type": "kpi",
            "object_id": "00000000-0000-0000-0000-000000000001",
            "body": "Is this net of fees?",
            "mentions": [str(member_user(roles, "editor").id)],
        },
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/comments/{comment_id}/resolve",
        "Comment (resolve a thread)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/comments/{comment_id}/reopen",
        "Comment (reopen a thread)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # Files and documents (stories 64, 67): viewers download, editors upload.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files",
        "Open Workspace content (a Source System's file area)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files",
        "Upload, edit, delete Workspace files (upload)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        files=lambda roles: {"file": ("notes.md", b"# Notes", "text/markdown")},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files/data-dictionary",
        "Upload, edit, delete Workspace files (save the data dictionary)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=snapshot_id,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/download",
        "Open Workspace content (download a file)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # File areas (stories 163-165): viewers list, download and zip; editors edit.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files/download",
        "Open Workspace content (a Source System's file area as a zip)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files",
        "Open Workspace content (the Data Warehouse's file area)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files",
        "Upload, edit, delete Workspace files (upload to the Data Warehouse)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_set_up_data_warehouse,
        files=lambda roles: {"file": ("ddl.sql", b"select 1", "text/plain")},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/files/download",
        "Open Workspace content (the Data Warehouse's file area as a zip)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=_set_up_data_warehouse,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/content",
        "Open Workspace content (a text file's content)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/content",
        "Upload, edit, delete Workspace files (edit a text file)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"content": "# Edited"},
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/replace",
        "Upload, edit, delete Workspace files (replace a file)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        files=lambda roles: {"file": ("sad.md", b"# Replaced", "text/markdown")},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}",
        "Upload, edit, delete Workspace files (delete a file)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"file_id": deletable_file_id},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/documents/search",
        "Open Workspace content (search documents)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files",
        "Open Workspace content (every file area's files)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/suggestions",
        "Open Workspace content (suggested files)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files/suggestions",
        "Open Workspace content (a Source System's suggested files)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/suggestions/{suggestion_id}/download",
        "Open Workspace content (download a suggested file)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        path_params={"suggestion_id": file_suggestion_id},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/files/suggestions/{suggestion_id}/accept",
        "Upload, edit, delete Workspace files (accept a suggested file)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"suggestion_id": file_suggestion_id},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/files/suggestions/{suggestion_id}",
        "Upload, edit, delete Workspace files (reject a suggested file)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"suggestion_id": file_suggestion_id},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/search",
        "Open Workspace content (find files to mention)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/documents/reindex",
        "Upload, edit, delete Workspace files (re-index documents)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/documents/search/explain",
        "Open Workspace content (explain a document search)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/documents/index-status",
        "Open Workspace content (index status of documents)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/documents/{file_id}/reindex",
        "Upload, edit, delete Workspace files (re-index a document)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    # External links and document-to-object links (stories 65, 66): viewers read,
    # editors change (§4.3 "Upload, edit, delete Workspace files" and Source System edits).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/links",
        "Open Workspace content (a Source System's links)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/links",
        "Edit a Source System (link a page)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {
            "kind": "repo",
            "title": "Core repo",
            "url": "https://git.example.com/cbs",
        },
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/links/{source_link_id}",
        "Edit a Source System (edit a link)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"note": "Updated"},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/links/{source_link_id}",
        "Edit a Source System (remove a link)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/object-links",
        "Open Workspace content (a document's links)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/object-links",
        "Upload, edit, delete Workspace files (link a document)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"object_type": "table", "object_id": str(source_table_id(roles))},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/object-links/{object_type}/{object_id}",
        "Upload, edit, delete Workspace files (unlink a document)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"file_id": linked_file_id},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/objects/{object_type}/{object_id}/documents",
        "Open Workspace content (documents linked to a table)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # Background jobs (story 46). Members see every job of the Workspace; they cancel
    # their own, and only an owner cancels one somebody else started (the job here is
    # the owner's, so the owner is its creator and an editor is not).
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/jobs",
        "Open Workspace content (list jobs)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/jobs/{job_id}",
        "Open Workspace content (a job's status, progress and log)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/jobs/{job_id}/cancel",
        "Cancel a job (your own; anyone's is owner-only)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/jobs/{job_id}/answer",
        "Answer a paused job (only the member who started it)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"answer": "Use the invoices table."},
        path_params={"job_id": paused_job_id},
    ),
    # Connections (stories 40-43): owners only, including seeing them (host and user are
    # owner-only information). Nothing here connects anywhere that answers. Seeing one
    # (connection.view) works in an archived Workspace too; changing one does not.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/connection",
        "Create Connection, edit credentials (see a Connection, even archived)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        setup=save_a_connection_then_archive,
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/connection",
        "Create Connection, edit credentials",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: CONNECTION_BODY,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/connection/test",
        "Create Connection, edit credentials (test a Connection)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: CONNECTION_BODY,
    ),
    # Extraction (stories 45, 46): owners and editors run it (the job runs and fails
    # against a source that does not answer; starting it is what is checked). Every
    # member reads the Snapshots.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/extractions",
        "Run extraction / Schema Import / profiling",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=save_a_connection,
    ),
    # Profiling (stories 55-57): owners and editors run it, only owners switch top-N on
    # per table, every member reads the profiles.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/profiling",
        "Run extraction / Schema Import / profiling (profile tables)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"table_ids": [table_id(roles)]},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/tables/{table_id}/profile",
        "Open Workspace content (a table's profile)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/profiling/overview",
        "Open Workspace content (the Profiling page)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/profiling/growth",
        "Open Workspace content (the Profiling page's data growth)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/tables/{table_id}/columns/{column_id}/profile",
        "Open Workspace content (a column's profile)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "PUT",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/tables/{table_id}/profiling-settings",
        "Switch top-N value profiling on or off for a table",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"enabled": False},
    ),  # Schema Import (stories 47, 49-51): owners and editors download the template, validate
    # and upload, and ask for a Connection; every member sees the disabled features.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import/template",
        "Run extraction / Schema Import / profiling (the template)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import/helper-queries",
        "Run extraction / Schema Import / profiling (the helper queries)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"engine": "postgresql"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import/validate",
        "Run extraction / Schema Import / profiling (validate an upload)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        files=lambda roles: {"files": ("tables.csv", b"schema,table,kind\n", "text/csv")},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import/upload",
        "Run extraction / Schema Import / profiling (upload an import)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        files=lambda roles: {"files": ("tables.csv", b"schema,table,kind\n", "text/csv")},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import",
        "Open Workspace content (what an imported system cannot do)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/import/connection-requests",
        "Run extraction / Schema Import / profiling (ask for a Connection)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/data-dictionary",
        "Open Workspace content (the data dictionary as XLSX)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/snapshots",
        "Open Workspace content (list Snapshots)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/snapshots/{snapshot_id}",
        "Open Workspace content (a Snapshot's catalog)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/snapshots/{snapshot_id}/diff/{against_id}",
        "Open Workspace content (diff two Snapshots)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        path_params={"against_id": snapshot_id},
    ),
    # Source Schema browser (story 54): every member browses and searches it.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/schema",
        "Open Workspace content (the Source Schema)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/schema/search",
        "Open Workspace content (search the Source Schema)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    # Source enhancements (stories 61, 62): owners and editors.
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/tables/{table_id}",
        "Edit Source Schema enhancements (a table)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "tags": ["PII"]},
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/tables/{table_id}/columns/{column_id}",
        "Edit Source Schema enhancements (a column)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1, "is_sensitive": True},
    ),
    # Rename candidates and manual merges (story 52a): owners and editors decide; every
    # member sees the candidates.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/rename-candidates",
        "Open Workspace content (rename candidates)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/rename-candidates/{candidate_id}/confirm",
        "Edit Source Schema enhancements (confirm a rename)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/rename-candidates/{candidate_id}/reject",
        "Edit Source Schema enhancements (reject a rename)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/renames",
        "Edit Source Schema enhancements (merge a removed object into an added one)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {
            "object_type": "column",
            "removed_id": str((pair := rename_pair(roles))[1]),
            "added_id": str(pair[2]),
        },
    ),
    # PII review queue (stories 133-135; §4.3 "Review PII findings"): owners and editors.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-findings",
        "Review PII findings (the queue)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=snapshot_id,
    ),
    # The PII folder: any member reads the PII tab; owners and editors decide.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns",
        "Open Workspace content (the PII tab, names and ratios only)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
        setup=snapshot_id,
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns",
        "Review PII findings (add a column as PII by hand)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {
            "column_id": pii_column_id(roles, "rejected"),
            "category": "direct_identifier",
        },
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns/{column_id}/accept",
        "Review PII findings (accept)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"column_id": pii_column_id},
        json=lambda roles: {"category": "direct_identifier"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns/{column_id}/reject",
        "Review PII findings (reject)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"column_id": pii_column_id},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns/{column_id}/accept-rejected",
        "Review PII findings (accept a rejected column)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"column_id": lambda roles: pii_column_id(roles, "rejected")},
        json=lambda roles: {"category": "direct_identifier"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns/{column_id}/remove",
        "Review PII findings (remove PII)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"column_id": lambda roles: pii_column_id(roles, "accepted")},
        json=lambda roles: {},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-scans",
        "Review PII findings (Detect PII: value scan and AI detection)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"table_ids": [table_id(roles)]},
    ),
    # AI KPI suggestions per Source System (story 75): owners and editors start the job and
    # read its outcome.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/kpi-suggestions",
        "Edit KPIs (suggest KPIs with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=agent_model,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/kpi-suggestions",
        "Edit KPIs (the latest KPI suggestion job)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    # Cross-system KPI suggestions for the Data Warehouse (story 75), once the Workspace has
    # two Source Systems or a DW model.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/kpi-suggestions",
        "Edit KPIs (suggest cross-system KPIs with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_two_systems,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/kpi-suggestions",
        "Edit KPIs (the latest cross-system KPI suggestion job)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    # Auto-link (#697): owners and editors start the job (needs an agent model and Core or
    # Mart tables), read its outcome and decide the waiting link suggestions.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpi-auto-link",
        "Edit KPIs (Auto-link KPIs with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"scope": "all"},
        setup=mapping_draft_ready,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpi-auto-link",
        "Edit KPIs (the latest Auto-link job)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions",
        "Edit KPIs (the waiting link suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/accept-all",
        "Edit KPIs (accept all link suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/{kpi_id}/accept",
        "Edit KPIs (accept a link suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"version": 1},
        setup=_link_suggestion,
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/{kpi_id}",
        "Edit KPIs (reject a link suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_link_suggestion,
    ),
    # DW generation (story 88, #678): owners and editors start a Layer's run or one table's
    # (needs the warehouse and an agent model), read its state and decide its suggestions.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/generation/{layer}",
        "Edit KPIs, DW Schema, mappings (generate a Layer with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=agent_model,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/generation/{layer}",
        "Edit KPIs, DW Schema, mappings (a Layer's latest generation run)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions",
        "Edit KPIs, DW Schema, mappings (a Layer's DW suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"layer": "core"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions/{suggestion_id}/accept",
        "Edit KPIs, DW Schema, mappings (accept a DW suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions/{suggestion_id}/reject",
        "Edit KPIs, DW Schema, mappings (reject a DW suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions",
        "Edit KPIs, DW Schema, mappings (a run's skipped actions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"source": "dw_generation", "layer": "core"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions/dismiss",
        "Edit KPIs, DW Schema, mappings (dismiss a run's skipped actions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"source": "dw_generation", "layer": "core"},
    ),
    # Mapping drafts (story 101, #680): owners and editors start a Layer's run or some tables'
    # (needs the warehouse and an agent model), read its state and decide its suggestions.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-drafts/{layer}",
        "Edit KPIs, DW Schema, mappings (draft a Layer's mappings with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=mapping_draft_ready,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-drafts/{layer}",
        "Edit KPIs, DW Schema, mappings (a Layer's latest mapping draft)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions",
        "Edit KPIs, DW Schema, mappings (a Layer's mapping suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"layer": "core"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions/{suggestion_id}/accept",
        "Edit KPIs, DW Schema, mappings (accept a mapping suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"suggestion_id": mapping_suggestion_id},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions/{suggestion_id}/reject",
        "Edit KPIs, DW Schema, mappings (reject a mapping suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        path_params={"suggestion_id": mapping_suggestion_id},
    ),
    # Relationship inference (stories 58, 59): owners and editors run it (needs a Snapshot)
    # and decide; every member reads the relationships.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationship-inference",
        "Run extraction / Schema Import / profiling (infer relationships)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=snapshot_id,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationships",
        "Open Workspace content (the inferred relationships)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    # The Source System dashboard (story 63): every member reads the counts.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/summary",
        "Open Workspace content (the Source System dashboard)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationships/{relationship_id}/accept",
        "Edit Source Schema enhancements & documents (accept a relationship)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationships/{relationship_id}/reject",
        "Edit Source Schema enhancements & documents (reject a relationship)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    # Manually added relationships and delete (story 59a): owners and editors. The setup
    # resets the stand-in pair to suggested, so every allowed role can add it again.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationships",
        "Edit Source Schema enhancements & documents (add a relationship by hand)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=relationship_id,
        json=lambda roles: _stand_in_pair(roles),
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/relationships/{relationship_id}",
        "Edit Source Schema enhancements & documents (delete a relationship)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    # Data catalog suggestions (§6.19): owners and editors run the job (who may also ask the
    # assistant; it needs a Snapshot) and review; viewers get 403 on all of it.
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions",
        "Edit Source Schema enhancements & documents (suggest catalog entries with the AI)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=_catalog_suggestions_ready,
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions",
        "Edit Source Schema enhancements & documents (the latest catalog suggestion run)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions/items",
        "Edit Source Schema enhancements & documents (list catalog suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions/accept",
        "Edit Source Schema enhancements & documents (accept catalog suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"ids": [catalog_suggestion_id(roles)]},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions/accept-all",
        "Edit Source Schema enhancements & documents (accept every pending catalog suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"table_id": str(table_id(roles))},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions/accept-edited",
        "Edit Source Schema enhancements & documents (edit and accept a catalog suggestion)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"id": catalog_suggestion_id(roles), "value": "Edited rows."},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/catalog-suggestions/reject",
        "Edit Source Schema enhancements & documents (reject catalog suggestions)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        json=lambda roles: {"ids": [catalog_suggestion_id(roles)]},
    ),
    # Workspace PII rules (story 136; §6.12): owners only.
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/pii-rules",
        "Manage PII rules (list)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/pii-rules",
        "Manage PII rules (add a custom rule)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {
            "name": f"r_{uuid.uuid4().hex[:12]}",
            "keywords": ["emp_no"],
            "category": "direct_identifier",
        },
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/pii-rules/{rule_id}",
        "Manage PII rules (edit a custom rule)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"confidence": 0.9},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/pii-rules/{rule_id}",
        "Manage PII rules (delete a custom rule)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "PATCH",
        "/api/v1/workspaces/{workspace_id}/pii-rules/built-in/{rule_id}",
        "Manage PII rules (switch a built-in rule)",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        json=lambda roles: {"enabled": False},
        path_params={"rule_id": lambda roles: "email"},
    ),
    # Soft deletes (spec §7): owners delete, see what goes with it and confirm.
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}",
        "Delete Source Systems or DW tables (soft, then confirm): soft-delete a system",
        workspace(admin=False, owner=True, editor=False, viewer=False),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/deleted",
        "Open Workspace content (the deleted list)",
        workspace(admin=False, owner=True, editor=True, viewer=True),
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/deleted/systems/{system_id}",
        "Delete Source Systems or DW tables (soft, then confirm): what a purge takes",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        path_params={"system_id": _deleted_system_id},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/deleted/systems/{system_id}",
        "Delete Source Systems or DW tables (soft, then confirm): purge a system",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        path_params={"system_id": _deleted_system_id},
    ),
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/deleted/tables/{dw_table_id}",
        "Delete Source Systems or DW tables (soft, then confirm): what a purge takes",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        path_params={"dw_table_id": _deleted_dw_table_id},
    ),
    Row(
        "DELETE",
        "/api/v1/workspaces/{workspace_id}/deleted/tables/{dw_table_id}",
        "Delete Source Systems or DW tables (soft, then confirm): purge a table",
        workspace(admin=False, owner=True, editor=False, viewer=False),
        path_params={"dw_table_id": _deleted_dw_table_id},
    ),
]


PII_REVIEW_TABS = [
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/pii-columns",
        f"Review PII findings (read the {tab} tab)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        setup=snapshot_id,
        query={"tab": tab},
    )
    for tab in ("suggested", "accepted", "rejected")
]
"""The PII folder's review tabs: the same endpoint as its PII tab (one row in ``ROWS``),
asked for another tab, so they are checked apart (``pii.view_review``)."""


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("row", PII_REVIEW_TABS, ids=lambda row: row.matrix)
def test_the_pii_review_tabs_follow_the_matrix(row: Row, role: Role, roles: RoleClients):
    response = send(row, role, roles)

    assert outcome_of(response.status_code) == row.expect[role], response.text[:300]


KPI_REVIEW = Row(
    "GET",
    "/api/v1/workspaces/{workspace_id}/kpis",
    "Review KPIs (read the suggested and rejected KPIs)",
    workspace(admin=False, owner=True, editor=True, viewer=False),
    query={"review": "all"},
)
"""The KPIs folder's review tabs: the same endpoint as its KPIs tab, asked for every review
state, so they are checked apart (``kpi.view_review``)."""


@pytest.mark.parametrize("role", ROLES)
def test_the_kpi_review_tabs_follow_the_matrix(role: Role, roles: RoleClients):
    response = send(KPI_REVIEW, role, roles)

    assert outcome_of(response.status_code) == KPI_REVIEW.expect[role], response.text[:300]


AUTO_LINK_SKIPPED = [
    Row(
        "GET",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions",
        "Edit KPIs (Auto-link's skipped KPIs)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"source": "auto_link", "layer": "kpi"},
    ),
    Row(
        "POST",
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions/dismiss",
        "Edit KPIs (dismiss Auto-link's skipped KPIs)",
        workspace(admin=False, owner=True, editor=True, viewer=False),
        query={"source": "auto_link", "layer": "kpi"},
    ),
]
"""The Link suggestions tab's Skipped list: the same endpoints as the DW tabs' (one row each in
``ROWS``), for Auto-link's scope, which ``kpi.edit`` guards."""


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("row", AUTO_LINK_SKIPPED, ids=lambda row: row.matrix)
def test_auto_link_skipped_follows_the_matrix(row: Row, role: Role, roles: RoleClients):
    response = send(row, role, roles)

    assert outcome_of(response.status_code) == row.expect[role], response.text[:300]


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("row", ROWS, ids=str)
def test_each_role_gets_what_the_matrix_says(row: Row, role: Role, roles: RoleClients):
    response = send(row, role, roles)

    expected = row.expect[role]
    assert outcome_of(response.status_code) == expected, (
        f"{row} as {role} ({row.matrix}): expected {expected.value}, "
        f"got {response.status_code}: {response.text[:300]}"
    )


def test_every_registered_route_has_a_row(app: FastAPI):
    missing = registered_routes(app) - {row.key for row in ROWS}
    assert not missing, (
        "These routes have no row in the permission suite. Add one per route to ROWS in "
        f"tests/authz/test_permission_matrix.py, from the spec's §4.3 matrix:\n{describe(missing)}"
    )


def test_every_row_is_a_registered_route(app: FastAPI):
    stale = {row.key for row in ROWS} - registered_routes(app)
    assert not stale, f"These rows match no registered route:\n{describe(stale)}"


def test_each_endpoint_has_one_row_covering_every_role():
    duplicated = [key for key, count in Counter(row.key for row in ROWS).items() if count > 1]
    assert not duplicated, f"Endpoints with more than one row:\n{describe(duplicated)}"
    incomplete = [str(row) for row in ROWS if set(row.expect) != set(ROLES)]
    assert not incomplete, f"Rows that miss a role: {incomplete}"
