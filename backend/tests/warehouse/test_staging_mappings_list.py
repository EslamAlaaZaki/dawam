"""The Staging Layer's mappings in one read, and Staging in the mapping sheet export (#646).

Uses the lineage suite's Workspace: source ``crm.dbo.orders`` (amount numeric(12,2), status
varchar(8)) is staged."""

from __future__ import annotations

import csv
import io

import sqlalchemy as sa

from tests.lineage import test_lineage
from tests.lineage.test_lineage import accept_pii, dw, ok
from tests.roles import RoleClients
from tests.warehouse.test_mapping_export import book
from tests.warehouse.test_pii_hashing import hash_column

graph = test_lineage.graph


def listing(roles: RoleClients, role: str = "viewer") -> dict:
    return ok(roles.client(role).get(f"{dw(roles)}/staging/mappings"))


def run(roles: RoleClients, sql: str) -> None:
    with roles.app.state.engine.begin() as connection:
        connection.execute(sa.text(sql))


def test_each_staging_table_lists_its_columns_with_their_source(graph, roles):
    body = listing(roles)

    [table] = body["tables"]
    assert table["table_id"] == graph["stg"]["id"]
    assert table["status"] == "present"
    assert (table["system_code"], table["system_name"]) == ("crm", "crm")
    assert (table["source_db_schema"], table["source_table_name"]) == ("dbo", "orders")
    columns = {c["column_name"]: c for c in table["columns"]}
    assert [c["column_name"] for c in table["columns"]][:2] == ["amount", "status"]
    amount = columns["amount"]
    assert amount["mapping_type"] == "direct"
    assert amount["source_column_name"] == "amount"
    assert amount["source_data_type"] == "numeric(12,2)"
    assert amount["source_type"] == {
        "type": "decimal",
        "length": None,
        "precision": 12,
        "scale": 2,
    }
    assert amount["data_type"]["type"] == "decimal"
    assert amount["is_system"] is False
    assert amount["status"] == "present"
    assert amount["review_flags"] == []
    audit = [c for c in table["columns"] if c["is_system"]]
    assert len(audit) == 2
    for c in audit:
        assert c["mapping_type"] == "system"
        assert c["source_column_name"] is None
        assert c["source_data_type"] is None
        assert c["source_type"] is None
    assert body["totals"].pop("identifier_limit") > 0
    assert body["totals"] == {
        "tables": 1,
        "columns": 4,
        "direct": 2,
        "hashed": 0,
        "audit": 2,
        "to_review": 0,
        "pii": 0,
    }
    assert amount["is_pii"] is False
    assert amount["mapping_version"] == 1


def test_a_hashed_column_is_counted_as_hashed(graph, roles):
    accept_pii(roles, graph["src_status"])
    hash_column(roles, graph["stg_status"])

    body = listing(roles)

    columns = {c["column_name"]: c for c in body["tables"][0]["columns"]}
    assert columns["status"]["mapping_type"] == "hashed"
    assert columns["amount"]["mapping_type"] == "direct"
    assert (body["totals"]["direct"], body["totals"]["hashed"]) == (1, 1)
    # Accepted PII is marked, with the version the next switch sends.
    assert (columns["status"]["is_pii"], columns["status"]["mapping_version"]) == (True, 2)
    assert columns["amount"]["is_pii"] is False
    assert body["totals"]["pii"] == 1


def test_review_flags_and_removed_sources_count_as_to_review(graph, roles):
    run(
        roles,
        'update dw_columns set review_flags = cast(\'[{"code": "lossy_type",'
        ' "message": "m"}]\' as json) where id = \'' + graph["stg_amount"] + "'",
    )
    run(
        roles, f"update dw_columns set status = 'source_removed' where id = '{graph['stg_status']}'"
    )
    run(roles, f"update dw_tables set status = 'source_removed' where id = '{graph['stg']['id']}'")

    body = listing(roles)

    [table] = body["tables"]
    assert table["status"] == "source_removed"
    columns = {c["column_name"]: c for c in table["columns"]}
    assert columns["amount"]["review_flags"] == [
        {"code": "lossy_type", "message": "m", "reviewed_by": None, "reviewed_at": None}
    ]
    assert columns["status"]["status"] == "source_removed"
    assert body["totals"]["to_review"] == 2


def test_columns_and_tables_carry_what_the_page_edits(graph, roles):
    [table] = listing(roles)["tables"]

    assert table["version"] >= 1
    assert table["edited_fields"] == []
    assert table["naming_violations"] == []
    amount = {c["column_name"]: c for c in table["columns"]}["amount"]
    assert amount["is_nullable"] is True
    assert amount["version"] >= 1
    assert amount["edited_fields"] == []
    assert amount["naming_violations"] == []


