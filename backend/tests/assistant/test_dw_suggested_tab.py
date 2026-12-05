"""Model > Suggested after a run (#702): waiting rows are re-checked on read, so one that no
longer applies is Out of date (and accepting it is 409), and one that overwrites a member's
work says so."""

from __future__ import annotations

from typing import Any

from tests.assistant.test_generate_dw import (
    accept,
    dw,
    generate_first,
    rename,
    run,
    suggested,
    update,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model  # a fixture
from tests.roles import RoleClients


def column(model_tables: dict[str, Any], table: str, name: str) -> dict[str, Any]:
    return next(c for c in model_tables[table]["columns"] if c["name"] == name)


def rename_by_hand(roles: RoleClients, table: dict[str, Any], col: dict[str, Any], to: str):
    response = roles.client("editor").patch(
        f"{dw(roles)}/tables/{table['id']}/columns/{col['id']}",
        json={"version": col["version"], "name": to},
    )
    assert response.status_code == 200, response.text


def test_a_change_to_a_column_removed_since_is_out_of_date(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    run(staged, fake_llm, [update("core.dim_customer.city", description="Where they live.")])
    dim = model_tables["core.dim_customer"]
    city = column(model_tables, "core.dim_customer", "city")
    staged.client("editor").delete(f"{dw(staged)}/tables/{dim['id']}/columns/{city['id']}")

    [row] = suggested(staged)

    assert row["out_of_date"] == "The column is no longer in the model."
    assert accept(staged, row["id"], 409).json()["error"]["code"] == "suggestion_stale"


def test_a_rename_of_a_column_renamed_since_is_out_of_date(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    run(staged, fake_llm, [rename("core.dim_customer.city", "town")])
    dim = model_tables["core.dim_customer"]
    rename_by_hand(staged, dim, column(model_tables, "core.dim_customer", "city"), "home_city")

    [row] = suggested(staged)

    assert row["out_of_date"] == (
        "You changed this column after the run (renamed it to home_city)."
    )


def test_a_rename_to_a_name_taken_since_is_out_of_date_and_refused(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    run(staged, fake_llm, [rename("core.dim_customer.city", "town")])
    dim = model_tables["core.dim_customer"]
    rename_by_hand(staged, dim, column(model_tables, "core.dim_customer", "name"), "town")

    [row] = suggested(staged)

    assert row["out_of_date"] == "The name town is now taken."
    refused = accept(staged, row["id"], 409)
    assert refused.json()["error"]["code"] == "suggestion_stale"
    assert "The name town is now taken." in refused.json()["error"]["message"]


def test_a_new_column_of_a_table_deleted_since_is_out_of_date(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    new = {
        "action": "add_column",
        "target": "core.dim_customer.region",
        "column": {"data_type": {"type": "string", "length": 50}, "role": "attribute"},
    }
    run(staged, fake_llm, [new])
    [row] = suggested(staged)
    assert row["kind"] == "column" and row["out_of_date"] is None
    for name in ("core.fact_sales", "core.dim_customer"):  # the fact references the dimension
        gone = staged.client("owner").delete(f"{dw(staged)}/tables/{model_tables[name]['id']}")
        assert gone.status_code == 204, gone.text

    [row] = suggested(staged)

    assert row["out_of_date"] == "The table core.dim_customer was deleted."
    assert accept(staged, row["id"], 409).json()["error"]["code"] == "suggestion_stale"


def test_a_change_to_a_column_made_by_hand_says_so_and_may_be_accepted(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    dim = model_tables["core.dim_customer"]
    made = staged.client("editor").post(
        f"{dw(staged)}/tables/{dim['id']}/columns",
        json={"name": "segment", "data_type": {"type": "string"}, "role": "attribute"},
    )
    assert made.status_code == 201, made.text
    run(staged, fake_llm, [update("core.dim_customer.segment", description="Retail or SME.")])

    [row] = suggested(staged)

    assert row["overwrites"] == "Made by hand" and row["out_of_date"] is None
    accept(staged, row["id"])


def test_removing_a_column_made_by_hand_says_it_discards_it(staged, model, fake_llm):
    model_tables = generate_first(staged, fake_llm)
    dim = model_tables["core.dim_customer"]
    made = staged.client("editor").post(
        f"{dw(staged)}/tables/{dim['id']}/columns",
        json={"name": "segment", "data_type": {"type": "string"}, "role": "attribute"},
    )
    assert made.status_code == 201, made.text
    removal = {"action": "remove_column", "target": "core.dim_customer.segment", "reason": "No."}
    run(staged, fake_llm, [removal])

    [row] = suggested(staged)

    assert row["overwrites"] == "Made by hand; removing it discards it"
