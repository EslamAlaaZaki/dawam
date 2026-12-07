"""What locks once the Data Warehouse has tables: the System Code, the target platform and the
staging audit names (spec §6.9, stories 87), through the HTTP API."""

from __future__ import annotations

import uuid

import pytest

from tests.roles import RoleClients
from tests.warehouse.test_staging_generation import (
    add_system,
    base,
    generate,
    query,
    seed,
)

CUSTOMER = [("id", "integer"), ("name", "varchar(40)")]


@pytest.fixture
def warehouse(roles: RoleClients) -> RoleClients:
    response = roles.client("editor").post(base(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    return roles


def staged_system(roles: RoleClients) -> uuid.UUID:
    system = add_system(roles)
    seed(roles, system, "public", {"customers": CUSTOMER})
    assert generate(roles).status_code == 200
    return system


def test_a_staged_system_cannot_change_its_code(warehouse: RoleClients):
    system = staged_system(warehouse)
    systems = f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{system}"
    opened = warehouse.client("owner").get(systems).json()
    assert opened["code_locked"] is True
    version = opened["version"]

    response = warehouse.client("owner").patch(systems, json={"version": version, "code": "crm2"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "system_code_locked"
    [code] = query(warehouse, "select code from source_systems")[0]
    assert code == "crm"


def test_the_code_change_route_is_gone(warehouse: RoleClients):
    system = add_system(warehouse)

    response = warehouse.client("owner").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{system}/code-change",
        json={"code": "crm2"},
    )

    assert response.status_code == 404


def test_a_system_without_staging_changes_its_code_directly(warehouse: RoleClients):
    system = add_system(warehouse)
    systems = f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{system}"
    opened = warehouse.client("owner").get(systems).json()
    assert opened["code_locked"] is False
    version = opened["version"]

    response = warehouse.client("owner").patch(systems, json={"version": version, "code": "crm2"})

    assert response.status_code == 200, response.text


def test_a_warehouse_with_tables_cannot_change_platform(warehouse: RoleClients):
    staged_system(warehouse)
    version = warehouse.client("owner").get(base(warehouse)).json()["version"]

    response = warehouse.client("owner").patch(
        base(warehouse), json={"version": version, "target_platform": "oracle"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "platform_locked"
    assert warehouse.client("owner").get(base(warehouse)).json()["target_platform"] == "postgresql"


def test_a_warehouse_with_only_kpi_formulas_cannot_change_platform(warehouse: RoleClients):
    created = warehouse.client("owner").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/kpis",
        json={"name": "Revenue", "formula_sql": "SELECT 1"},
    )
    assert created.status_code == 201, created.text
    version = warehouse.client("owner").get(base(warehouse)).json()["version"]

    response = warehouse.client("owner").patch(
        base(warehouse), json={"version": version, "target_platform": "oracle"}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "platform_locked"


def test_the_platform_change_and_mapping_import_routes_are_gone(warehouse: RoleClients):
    owner = warehouse.client("owner")

    changed = owner.post(f"{base(warehouse)}/platform-change", json={"target_platform": "oracle"})
    imported = owner.post(
        f"{base(warehouse)}/mapping-sheet/import",
        files={"file": ("sheet.xlsx", b"x", "application/octet-stream")},
    )

    assert changed.status_code == 404
    assert imported.status_code == 404


@pytest.mark.parametrize("rule", ["load_ts_column", "source_system_column"])
def test_a_staging_audit_name_cannot_change_once_staging_tables_exist(
    warehouse: RoleClients, rule: str
):
    staged_system(warehouse)
    current = warehouse.client("editor").get(base(warehouse)).json()

    response = warehouse.client("editor").patch(
        base(warehouse),
        json={
            "version": current["version"],
            "naming_rules": current["naming_rules"] | {rule: "etl_renamed"},
        },
    )

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "audit_names_in_use"
    assert error["details"]["fields"] == [f"naming_rules.{rule}"]