def test_naming_violations_are_listed_and_count_as_to_review(graph, roles):
    run(roles, f"update dw_tables set name = 'Orders' where id = '{graph['stg']['id']}'")
    run(roles, f"update dw_columns set name = 'Amount' where id = '{graph['stg_amount']}'")

    body = listing(roles)

    [table] = body["tables"]
    assert [v["code"] for v in table["naming_violations"]] == ["prefix", "case_style"]
    columns = {c["column_name"]: c for c in table["columns"]}
    assert [v["code"] for v in columns["Amount"]["naming_violations"]] == ["case_style"]
    assert all(c["naming_violations"] == [] for c in table["columns"] if c["is_system"])
    # The misnamed column and the misnamed table.
    assert body["totals"]["to_review"] == 2


def test_an_edit_is_listed_as_edited(graph, roles):
    column = {c["column_name"]: c for c in listing(roles)["tables"][0]["columns"]}["amount"]
    ok(
        roles.client("editor").patch(
            f"{dw(roles)}/tables/{graph['stg']['id']}/columns/{column['column_id']}",
            json={"version": column["version"], "is_nullable": False},
        )
    )

    edited = {c["column_name"]: c for c in listing(roles)["tables"][0]["columns"]}["amount"]

    assert edited["is_nullable"] is False
    assert edited["edited_fields"] == ["is_nullable"]


def test_only_the_staging_layer_is_listed(graph, roles):
    assert [t["table_name"] for t in listing(roles)["tables"]] == [graph["stg"]["name"]]


def test_a_non_member_cannot_list_them(graph, roles):
    response = roles.client("non_member").get(f"{dw(roles)}/staging/mappings")

    assert response.status_code in (403, 404), response.text


def test_the_staging_sheet_has_a_row_per_staging_column(graph, roles):
    accept_pii(roles, graph["src_status"])
    hash_column(roles, graph["stg_status"])

    response = roles.client("viewer").get(f"{dw(roles)}/mapping-sheet", params={"layer": "staging"})

    assert response.status_code == 200, response.text
    assert "mapping-sheet-staging.xlsx" in response.headers["content-disposition"]
    sheets = book(response.content)
    assert sheets["Branches"] == []
    rows = {r["target_column"]: r for r in sheets["Mapping"]}
    assert len(rows) == 4
    amount = rows["amount"]
    assert amount["layer"] == "staging"
    assert amount["target_table"] == graph["stg"]["name"]
    assert amount["input_system"] == "crm"
    assert amount["input_database_schema"] == "dbo"
    assert amount["input_table"] == "orders"
    assert amount["input_column(s)"] == "dbo.orders.amount"
    assert amount["sql_expression"] == "dbo.orders.amount"
    assert amount["mapping_type"] == "direct"
    assert amount["target_type"]
    assert rows["status"]["mapping_type"] == "hashed"
    assert ":pii_salt" in rows["status"]["sql_expression"]
    system = [r for r in rows.values() if r["mapping_type"] == "system"]
    assert len(system) == 2
    assert all(r["input_column(s)"] in (None, "") for r in system)


def test_the_staging_sheet_as_csv_and_saved_to_the_file_area(graph, roles):
    response = roles.client("viewer").get(
        f"{dw(roles)}/mapping-sheet", params={"layer": "staging", "format": "csv"}
    )

    assert response.status_code == 200, response.text
    assert "mapping-sheet-staging.csv" in response.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert {r["layer"] for r in rows} == {"staging"}
    assert len(rows) == 4
    saved = roles.client("editor").post(
        f"{dw(roles)}/files/mapping-sheet", params={"format": "csv", "layer": "staging"}
    )
    assert saved.status_code == 201, saved.text
    assert saved.json()["name"] == "mapping-sheet-staging.csv"


def test_the_default_sheet_still_leaves_staging_out(graph, roles):
    rows = book(roles.client("viewer").get(f"{dw(roles)}/mapping-sheet").content)["Mapping"]

    assert {r["layer"] for r in rows} == {"core", "mart"}


def test_an_edit_resolves_the_flag_so_it_no_longer_counts_as_to_review(graph, roles):
    run(
        roles,
        'update dw_columns set review_flags = cast(\'[{"code": "lossy_type",'
        ' "message": "m"}]\' as json) where id = \'' + graph["stg_amount"] + "'",
    )
    assert listing(roles)["totals"]["to_review"] == 1
    column = {c["column_name"]: c for c in listing(roles)["tables"][0]["columns"]}["amount"]

    ok(
        roles.client("editor").patch(
            f"{dw(roles)}/tables/{graph['stg']['id']}/columns/{column['column_id']}",
            json={"version": column["version"], "data_type": {"type": "text"}},
        )
    )

    body = listing(roles)
    assert body["totals"]["to_review"] == 0
    amount = {c["column_name"]: c for c in body["tables"][0]["columns"]}["amount"]
    assert amount["edited_fields"] == ["data_type"]


# --- keep as generated ---------------------------------------------------------------

