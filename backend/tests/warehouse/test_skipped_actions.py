"""A run's skipped actions: the latest list per workspace, source and Layer, and its dismiss
(#702)."""

from __future__ import annotations

import uuid

import pytest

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


def service(roles: RoleClients) -> SkippedActionService:
    state = roles.app.state
    clock = state.services.clock
    return SkippedActionService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    )


def store(roles: RoleClients, skips, source="dw_generation", layer="core") -> None:
    service(roles).replace(roles.workspace_id, source, layer, skips)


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


def link(kpi_id: uuid.UUID | None, name: str, reason: str = "No column") -> SkippedAction:
    return SkippedAction("link_kpi", name, reason, object_id=kpi_id)


def test_replace_objects_keeps_the_other_rows_after_them_and_drops_dismissed_ones(
    roles: RoleClients,
):
    first, second, third = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    scope = {"source": "auto_link", "layer": "kpi"}
    store(roles, [link(first, "Total"), link(second, "Mix"), link(None, "kpi-1")], **scope)

    # A rename keeps the row matched by id; the loose row is matched by its target.
    service(roles).replace_objects(
        roles.workspace_id,
        "auto_link",
        "kpi",
        [first],
        [link(first, "Total renamed", "Again"), link(None, "kpi-1", "Again")],
    )

    items = roles.client("editor").get(url(roles, **scope)).json()["items"]
    assert [(i["target"], i["reason"]) for i in items] == [
        ("Mix", "No column"),
        ("Total renamed", "Again"),
        ("kpi-1", "Again"),
    ]
    assert dismiss(roles, **scope).status_code == 204
    service(roles).replace_objects(roles.workspace_id, "auto_link", "kpi", [third], [])
    store(roles, [], **scope)  # nothing dismissed comes back
    assert targets(roles, **scope) == []


def test_two_kpis_with_one_name_are_two_rows(roles: RoleClients):
    first, second = uuid.uuid4(), uuid.uuid4()
    store(roles, [link(first, "Total"), link(second, "Total")], source="auto_link", layer="kpi")

    service(roles).replace_objects(roles.workspace_id, "auto_link", "kpi", [first], [])

    assert targets(roles, source="auto_link", layer="kpi") == ["Total"]


def test_a_source_reads_only_its_own_layers(roles: RoleClients):
    for source, layer in (("auto_link", "core"), ("mapping", "kpi"), ("dw_generation", "kpi")):
        refused = roles.client("editor").get(url(roles, source=source, layer=layer))
        assert refused.status_code == 422, (source, layer)
        assert refused.json()["error"]["code"] == "invalid_skipped_scope"
        assert dismiss(roles, source=source, layer=layer).status_code == 422


def test_a_viewer_can_neither_read_nor_dismiss_auto_link_skips(roles: RoleClients):
    viewer = roles.client("viewer")

    assert viewer.get(url(roles, source="auto_link", layer="kpi")).status_code == 403
    assert dismiss(roles, "viewer", source="auto_link", layer="kpi").status_code == 403


def test_an_unknown_source_is_a_value_error(roles: RoleClients):
    with pytest.raises(ValueError, match="nowhere/core"):
        service(roles).replace(roles.workspace_id, "nowhere", "core", [])  # type: ignore[arg-type]
