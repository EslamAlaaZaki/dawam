"""A run's skipped actions: the latest list per workspace, source and Layer, and its dismiss
(#702)."""

from __future__ import annotations

from dawam.modules.warehouse.skipped_actions import SkippedAction, SkippedActionService
from dawam.modules.workspaces import WorkspaceService
from tests.roles import RoleClients

SKIP = SkippedAction("update_column", "core.dim_customer.email", "The member edited it")
OTHER = SkippedAction("remove_index", "core.dim_customer", "A DAWAM index")


def url(roles: RoleClients, source="dw_generation", layer="core") -> str:
    return (
        f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse/skipped-actions"
        f"?source={source}&layer={layer}"
    )


def store(roles: RoleClients, skips, source="dw_generation", layer="core") -> None:
    state = roles.app.state
    clock = state.services.clock
    SkippedActionService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    ).replace(roles.workspace_id, source, layer, skips)


def targets(roles: RoleClients, **scope) -> list[str]:
    response = roles.client("editor").get(url(roles, **scope))
    assert response.status_code == 200, response.text
    return [i["target"] for i in response.json()["items"]]


def dismiss(roles: RoleClients, role="owner", **scope):
    return roles.client(role).post(url(roles, **scope).replace("?", "/dismiss?"))


def test_a_run_replaces_the_previous_skips_of_its_source_and_layer(roles: RoleClients):
    store(roles, [SKIP, OTHER])
    store(roles, [OTHER], source="mapping")
    assert targets(roles) == ["core.dim_customer.email", "core.dim_customer"]

    store(roles, [OTHER])

    assert targets(roles) == ["core.dim_customer"]
    assert targets(roles, source="mapping") == ["core.dim_customer"]
    assert targets(roles, layer="mart") == []


def test_dismiss_hides_the_list_for_everyone_until_a_run_skips_again(roles: RoleClients):
    store(roles, [SKIP])
    assert dismiss(roles, "editor").status_code == 204

    assert targets(roles) == []
    assert roles.client("owner").get(url(roles)).json()["items"] == []

    store(roles, [OTHER])
    assert targets(roles) == ["core.dim_customer"]


def test_a_run_with_no_skips_clears_the_list(roles: RoleClients):
    store(roles, [SKIP], source="auto_link", layer="kpi")
    store(roles, [], source="auto_link", layer="kpi")

    assert targets(roles, source="auto_link", layer="kpi") == []