LOSSY = '[{"code": "lossy_type", "message": "m"}]'


def flag_column(roles: RoleClients, column_id: str, flags: str = LOSSY) -> None:
    run(
        roles,
        f"update dw_columns set review_flags = cast('{flags}' as json) where id = '{column_id}'",
    )


def amount_of(roles: RoleClients) -> dict:
    return {c["column_name"]: c for c in listing(roles)["tables"][0]["columns"]}["amount"]


def column_url(roles: RoleClients, graph: dict, column_id: str) -> str:
    return f"{dw(roles)}/tables/{graph['stg']['id']}/columns/{column_id}"


def test_keeping_a_flag_resolves_it_without_changing_the_value(graph, roles):
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)

    kept = ok(
        roles.client("editor").patch(
            column_url(roles, graph, graph["stg_amount"]),
            json={"version": column["version"], "keep_flags": ["lossy_type"]},
        )
    )

    assert kept["version"] == column["version"] + 1
    assert kept["data_type"] == column["data_type"]
    [flag] = kept["review_flags"]
    assert flag["reviewed_at"] and flag["reviewed_by"] == str(roles.user("editor").id)
    body = listing(roles)
    assert body["totals"]["to_review"] == 0
    after = {c["column_name"]: c for c in body["tables"][0]["columns"]}["amount"]
    assert after["edited_fields"] == []  # kept, not overridden
    assert after["review_flags"][0]["reviewed_at"]


def test_keeping_a_flag_is_audited(graph, roles):
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)
    ok(
        roles.client("editor").patch(
            column_url(roles, graph, graph["stg_amount"]),
            json={"version": column["version"], "keep_flags": ["lossy_type"]},
        )
    )

    with roles.app.state.engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                "select old, new from audit_entries"
                " where entity_type = 'dw_column' and entity_id = :id"
            ),
            {"id": graph["stg_amount"]},
        ).all()

    assert [(r.old, r.new) for r in rows] == [({"kept_flags": []}, {"kept_flags": ["lossy_type"]})]


def test_a_hashed_column_can_keep_its_type_flag(graph, roles):
    accept_pii(roles, graph["src_amount"])
    hash_column(roles, graph["stg_amount"])
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)
    assert column["mapping_type"] == "hashed"

    kept = ok(
        roles.client("editor").patch(
            column_url(roles, graph, graph["stg_amount"]),
            json={"version": column["version"], "keep_flags": ["lossy_type"]},
        )
    )

    assert kept["data_type"]["length"] == 64
    assert listing(roles)["totals"]["to_review"] == 0


def test_keeping_a_flag_together_with_an_edit_bumps_the_version_once(graph, roles):
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)

    kept = ok(
        roles.client("editor").patch(
            column_url(roles, graph, graph["stg_amount"]),
            json={
                "version": column["version"],
                "is_nullable": False,
                "keep_flags": ["lossy_type"],
            },
        )
    )

    assert kept["version"] == column["version"] + 1
    assert kept["is_nullable"] is False and kept["review_flags"][0]["reviewed_at"]


def test_a_table_flag_can_be_kept(graph, roles):
    table_id = graph["stg"]["id"]
    run(
        roles,
        'update dw_tables set review_flags = cast(\'[{"code": "placeholder",'
        f' "message": "m"}}]\' as json) where id = \'{table_id}\'',
    )
    table = listing(roles)["tables"][0]
    assert table["review_flags"][0].get("reviewed_at") is None

    kept = ok(
        roles.client("editor").patch(
            f"{dw(roles)}/tables/{table_id}",
            json={"version": table["version"], "keep_flags": ["placeholder"]},
        )
    )

    assert kept["version"] == table["version"] + 1
    assert kept["review_flags"][0]["reviewed_at"]
    assert listing(roles)["tables"][0]["review_flags"][0]["reviewed_at"]


def test_only_open_flags_of_a_staging_object_can_be_kept(graph, roles):
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)
    url = column_url(roles, graph, graph["stg_amount"])

    unknown = roles.client("editor").patch(
        url, json={"version": column["version"], "keep_flags": ["placeholder"]}
    )
    assert unknown.status_code == 422, unknown.text
    assert unknown.json()["error"]["code"] == "invalid_model"
    core = roles.client("editor").patch(
        f"{dw(roles)}/tables/{graph['core']}",
        json={"version": 1, "keep_flags": ["placeholder"]},
    )
    assert core.status_code == 422, core.text
    assert amount_of(roles)["version"] == column["version"]  # nothing was half-applied


def test_a_viewer_cannot_keep_a_flag(graph, roles):
    flag_column(roles, graph["stg_amount"])
    column = amount_of(roles)

    response = roles.client("viewer").patch(
        column_url(roles, graph, graph["stg_amount"]),
        json={"version": column["version"], "keep_flags": ["lossy_type"]},
    )

    assert response.status_code == 403, response.text
