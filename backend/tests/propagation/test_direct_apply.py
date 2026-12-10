"""UI edits and deletes apply downstream directly (spec §6.10, stories 53, 113, 113a; #727).

Each row of the rule table, applied at once through the HTTP API: rename, type change,
now nullable, now NOT NULL, column or table deleted. Nothing is proposed and nothing waits
for review; Activity records what was applied. Core and Mart are built with the model
editor; Staging comes from a seeded Source Schema.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.orm import Session

from dawam.modules.warehouse import StructuralChange
from tests.kpis.test_kpis import kpis_path
from tests.roles import RoleClients
from tests.warehouse.test_staging_generation import add_system, columns_of, generate, seed
from tests.warehouse.test_staging_generation import staging_tables as staging


def dw(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/data-warehouse"


@pytest.fixture
def warehouse(roles: RoleClients) -> RoleClients:
    response = roles.client("editor").post(dw(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    return roles


def table(roles: RoleClients, name: str, layer: str, kind="dimension") -> dict:
    body = {"layer": layer, "name": name, "kind": kind}
    if kind == "fact":
        body |= {"grain": "One row per sale", "fact_type": "transactional"}
    response = roles.client("editor").post(f"{dw(roles)}/tables", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def column(roles: RoleClients, table_id: str, name: str, data_type=None, **extra) -> dict:
    body = {"name": name, "data_type": data_type or {"type": "string", "length": 40}}
    body |= {"role": "attribute"} | extra
    response = roles.client("editor").post(f"{dw(roles)}/tables/{table_id}/columns", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def map_column(roles: RoleClients, target: dict, sql: str, mapping_type="direct") -> dict:
    response = roles.client("editor").put(
        f"{dw(roles)}/tables/{target['table_id']}/mapping/columns/{target['id']}",
        json={"version": 0, "mapping_type": mapping_type, "sql_expression": sql},
    )
    assert response.status_code == 200, response.text
    return response.json()


def edit_column(roles: RoleClients, target: dict, **changes):
    current = get_column(roles, target)
    response = roles.client("editor").patch(
        f"{dw(roles)}/tables/{target['table_id']}/columns/{target['id']}",
        json={"version": current["version"], **changes},
    )
    assert response.status_code == 200, response.text
    return response.json()


def get_column(roles: RoleClients, target: dict) -> dict:
    response = roles.client("viewer").get(f"{dw(roles)}/tables/{target['table_id']}")
    assert response.status_code == 200, response.text
    return next(c for c in response.json()["columns"] if c["id"] == target["id"])


def mapping_sql(roles: RoleClients, target: dict) -> tuple[str, str]:
    response = roles.client("viewer").get(f"{dw(roles)}/tables/{target['table_id']}/mapping")
    assert response.status_code == 200, response.text
    found = next(c for c in response.json()["columns"] if c["column_id"] == target["id"])
    return found["mapping_type"], found["sql_expression"]


def branches(roles: RoleClients, target: dict) -> list[dict]:
    response = roles.client("viewer").get(f"{dw(roles)}/tables/{target['id']}/mapping")
    assert response.status_code == 200, response.text
    return response.json()["branches"]


def kpi(roles: RoleClients, name: str, sql: str, links: list[dict] = ()) -> dict:
    response = roles.client("editor").post(
        kpis_path(roles), json={"name": name, "formula_sql": sql}
    )
    assert response.status_code == 201, response.text
    created = response.json()
    if links:
        linked = roles.client("editor").put(
            f"{kpis_path(roles)}/{created['id']}/links",
            json={"version": created["version"], "dw_column_ids": [c["id"] for c in links]},
        )
        assert linked.status_code == 200, linked.text
    return created


def get_kpi(roles: RoleClients, found: dict) -> dict:
    response = roles.client("viewer").get(f"{kpis_path(roles)}/{found['id']}")
    assert response.status_code == 200, response.text
    return response.json()


def flags(roles: RoleClients, target: dict) -> list[str]:
    return [f["code"] for f in get_column(roles, target)["review_flags"]]


def preview(roles: RoleClients, target: dict, **proposed) -> list[dict]:
    """The edit confirm's list for a proposed column edit, or a table's when ``target`` is one."""
    path = (
        f"{dw(roles)}/tables/{target['table_id']}/columns/{target['id']}/edit-impact"
        if "table_id" in target
        else f"{dw(roles)}/tables/{target['id']}/edit-impact"
    )
    response = roles.client("editor").post(path, json=proposed)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def change_sets(roles: RoleClients) -> list[dict]:
    response = roles.client("viewer").get(f"/api/v1/workspaces/{roles.workspace_id}/change-sets")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def activity(roles: RoleClients) -> list[dict]:
    response = roles.client("viewer").get(f"/api/v1/workspaces/{roles.workspace_id}/activity")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def problems(roles: RoleClients, code: str) -> list[dict]:
    response = roles.client("viewer").get(f"{dw(roles)}/validation")
    assert response.status_code == 200, response.text
    return [p for p in response.json()["problems"] if p["code"] == code]


def delete_column(roles: RoleClients, target: dict) -> None:
    response = roles.client("editor").delete(
        f"{dw(roles)}/tables/{target['table_id']}/columns/{target['id']}"
    )
    assert response.status_code == 204, response.text


def impact(roles: RoleClients, target: dict) -> list[dict]:
    path = (
        f"{dw(roles)}/tables/{target['table_id']}/columns/{target['id']}/delete-impact"
        if "table_id" in target
        else f"{dw(roles)}/tables/{target['id']}/delete-impact"
    )
    response = roles.client("viewer").get(path)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def listed(items: list[dict]) -> list[tuple[str, str, str, str]]:
    return [(i["layer"], i["action"], i["label"], i["reason"]) for i in items]


@pytest.fixture
def model(warehouse: RoleClients) -> dict:
    """Core ``dim_customer`` (customer_name, email, segment) feeding Mart ``dim_customer_m``
    (customer_name and segment mapped direct, email_domain derived from email), and a KPI
    over the Mart."""
    core = table(warehouse, "dim_customer", "core")
    mart = table(warehouse, "dim_customer_m", "mart")
    found = {
        "core": core,
        "mart": mart,
        "name": column(warehouse, core["id"], "customer_name"),
        "email": column(warehouse, core["id"], "email", is_nullable=False),
        "segment": column(warehouse, core["id"], "segment", {"type": "string", "length": 10}),
        "name_m": column(warehouse, mart["id"], "customer_name"),
        "domain_m": column(warehouse, mart["id"], "email_domain", is_nullable=False),
        "segment_m": column(
            warehouse, mart["id"], "segment", {"type": "string", "length": 10}, is_nullable=False
        ),
    }
    map_column(warehouse, found["name_m"], "dim_customer.customer_name")
    map_column(warehouse, found["domain_m"], "SPLIT_PART(dim_customer.email, '@', 2)", "derived")
    map_column(warehouse, found["segment_m"], "dim_customer.segment")
    found["kpi"] = kpi(
        warehouse,
        "Customers",
        "SELECT COUNT(DISTINCT m.customer_name) FROM dim_customer_m AS m",
        [found["name_m"]],
    )
    return found


# -- rename -------------------------------------------------------------------------------


def test_a_rename_renames_direct_copies_and_rewrites_mappings_and_kpis_at_once(model, warehouse):
    edit_column(warehouse, model["name"], name="full_name")

    assert get_column(warehouse, model["name_m"])["name"] == "full_name"
    assert mapping_sql(warehouse, model["name_m"]) == ("direct", "dim_customer.full_name")
    assert get_kpi(warehouse, model["kpi"])["formula_sql"] == (
        "SELECT COUNT(DISTINCT m.full_name) FROM dim_customer_m AS m"
    )
    assert problems(warehouse, "broken_reference") == []
    assert change_sets(warehouse) == []  # nothing is proposed, nothing waits for review
    verbs = [(a["verb"], a["object_label"]) for a in activity(warehouse)]
    assert ("dw_column.updated", "full_name") in verbs
    assert ("kpi.updated", "Customers") in verbs


def test_a_table_rename_rewrites_mappings_branches_and_kpi_formulas(model, warehouse):
    branch = warehouse.client("editor").post(
        f"{dw(warehouse)}/tables/{model['mart']['id']}/mapping/branches",
        json={
            "name": "All",
            "driving_input": "dim_customer AS c",
            "filters": "c.segment <> 'x' AND dim_customer.email IS NOT NULL",
        },
    )
    assert branch.status_code == 201, branch.text
    over_core = kpi(warehouse, "Segments", "SELECT COUNT(*) FROM dim_customer")
    current = warehouse.client("viewer").get(f"{dw(warehouse)}/tables/{model['core']['id']}")

    response = warehouse.client("editor").patch(
        f"{dw(warehouse)}/tables/{model['core']['id']}",
        json={"version": current.json()["version"], "name": "dim_client"},
    )
    assert response.status_code == 200, response.text

    assert mapping_sql(warehouse, model["domain_m"]) == (
        "derived",
        "SPLIT_PART(dim_client.email, '@', 2)",
    )
    [rewritten] = branches(warehouse, model["mart"])
    assert rewritten["driving_input"] == "dim_client AS c"
    assert rewritten["filters"] == "c.segment <> 'x' AND dim_client.email IS NOT NULL"
    assert get_kpi(warehouse, over_core)["formula_sql"] == "SELECT COUNT(*) FROM dim_client"
    assert get_column(warehouse, model["name_m"])["name"] == "customer_name"  # columns only
    assert problems(warehouse, "broken_reference") == []


# -- type change --------------------------------------------------------------------------


def test_a_type_change_retypes_direct_copies_and_stores_no_flag_on_derived_columns(
    model, warehouse
):
    edit_column(warehouse, model["segment"], data_type={"type": "string", "length": 50})
    edit_column(warehouse, model["email"], data_type={"type": "text"})

    assert get_column(warehouse, model["segment_m"])["data_type"]["length"] == 50
    assert flags(warehouse, model["domain_m"]) == []
    assert flags(warehouse, model["segment_m"]) == []
    assert change_sets(warehouse) == []


# -- nullability --------------------------------------------------------------------------


def test_now_nullable_makes_direct_copies_nullable_and_stores_no_flag_on_derived(model, warehouse):
    edit_column(warehouse, model["segment"], is_nullable=False)
    edit_column(warehouse, model["segment"], is_nullable=True)
    edit_column(warehouse, model["email"], is_nullable=True)

    assert get_column(warehouse, model["segment_m"])["is_nullable"] is True
    assert flags(warehouse, model["domain_m"]) == []
    assert get_column(warehouse, model["domain_m"])["is_nullable"] is False
    assert change_sets(warehouse) == []


def test_now_not_null_changes_nothing_downstream(model, warehouse):
    before = get_column(warehouse, model["name_m"])

    edit_column(warehouse, model["name"], is_nullable=False)

    assert get_column(warehouse, model["name_m"]) == before


# -- column or table deleted --------------------------------------------------------------


@pytest.fixture
def segments(model, warehouse) -> dict:
    """Mart ``fct_revenue_by_segment`` joins the Core ``dim_customer`` on ``segment``, and a
    KPI links the Mart copy of ``segment``."""
    fact = table(warehouse, "fct_revenue_by_segment", "mart", "fact")
    branch = warehouse.client("editor").post(
        f"{dw(warehouse)}/tables/{fact['id']}/mapping/branches",
        json={
            "name": "All",
            "driving_input": "dim_customer AS c",
            "joins": "JOIN dim_customer AS d ON d.segment = c.segment",
        },
    )
    assert branch.status_code == 201, branch.text
    revenue = kpi(
        warehouse,
        "Revenue by customer segment",
        "SELECT COUNT(*) FROM dim_customer_m GROUP BY segment",
        [model["segment_m"]],
    )
    return {"fact": fact, "kpi": revenue}


def test_the_delete_confirm_lists_what_the_delete_does_and_changes_nothing(
    model, segments, warehouse
):
    items = impact(warehouse, model["segment"])

    assert listed(items) == [
        ("mart", "unmap", "mart.dim_customer_m.segment", "direct copy: kept, mapping removed"),
        ("mart", "unmap", "mart.fct_revenue_by_segment", "its join reads it; mapping removed"),
        ("kpi", "not_linked", "Revenue by customer segment", "links and formula removed"),
    ]
    assert mapping_sql(warehouse, model["segment_m"]) == ("direct", "dim_customer.segment")
    assert impact(warehouse, model["domain_m"]) == []  # nothing reads it


def test_a_column_delete_unmaps_readers_keeps_direct_copies_and_unlinks_kpis(
    model, segments, warehouse
):
    delete_column(warehouse, model["segment"])

    assert mapping_sql(warehouse, model["segment_m"]) == ("unmapped", "")
    assert get_column(warehouse, model["segment_m"])["name"] == "segment"  # kept
    assert branches(warehouse, segments["fact"]) == []
    found = get_kpi(warehouse, segments["kpi"])
    assert (found["link_status"], found["formula_sql"]) == ("not_linked", None)
    untouched = get_kpi(warehouse, model["kpi"])
    assert (untouched["link_count"], untouched["formula_sql"]) == (1, model["kpi"]["formula_sql"])
    assert problems(warehouse, "broken_reference") == []
    assert change_sets(warehouse) == []


def test_a_derived_reader_is_unmapped_when_its_input_is_deleted(model, warehouse):
    delete_column(warehouse, model["email"])

    assert mapping_sql(warehouse, model["domain_m"]) == ("unmapped", "")
    assert get_column(warehouse, model["domain_m"])["name"] == "email_domain"


def test_a_table_delete_unmaps_what_reads_it_and_unlinks_kpis(model, segments, warehouse):
    expected = impact(warehouse, model["core"])
    assert {(i["action"], i["label"]) for i in expected} >= {
        ("unmap", "mart.dim_customer_m.customer_name"),
        ("unmap", "mart.dim_customer_m.email_domain"),
        ("unmap", "mart.fct_revenue_by_segment"),
        ("not_linked", "Customers"),
        ("not_linked", "Revenue by customer segment"),
    }

    response = warehouse.client("editor").delete(f"{dw(warehouse)}/tables/{model['core']['id']}")
    assert response.status_code == 204, response.text

    for target in ("name_m", "domain_m", "segment_m"):
        assert mapping_sql(warehouse, model[target])[0] == "unmapped"
    unlinked = get_kpi(warehouse, model["kpi"])
    assert (unlinked["link_count"], unlinked["formula_sql"]) == (0, None)


# -- through every Layer, and after a Snapshot ---------------------------------------------


@pytest.fixture
def layered(warehouse: RoleClients) -> dict:
    """Staging ``stg_crm_public_customers`` (id, name) feeding Core ``dim_customer.name``
    feeding Mart ``dim_customer_m.name``, and a KPI over the Mart."""
    system = add_system(warehouse)
    ids = seed(
        warehouse, system, "public", {"customers": [("id", "integer"), ("name", "varchar(40)")]}
    )
    assert generate(warehouse).status_code == 200
    stg = staging(warehouse)["stg_crm_public_customers"]
    core = table(warehouse, "dim_customer", "core")
    mart = table(warehouse, "dim_customer_m", "mart")
    name = column(warehouse, core["id"], "name")
    name_m = column(warehouse, mart["id"], "name")
    map_column(warehouse, name, "stg_crm_public_customers.name")
    map_column(warehouse, name_m, "dim_customer.name")
    names = kpi(warehouse, "Names", "SELECT COUNT(DISTINCT name) FROM dim_customer_m")
    return {
        "system": system,
        "ids": ids,
        "stg": stg,
        "stg_name": columns_of(warehouse, stg)["name"] | {"table_id": stg["id"]},
        "name": name,
        "name_m": name_m,
        "kpi": names,
    }


def test_a_staging_rename_travels_through_core_mart_and_kpis(layered, warehouse):
    edit_column(warehouse, layered["stg_name"], name="customer_name")

    assert get_column(warehouse, layered["name"])["name"] == "customer_name"
    assert mapping_sql(warehouse, layered["name"]) == (
        "direct",
        "stg_crm_public_customers.customer_name",
    )
    assert get_column(warehouse, layered["name_m"])["name"] == "customer_name"
    assert mapping_sql(warehouse, layered["name_m"]) == ("direct", "dim_customer.customer_name")
    assert get_kpi(warehouse, layered["kpi"])["formula_sql"] == (
        "SELECT COUNT(DISTINCT customer_name) FROM dim_customer_m"
    )
    assert problems(warehouse, "broken_reference") == []


def test_a_measure_appearing_in_the_mart_re_points_its_kpis_at_once(warehouse):
    measure = {"type": "decimal", "precision": 18, "scale": 2}
    fact = table(warehouse, "fact_sales", "core", "fact")
    amount = column(warehouse, fact["id"], "amount", measure, role="measure", additivity="additive")
    revenue = kpi(warehouse, "Revenue", "SELECT SUM(fact_sales.amount) FROM fact_sales", [amount])
    mart = table(warehouse, "fact_sales_m", "mart", "fact")
    amount_m = column(
        warehouse, mart["id"], "amount", measure, role="measure", additivity="additive"
    )

    map_column(warehouse, amount_m, "fact_sales.amount")

    links = warehouse.client("viewer").get(f"{kpis_path(warehouse)}/{revenue['id']}/links")
    assert [c["dw_column_id"] for c in links.json()["items"]] == [amount_m["id"]]
    assert get_kpi(warehouse, revenue)["formula_sql"] == (
        "SELECT SUM(fact_sales_m.amount) FROM fact_sales_m"
    )


def test_a_type_change_follows_the_chain_through_a_copy_that_already_has_the_type(
    layered, warehouse
):
    text = {"type": "text"}
    edit_column(warehouse, layered["name"], data_type=text)  # Core and Mart become text
    edit_column(warehouse, layered["name_m"], data_type={"type": "string", "length": 40})

    edit_column(warehouse, layered["stg_name"], data_type=text)

    assert get_column(warehouse, layered["name"])["data_type"]["type"] == "text"
    assert get_column(warehouse, layered["name_m"])["data_type"]["type"] == "text"


def test_now_nullable_follows_the_chain_through_a_copy_already_nullable(layered, warehouse):
    edit_column(warehouse, layered["stg_name"], is_nullable=False)
    edit_column(warehouse, layered["name_m"], is_nullable=False)
    assert get_column(warehouse, layered["name"])["is_nullable"] is True

    edit_column(warehouse, layered["stg_name"], is_nullable=True)

    assert get_column(warehouse, layered["name_m"])["is_nullable"] is True


def test_deleting_a_lookup_input_unmaps_the_lookup(layered, warehouse: RoleClients):
    dim = table(warehouse, "dim_client", "core")
    column(warehouse, dim["id"], "client_code", role="nk")
    fact = table(warehouse, "fact_orders", "core", kind="fact")
    fk = column(
        warehouse,
        fact["id"],
        "client_key",
        {"type": "bigint"},
        role="fk",
        references_table_id=dim["id"],
    )
    response = warehouse.client("editor").put(
        f"{dw(warehouse)}/tables/{fact['id']}/mapping/columns/{fk['id']}",
        json={
            "version": 0,
            "mapping_type": "lookup",
            "lookup": {"nk_inputs": ["stg_crm_public_customers.name"]},
        },
    )
    assert response.status_code == 200, response.text
    state = warehouse.app.state
    removed = StructuralChange("dw_column", uuid.UUID(layered["stg_name"]["id"]), "removed")

    with Session(state.engine) as db, db.begin():
        plan = state.downstream.apply(
            db,
            warehouse.user("editor"),
            warehouse.workspace_id,
            [removed],
            at=state.services.clock(),
        )

    assert ("core", "unmap", "core.fact_orders.client_key", "lookup reads it; mapping removed") in [
        (i.layer, i.action, i.label, i.reason) for i in plan.items
    ]
    assert mapping_sql(warehouse, fk)[0] == "unmapped"


def test_a_source_removal_may_delete_direct_copies(layered, warehouse: RoleClients):
    """#724's Accept of a removed source column deletes direct copies up the chain."""
    state = warehouse.app.state
    stg_name = uuid.UUID(layered["stg_name"]["id"])
    removed = StructuralChange("dw_column", stg_name, "removed")
    with Session(state.engine) as db, db.begin():
        user = warehouse.user("editor")
        plan = state.downstream.apply(
            db,
            user,
            warehouse.workspace_id,
            [removed],
            at=state.services.clock(),
            delete_direct_copies=True,
        )
    assert [(i.layer, i.action, i.label) for i in plan.items] == [
        ("core", "delete", "core.dim_customer.name"),
        ("mart", "delete", "mart.dim_customer_m.name"),
        ("kpi", "not_linked", "Names"),  # its formula reads the deleted Mart column
    ]
    response = warehouse.client("viewer").get(
        f"{dw(warehouse)}/tables/{layered['name']['table_id']}"
    )
    assert "name" not in [c["name"] for c in response.json()["columns"]]


