"""Removals in change-only DW generation (#702): one suggestion lists everything accepting it
removes ("Also removes"), across Layers, and Accept applies it as the model is then."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa

from dawam.modules.warehouse import StructuralChange
from tests.assistant.test_generate_dw import (
    accept,
    accept_all,
    dw,
    generate_first,
    mart_sales,
    run,
    suggested,
    tables,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model  # a fixture
from tests.kpis.test_kpi_links import put_links
from tests.kpis.test_kpis import created, kpis_path
from tests.roles import RoleClients


def remove(target: str, reason: str = "Not needed.") -> dict[str, Any]:
    action = "remove_column" if target.count(".") == 2 else "remove_table"
    return {"action": action, "target": target, "reason": reason}


def with_mart(roles: RoleClients, fake_llm) -> dict[str, dict[str, Any]]:
    """Core (dim_customer, fact_sales, dim_date) and a Mart fact referencing dim_customer,
    whose total reads core.fact_sales.amount."""
    generate_first(roles, fake_llm)
    job = run(roles, fake_llm, [mart_sales()], layer="mart")
    assert job["status"] == "succeeded", job["error"]
    accept_all(roles, "mart")
    model_tables = tables(roles)
    mart = model_tables["mart.fact_daily_sales"]
    total = next(c for c in mart["columns"] if c["name"] == "total")
    mapped = roles.client("editor").put(
        f"{dw(roles)}/tables/{mart['id']}/mapping/columns/{total['id']}",
        json={"mapping_type": "direct", "rule_text": "Sum", "sql_expression": "fact_sales.amount"},
    )
    assert mapped.status_code == 200, mapped.text
    return model_tables


def column_id(model_tables: dict[str, Any], table: str, name: str) -> str:
    return next(c["id"] for c in model_tables[table]["columns"] if c["name"] == name)


def links(roles: RoleClients, kpi: dict[str, Any]) -> list[str]:
    response = roles.client("viewer").get(f"{kpis_path(roles)}/{kpi['id']}/links")
    return [f"{i['table_name']}.{i['column_name']}" for i in response.json()["items"]]


def test_removing_a_table_removes_its_foreign_keys_mappings_and_kpi_links_in_both_layers(
    staged, model, fake_llm
):
    model_tables = with_mart(staged, fake_llm)
    kpi = created(staged, name="Customers by city")
    city = column_id(model_tables, "core.dim_customer", "city")
    assert put_links(staged, kpi, [city]).status_code == 200

    run(staged, fake_llm, [remove("core.dim_customer", "Merged into dim_party.")])

    [row] = suggested(staged)
    assert row["kind"] == "remove" and row["table_name"] == "dim_customer"
    removal = row["removal"]
    assert removal["reason"] == "Merged into dim_party."
    also = removal["also_removes"]
    assert "Column city" in also
    assert "Foreign key core.fact_sales.dim_customer_key" in also
    assert "Foreign key mart.fact_daily_sales.dim_customer_key" in also
    assert "Mapping of core.fact_sales.dim_customer_key" not in also  # goes with its column
    assert "KPI link Customers by city → core.dim_customer.city" in also

    accept(staged, row["id"], role="owner")

    after = tables(staged)
    assert "core.dim_customer" not in after
    assert "dim_customer_key" not in {c["name"] for c in after["core.fact_sales"]["columns"]}
    mart_columns = {c["name"] for c in after["mart.fact_daily_sales"]["columns"]}
    assert "dim_customer_key" not in mart_columns and "total" in mart_columns
    deleted = staged.client("owner").get(f"/api/v1/workspaces/{staged.workspace_id}/deleted")
    assert "dim_customer" in deleted.text
    assert links(staged, kpi) == []


def test_removing_a_core_column_removes_the_mart_mappings_that_read_it(staged, model, fake_llm):
    model_tables = with_mart(staged, fake_llm)
    mart = model_tables["mart.fact_daily_sales"]
    total = column_id(model_tables, "mart.fact_daily_sales", "total")

    run(staged, fake_llm, [remove("core.fact_sales.amount")])

    [row] = suggested(staged)
    assert row["kind"] == "remove" and row["column_name"] == "amount"
    assert "Mapping of mart.fact_daily_sales.total" in row["removal"]["also_removes"]

    accept(staged, row["id"])

    after = tables(staged)
    assert "amount" not in {c["name"] for c in after["core.fact_sales"]["columns"]}
    mapping = staged.client("viewer").get(f"{dw(staged)}/tables/{mart['id']}/mapping").json()
    [mapped] = [c for c in mapping["columns"] if c["column_id"] == total]
    assert mapped["mapping_type"] == "unmapped" and mapped["id"] is None


def test_a_removal_whose_cascade_was_changed_by_hand_applies_what_is_left(staged, model, fake_llm):
    model_tables = with_mart(staged, fake_llm)
    run(staged, fake_llm, [remove("core.dim_customer")])
    [row] = suggested(staged)
    # By hand: the Mart foreign key goes, and the Core fact's is renamed.
    mart = model_tables["mart.fact_daily_sales"]
    fk = column_id(model_tables, "mart.fact_daily_sales", "dim_customer_key")
    gone = staged.client("editor").delete(f"{dw(staged)}/tables/{mart['id']}/columns/{fk}")
    assert gone.status_code == 204, gone.text
    fact = tables(staged)["core.fact_sales"]
    key = next(c for c in fact["columns"] if c["name"] == "dim_customer_key")
    renamed = staged.client("editor").patch(
        f"{dw(staged)}/tables/{fact['id']}/columns/{key['id']}",
        json={"version": key["version"], "name": "buyer_key"},
    )
    assert renamed.status_code == 200, renamed.text

    accept(staged, row["id"], role="owner")

    after = tables(staged)
    assert "core.dim_customer" not in after
    assert "buyer_key" not in {c["name"] for c in after["core.fact_sales"]["columns"]}


def test_a_removal_whose_object_is_gone_is_stale(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    run(staged, fake_llm, [remove("core.dim_customer.city")])
    [row] = suggested(staged)
    dim = model_tables["core.dim_customer"]
    city = column_id(model_tables, "core.dim_customer", "city")
    staged.client("editor").delete(f"{dw(staged)}/tables/{dim['id']}/columns/{city}")

    response = accept(staged, row["id"], 409)

    assert response.json()["error"]["code"] == "suggestion_stale"


def test_removing_a_column_removes_the_indexes_that_use_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    index = {"action": "add_index", "target": "core.dim_customer", "columns": ["name", "city"]}
    run(staged, fake_llm, [index])
    accept_all(staged)

    run(staged, fake_llm, [remove("core.dim_customer.city")])

    [row] = suggested(staged)
    assert row["removal"]["also_removes"] == ["Index ix_dim_customer_name_city"]
    accept(staged, row["id"])
    assert tables(staged)["core.dim_customer"]["indexes"] == []


def test_removing_a_table_needs_an_owner_as_deleting_one_by_hand_does(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    by_hand = staged.client("editor").delete(
        f"{dw(staged)}/tables/{model_tables['core.fact_sales']['id']}"
    )
    run(staged, fake_llm, [remove("core.fact_sales")])
    [row] = suggested(staged)

    assert row["removal"]["needs_role"] == "owner"
    refused = accept(staged, row["id"], by_hand.status_code)
    assert refused.json()["error"]["code"] == by_hand.json()["error"]["code"]
    accept(staged, row["id"], role="owner")
    assert "core.fact_sales" not in tables(staged)


def test_accepting_a_removal_announces_it_as_a_manual_delete_does(
    staged, model, fake_llm, monkeypatch
):
    generate_first(staged, fake_llm)
    heard: list[StructuralChange] = []
    monkeypatch.setattr(
        staged.app.state,
        "on_structural_change",
        lambda user, workspace_id, changes: heard.extend(changes),
        raising=False,
    )
    run(staged, fake_llm, [remove("core.dim_customer.city")])
    [row] = suggested(staged)

    accept(staged, row["id"])

    assert [(c.kind, c.column_name) for c in heard] == [("removed", "city")]


def test_a_removal_that_needs_a_pending_suggestion_is_blocked_first(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(
        staged,
        fake_llm,
        [
            remove("core.fact_sales"),
            {"action": "update_table", "target": "core.dim_customer", "table": {"scd_type": 1}},
        ],
    )
    removal, change = sorted(suggested(staged), key=lambda r: r["kind"] != "remove")
    with staged.app.state.engine.begin() as connection:  # a removal that needs another row
        connection.execute(
            sa.text("update dw_suggestions set depends_on = :d where id = :id"),
            {"d": json.dumps([change["id"]]), "id": removal["id"]},
        )

    blocked = accept(staged, removal["id"], 409, role="editor")

    assert blocked.json()["error"]["code"] == "suggestion_blocked"


def test_a_removal_whose_table_is_gone_is_refused_to_an_editor_then_stale(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    run(staged, fake_llm, [remove("core.fact_sales")])
    [row] = suggested(staged)
    gone = staged.client("owner").delete(
        f"{dw(staged)}/tables/{model_tables['core.fact_sales']['id']}"
    )
    assert gone.status_code == 204, gone.text

    assert accept(staged, row["id"], 403).status_code == 403
    stale = accept(staged, row["id"], 409, role="owner")
    assert stale.json()["error"]["code"] == "suggestion_stale"