# -- what is gone -------------------------------------------------------------------------


def test_fix_impacts_is_gone(warehouse: RoleClients):
    response = warehouse.client("editor").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/fix-impacts"
    )
    assert response.status_code == 404


# -- the edit confirm (a read-only preview of what saving does) -----------------------------


def test_the_edit_preview_lists_a_rename_and_changes_nothing(model, warehouse):
    items = preview(warehouse, model["name"], name="full_name")

    listed_items = {(i["layer"], i["action"]) for i in items}
    assert {("mart", "rename"), ("mart", "rewrite"), ("kpi", "rewrite")} <= listed_items
    assert get_column(warehouse, model["name"])["name"] == "customer_name"
    assert get_column(warehouse, model["name_m"])["name"] == "customer_name"
    assert change_sets(warehouse) == []


def test_the_edit_preview_of_a_retype_names_the_columns_and_types_in_its_sentence(model, warehouse):
    items = preview(warehouse, model["email"], data_type={"type": "text"})

    [review] = [i for i in items if i["action"] == "needs_review"]
    assert review["label"] == "mart.dim_customer_m.email_domain"
    assert review["reason"] == (
        "Kept as it is. Its mapping reads `email`, which becomes text; "
        "check whether `email_domain`'s type should change too."
    )
    assert get_column(warehouse, model["email"])["data_type"]["type"] != "text"
    assert flags(warehouse, model["domain_m"]) == []


def test_the_edit_preview_of_a_now_nullable_column_says_what_is_kept(model, warehouse):
    items = preview(warehouse, model["email"], is_nullable=True)

    [review] = [i for i in items if i["action"] == "needs_review"]
    assert review["reason"] == (
        "Kept NOT NULL. Its mapping reads `email`, which can now be null; "
        "check the mapping or allow nulls."
    )
    assert get_column(warehouse, model["email"])["is_nullable"] is False


def test_the_edit_preview_of_a_table_rename_lists_the_rewrites(model, warehouse):
    items = preview(warehouse, model["core"], name="dim_client")

    assert any(i["action"] == "rewrite" and i["label"].startswith("mart.") for i in items)
    assert get_column(warehouse, model["name"])["table_id"] == model["core"]["id"]


def test_the_edit_preview_is_empty_when_nothing_is_reached_or_nothing_is_structural(
    model, warehouse
):
    assert preview(warehouse, model["domain_m"], name="renamed_leaf") == []  # nothing reads it
    assert preview(warehouse, model["name"]) == []  # no proposed change
    assert preview(warehouse, model["email"], is_nullable=False) == []  # unchanged
    assert preview(warehouse, model["core"], name="dim_customer") == []  # same name
