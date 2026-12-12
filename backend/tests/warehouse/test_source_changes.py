"""Staging > Mappings > Source changes (spec §6.7, §6.10, stories 52a, 86, 86a; #724).

A new Snapshot never changes Staging by itself: it lists its changes, and each row is
accepted (applied in Staging, Core, Mart and the KPIs at once) or rejected there. One test
per row of the cases table, for Accept and for Reject, through the HTTP API. The Source
Schema is seeded straight in the sources module's tables; a Snapshot row is added and the
real after-Snapshot hook runs, as an extraction would.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.warehouse.source_changes import SourceChangesService, waiting_removals
from dawam.modules.warehouse.tables import DataWarehouseRecord, StagingSourceChangeRecord
from dawam.modules.workspaces import WorkspaceService
from tests.audit.trail import listed as audit_listed
from tests.lineage.test_lineage import accept_pii
from tests.propagation.test_direct_apply import (
    column,
    get_column,
    get_kpi,
    kpi,
    map_column,
    mapping_sql,
    table,
)
from tests.roles import RoleClients
from tests.warehouse.test_staging_generation import (
    add_system,
    base,
    columns_of,
    generate,
    query,
    seed,
    staging_tables,
)

CUSTOMER = [("id", "integer"), ("name", "varchar(40)")]


def _now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def warehouse(roles: RoleClients) -> RoleClients:
    response = roles.client("editor").post(base(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    return roles


def run(roles: RoleClients, sql: str, **params) -> None:
    with roles.app.state.engine.begin() as connection:
        connection.execute(sa.text(sql), params)


def snapshot(roles: RoleClients, system: uuid.UUID) -> None:
    """A new latest Snapshot of ``system``, followed by the after-Snapshot hook."""
    snapshot_id = uuid.uuid4()
    run(roles, "update snapshots set is_latest = false where source_system_id = :s", s=system)
    run(
        roles,
        "insert into snapshots (id, source_system_id, origin, taken_at, is_latest, content_hash,"
        " schema_count, table_count, column_count, routine_count)"
        " values (:id, :s, 'import', now(), true, :h, 0, 0, 0, 0)",
        id=snapshot_id,
        s=system,
        h=hashlib.sha256(snapshot_id.bytes).hexdigest(),
    )
    roles.app.state.on_snapshot_created(uuid.UUID(str(roles.workspace_id)), system, None)


def path(roles: RoleClients) -> str:
    return f"{base(roles)}/staging/source-changes"


def rows(roles: RoleClients, role: str = "viewer") -> list[dict]:
    response = roles.client(role).get(path(roles))
    assert response.status_code == 200, response.text
    return response.json()["items"]


def row(roles: RoleClients, kind: str) -> dict:
    [found] = [r for r in rows(roles) if r["kind"] == kind]
    return found


def impact(roles: RoleClients, *found: dict) -> list[tuple[str, str, str, str]]:
    response = roles.client("viewer").post(
        f"{path(roles)}/impact", json={"change_ids": [r["id"] for r in found]}
    )
    assert response.status_code == 200, response.text
    return [(i["layer"], i["action"], i["label"], i["reason"]) for i in response.json()["items"]]


def decide(roles: RoleClients, verb: str, *found: dict, role: str = "editor") -> int:
    response = roles.client(role).post(
        f"{path(roles)}/{verb}", json={"change_ids": [r["id"] for r in found]}
    )
    assert response.status_code == 200, response.text
    return response.json()["decided"]


def set_definition(roles: RoleClients, column_id: uuid.UUID, data_type: str, nullable: bool):
    run(
        roles,
        "update src_columns set current_definition = cast(:d as json) where id = :id",
        d=f'{{"data_type": "{data_type}", "is_nullable": {str(nullable).lower()}}}',
        id=column_id,
    )


def add_source_column(
    roles: RoleClients, table_id: uuid.UUID, name: str, data_type: str = "varchar(120)"
) -> uuid.UUID:
    column_id = uuid.uuid4()
    run(
        roles,
        "insert into src_columns (id, table_id, name, current_definition, status, version)"
        " values (:id, :t, :n, cast(:d as json), 'present', 1)",
        id=column_id,
        t=table_id,
        n=name,
        d=f'{{"data_type": "{data_type}", "is_nullable": true}}',
    )
    return column_id


def remove_source(roles: RoleClients, kind: str, object_id: uuid.UUID) -> None:
    run(roles, f"update src_{kind}s set status = 'source_removed' where id = :id", id=object_id)


@pytest.fixture
def layered(warehouse: RoleClients) -> dict:
    """Staging ``stg_crm_public_customers`` (id, name), Core ``dim_customer.name`` (a direct
    copy) and ``name_upper`` (derived), Mart ``dim_customer_m.name`` (a direct copy of
    Core), and a KPI linked to the Mart column."""
    system = add_system(warehouse)
    ids = seed(warehouse, system, "public", {"customers": CUSTOMER})
    assert generate(warehouse).status_code == 200
    snapshot(warehouse, system)
    stg = staging_tables(warehouse)["stg_crm_public_customers"]
    core = table(warehouse, "dim_customer", "core")
    mart = table(warehouse, "dim_customer_m", "mart")
    name = column(warehouse, core["id"], "name", is_nullable=False)
    upper = column(warehouse, core["id"], "name_upper", is_nullable=False)
    name_m = column(warehouse, mart["id"], "name", is_nullable=False)
    map_column(warehouse, name, "stg_crm_public_customers.name")
    map_column(warehouse, upper, "UPPER(stg_crm_public_customers.name)", "derived")
    map_column(warehouse, name_m, "dim_customer.name")
    names = kpi(warehouse, "Names", "SELECT COUNT(DISTINCT name) FROM dim_customer_m", [name_m])
    return {
        "system": system,
        "ids": ids,
        "stg": stg,
        "name": name,
        "upper": upper,
        "name_m": name_m,
        "kpi": names,
    }


def test_nothing_waits_when_staging_matches_the_source(layered, warehouse):
    assert rows(warehouse) == []


# -- 1 New table --------------------------------------------------------------------------


def test_a_new_table_is_listed_and_added_only_when_accepted(warehouse: RoleClients):
    system = add_system(warehouse)
    seed(warehouse, system, "public", {"customers": CUSTOMER})

    snapshot(warehouse, system)

    found = row(warehouse, "new_table")
    assert (found["object_label"], found["before"], found["after"]) == (
        "stg_crm_public_customers",
        None,
        "2 columns",
    )
    assert (found["system_code"], found["system_name"]) == ("crm", "crm")
    assert staging_tables(warehouse) == {}  # a Snapshot never changes Staging by itself
    assert impact(warehouse, found) == [("staging", "add", "stg_crm_public_customers", "2 columns")]

    assert decide(warehouse, "accept", found) == 1

    tables = staging_tables(warehouse)
    columns = columns_of(warehouse, tables["stg_crm_public_customers"])
    assert list(columns) == ["id", "name", "load_ts", "source_system"]
    assert rows(warehouse) == []


def test_a_rejected_new_table_is_not_added_and_comes_back_with_the_next_snapshot(
    warehouse: RoleClients,
):
    system = add_system(warehouse)
    seed(warehouse, system, "public", {"customers": CUSTOMER})
    snapshot(warehouse, system)

    assert decide(warehouse, "reject", row(warehouse, "new_table")) == 1
    [entry] = audit_listed(warehouse, action="reject")
    assert (entry["entity_type"], entry["actor_name"]) == ("staging_source_change", "Editor")
    assert entry["object_name"].startswith("staging.stg_crm_public_customers")

    assert staging_tables(warehouse) == {}
    assert rows(warehouse) == []
    snapshot(warehouse, system)
    assert [r["kind"] for r in rows(warehouse)] == ["new_table"]


# -- 2 New column -------------------------------------------------------------------------


def test_a_new_column_is_added_on_accept_hashed_when_accepted_pii(layered, warehouse):
    from dawam.modules.warehouse.pii_hashing import hashed_sql

    email = add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")
    accept_pii(warehouse, str(email))
    snapshot(warehouse, layered["system"])

    found = row(warehouse, "new_column")
    assert (found["object_label"], found["after"]) == (
        "stg_crm_public_customers.email",
        "string(120) null",
    )
    assert impact(warehouse, found) == [
        ("staging", "add", "stg_crm_public_customers.email", "PII: hashed")
    ]
    decide(warehouse, "accept", found)

    columns = columns_of(warehouse, layered["stg"])
    assert list(columns) == ["id", "name", "email", "load_ts", "source_system"]
    assert columns["email"]["data_type"]["length"] == 64
    [mapping] = query(
        warehouse,
        "select m.mapping_type, m.sql_expression from column_mappings m"
        " join dw_columns c on c.id = m.dw_column_id where c.name = 'email'",
    )
    assert tuple(mapping) == ("hashed", hashed_sql("postgresql", "public.customers.email"))


def test_a_rejected_new_column_stays_out_until_the_next_snapshot(layered, warehouse):
    add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "new_column"))

    assert "email" not in columns_of(warehouse, layered["stg"])
    assert rows(warehouse) == []  # listing again keeps it rejected
    snapshot(warehouse, layered["system"])
    assert [r["kind"] for r in rows(warehouse)] == ["new_column"]


# -- 3 Removed column ---------------------------------------------------------------------


def test_accepting_a_removed_column_deletes_direct_copies_unmaps_derived_and_unlinks_kpis(
    layered, warehouse
):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_column")
    assert (found["object_label"], found["before"], found["after"]) == (
        "stg_crm_public_customers.name",
        "string(40) null",
        None,
    )

    assert impact(warehouse, found) == [
        ("staging", "delete", "stg_crm_public_customers.name", ""),
        ("core", "delete", "core.dim_customer.name", "direct copy: deleted"),
        (
            "core",
            "unmap",
            "core.dim_customer.name_upper",
            "its expression reads it; mapping removed",
        ),
        ("mart", "delete", "mart.dim_customer_m.name", "direct copy: deleted"),
        ("kpi", "not_linked", "Names", "links and formula removed"),
    ]

    decide(warehouse, "accept", found)

    assert "name" not in columns_of(warehouse, layered["stg"])
    core = warehouse.client("viewer").get(f"{base(warehouse)}/tables/{layered['name']['table_id']}")
    assert "name" not in [c["name"] for c in core.json()["columns"]]
    assert mapping_sql(warehouse, layered["upper"])[0] == "unmapped"
    mart = warehouse.client("viewer").get(
        f"{base(warehouse)}/tables/{layered['name_m']['table_id']}"
    )
    assert "name" not in [c["name"] for c in mart.json()["columns"]]
    names = get_kpi(warehouse, layered["kpi"])
    assert names["formula_sql"] in ("", None)
    assert rows(warehouse) == []


def test_a_rejected_removed_column_is_kept(layered, warehouse):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "removed_column"))

    assert "name" in columns_of(warehouse, layered["stg"])
    assert get_column(warehouse, layered["name"])["name"] == "name"


def test_a_waiting_removal_is_what_the_staging_check_reports(layered, warehouse):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])
    [[warehouse_id]] = query(warehouse, "select id from data_warehouses")
    stg_name = uuid.UUID(columns_of(warehouse, layered["stg"])["name"]["id"])

    with Session(warehouse.app.state.engine) as db:
        assert waiting_removals(db, warehouse_id) == {stg_name}
    decide(warehouse, "accept", row(warehouse, "removed_column"))
    with Session(warehouse.app.state.engine) as db:
        assert waiting_removals(db, warehouse_id) == set()


# -- 4 Removed table ----------------------------------------------------------------------


def test_accepting_a_removed_table_deletes_it_and_what_copies_it(layered, warehouse):
    remove_source(warehouse, "table", layered["ids"]["customers"]["id"])
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_table")
    assert (found["object_label"], found["before"]) == ("stg_crm_public_customers", "2 columns")
    assert [r["kind"] for r in rows(warehouse)] == ["removed_table"]

    listed = impact(warehouse, found)
    assert listed[0] == ("staging", "delete", "stg_crm_public_customers", "and its 2 columns")
    assert ("core", "delete", "core.dim_customer.name", "direct copy: deleted") in listed
    assert ("kpi", "not_linked", "Names", "links and formula removed") in listed

    decide(warehouse, "accept", found)

    assert staging_tables(warehouse) == {}
    assert mapping_sql(warehouse, layered["upper"])[0] == "unmapped"
    assert rows(warehouse) == []


def test_a_rejected_removed_table_is_kept(layered, warehouse):
    remove_source(warehouse, "table", layered["ids"]["customers"]["id"])
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "removed_table"))

    assert "stg_crm_public_customers" in staging_tables(warehouse)


# -- 5 Type changed -----------------------------------------------------------------------


def test_accepting_a_type_change_retypes_direct_copies_and_marks_derived_for_review(
    layered, warehouse
):
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(80)", True)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "retyped")
    assert (found["before"], found["after"]) == ("string(40)", "string(80)")

    assert impact(warehouse, found) == [
        ("staging", "retype", "stg_crm_public_customers.name", "string(80)"),
        ("core", "retype", "core.dim_customer.name", "direct copy: retyped to string(80)"),
        (
            "core",
            "needs_review",
            "core.dim_customer.name_upper",
            "Kept as it is. Its mapping reads `name`, which becomes string(80); "
            "check whether `name_upper`'s type should change too.",
        ),
        ("mart", "retype", "mart.dim_customer_m.name", "direct copy: retyped to string(80)"),
    ]
    decide(warehouse, "accept", found)

    assert columns_of(warehouse, layered["stg"])["name"]["data_type"]["length"] == 80
    assert get_column(warehouse, layered["name"])["data_type"]["length"] == 80
    assert get_column(warehouse, layered["name_m"])["data_type"]["length"] == 80
    assert get_column(warehouse, layered["upper"])["review_flags"] == []


def test_a_rejected_type_change_keeps_the_old_type(layered, warehouse):
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(80)", True)
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "retyped"))

    assert columns_of(warehouse, layered["stg"])["name"]["data_type"]["length"] == 40
    assert get_column(warehouse, layered["name"])["data_type"]["length"] == 40


def test_a_type_change_on_a_hashed_column_is_no_row(layered, warehouse):
    name = layered["ids"]["customers"]["columns"]["name"]
    accept_pii(warehouse, str(name))
    stg_name = columns_of(warehouse, layered["stg"])["name"]
    mapping = warehouse.client("viewer").get(
        f"{base(warehouse)}/staging/columns/{stg_name['id']}/mapping"
    )
    hashed = warehouse.client("editor").put(
        f"{base(warehouse)}/staging/columns/{stg_name['id']}/mapping",
        json={"mapping_type": "hashed", "version": mapping.json()["version"]},
    )
    assert hashed.status_code == 200, hashed.text
    set_definition(warehouse, name, "varchar(80)", True)

    snapshot(warehouse, layered["system"])

    assert rows(warehouse) == []


# -- 6 and 7 Nullability ------------------------------------------------------------------


def test_accepting_now_nullable_makes_direct_copies_nullable_and_marks_derived_for_review(
    layered, warehouse
):
    source = layered["ids"]["customers"]["columns"]["name"]
    set_definition(warehouse, source, "varchar(40)", False)
    snapshot(warehouse, layered["system"])
    decide(warehouse, "accept", row(warehouse, "now_not_null"))
    assert not columns_of(warehouse, layered["stg"])["name"]["is_nullable"]

    set_definition(warehouse, source, "varchar(40)", True)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "now_nullable")
    assert (found["before"], found["after"]) == ("not null", "null")
    assert impact(warehouse, found) == [
        ("staging", "make_nullable", "stg_crm_public_customers.name", ""),
        ("core", "make_nullable", "core.dim_customer.name", "direct copy: made nullable"),
        (
            "core",
            "needs_review",
            "core.dim_customer.name_upper",
            "Kept NOT NULL. Its mapping reads `name`, which can now be null; "
            "check the mapping or allow nulls.",
        ),
        ("mart", "make_nullable", "mart.dim_customer_m.name", "direct copy: made nullable"),
    ]

    decide(warehouse, "accept", found)

    assert columns_of(warehouse, layered["stg"])["name"]["is_nullable"]
    assert get_column(warehouse, layered["name"])["is_nullable"]
    assert get_column(warehouse, layered["name_m"])["is_nullable"]


def test_a_rejected_now_nullable_stays_not_null(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    set_definition(warehouse, source, "varchar(40)", False)
    snapshot(warehouse, layered["system"])
    decide(warehouse, "accept", row(warehouse, "now_not_null"))
    set_definition(warehouse, source, "varchar(40)", True)
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "now_nullable"))

    assert not columns_of(warehouse, layered["stg"])["name"]["is_nullable"]


def test_now_not_null_changes_staging_only(layered, warehouse):
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(40)", False)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "now_not_null")

    assert impact(warehouse, found) == [
        ("staging", "make_not_null", "stg_crm_public_customers.name", "")
    ]
    decide(warehouse, "accept", found)

    assert not columns_of(warehouse, layered["stg"])["name"]["is_nullable"]
    assert not get_column(warehouse, layered["name"])["is_nullable"]  # as it was


def test_a_rejected_now_not_null_stays_nullable(layered, warehouse):
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(40)", False)
    snapshot(warehouse, layered["system"])

    decide(warehouse, "reject", row(warehouse, "now_not_null"))

    assert columns_of(warehouse, layered["stg"])["name"]["is_nullable"]


# -- 8 Renamed ----------------------------------------------------------------------------


def renamed_in_source(roles: RoleClients, layered: dict) -> dict:
    """``name`` dropped and ``full_name`` added, then marked as a rename: one Renamed row."""
    remove_source(roles, "column", layered["ids"]["customers"]["columns"]["name"])
    add_source_column(roles, layered["ids"]["customers"]["id"], "full_name", "varchar(40)")
    snapshot(roles, layered["system"])
    assert sorted(r["kind"] for r in rows(roles)) == ["new_column", "removed_column"]
    response = roles.client("editor").post(
        f"{path(roles)}/{row(roles, 'removed_column')['id']}/rename",
        json={"new_change_id": row(roles, "new_column")["id"]},
    )
    assert response.status_code == 204, response.text
    [found] = rows(roles)
    return found


def test_mark_as_rename_confirms_it_on_the_source_schema_and_makes_one_renamed_row(
    layered, warehouse
):
    found = renamed_in_source(warehouse, layered)

    assert (found["kind"], found["object_label"], found["before"], found["after"]) == (
        "renamed",
        "stg_crm_public_customers.name",
        "name",
        "full_name",
    )
    [source] = query(
        warehouse,
        "select name, status from src_columns where id = :id",
        id=layered["ids"]["customers"]["columns"]["name"],
    )
    assert tuple(source) == ("full_name", "present")
    [entry] = audit_listed(warehouse, action="rename")
    assert (entry["entity_type"], entry["object_name"]) == (
        "source_column",
        "public.customers.full_name",
    )
    assert (entry["old"]["name"], entry["new"]["name"]) == ("name", "full_name")


def test_accepting_a_rename_renames_staging_and_direct_copies_and_rewrites_the_rest(
    layered, warehouse
):
    found = renamed_in_source(warehouse, layered)
    listed = impact(warehouse, found)
    assert listed[0] == (
        "staging",
        "rename",
        "stg_crm_public_customers.name → full_name",
        "load SQL fixed",
    )

    decide(warehouse, "accept", found)

    stg = columns_of(warehouse, layered["stg"])
    assert "full_name" in stg and "name" not in stg
    [sql] = query(
        warehouse,
        "select m.sql_expression from column_mappings m where m.dw_column_id = :id",
        id=stg["full_name"]["id"],
    )[0]
    assert sql == "public.customers.full_name"
    assert get_column(warehouse, layered["name"])["name"] == "full_name"
    assert mapping_sql(warehouse, layered["upper"]) == (
        "derived",
        "UPPER(stg_crm_public_customers.full_name)",
    )
    assert get_column(warehouse, layered["name_m"])["name"] == "full_name"
    assert get_kpi(warehouse, layered["kpi"])["formula_sql"] == (
        "SELECT COUNT(DISTINCT full_name) FROM dim_customer_m"
    )
    assert rows(warehouse) == []


def test_a_rejected_rename_keeps_the_name_and_still_fixes_the_load_sql(layered, warehouse):
    found = renamed_in_source(warehouse, layered)

    decide(warehouse, "reject", found)

    stg = columns_of(warehouse, layered["stg"])
    assert "name" in stg
    [sql] = query(
        warehouse,
        "select m.sql_expression from column_mappings m where m.dw_column_id = :id",
        id=stg["name"]["id"],
    )[0]
    assert sql == "public.customers.full_name"
    assert get_column(warehouse, layered["name"])["name"] == "name"
    snapshot(warehouse, layered["system"])
    assert rows(warehouse) == []  # nothing differs any more


def test_a_rename_confirmed_on_the_source_page_turns_the_rows_into_a_renamed_row(
    layered, warehouse
):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    added = add_source_column(
        warehouse, layered["ids"]["customers"]["id"], "full_name", "varchar(40)"
    )
    snapshot(warehouse, layered["system"])
    merged = warehouse.client("editor").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{layered['system']}/renames",
        json={
            "object_type": "column",
            "removed_id": str(layered["ids"]["customers"]["columns"]["name"]),
            "added_id": str(added),
        },
    )
    assert merged.status_code == 200, merged.text

    assert [r["kind"] for r in rows(warehouse)] == ["renamed"]


def test_only_a_removed_and_a_new_column_of_one_table_can_be_marked_as_a_rename(layered, warehouse):
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(80)", True)
    add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")
    snapshot(warehouse, layered["system"])

    response = warehouse.client("editor").post(
        f"{path(warehouse)}/{row(warehouse, 'retyped')['id']}/rename",
        json={"new_change_id": row(warehouse, "new_column")["id"]},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_rename"


# -- Snapshots, freshness, notifications, permissions -------------------------------------


def test_a_newer_snapshot_replaces_the_rows_still_waiting(layered, warehouse):
    email = add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")
    snapshot(warehouse, layered["system"])
    first = row(warehouse, "new_column")

    run(warehouse, "delete from src_columns where id = :id", id=email)
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["name"], "varchar(80)", True)
    snapshot(warehouse, layered["system"])

    listed = rows(warehouse)
    assert [r["kind"] for r in listed] == ["retyped"]
    assert listed[0]["snapshot_id"] != first["snapshot_id"]
    missing = warehouse.client("editor").post(
        f"{path(warehouse)}/accept", json={"change_ids": [first["id"]]}
    )
    assert missing.status_code == 404


def test_accept_applies_the_impact_as_it_is_then_not_as_it_was_opened(layered, warehouse):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_column")
    opened = impact(warehouse, found)
    assert not any(label == "core.dim_customer.name_lower" for _, _, label, _ in opened)
    # A derived column starts reading it after the row was opened.
    lower = column(warehouse, layered["name"]["table_id"], "name_lower")
    map_column(warehouse, lower, "LOWER(stg_crm_public_customers.name)", "derived")

    decide(warehouse, "accept", found)

    assert mapping_sql(warehouse, lower)[0] == "unmapped"


def test_a_snapshot_that_adds_rows_notifies_owners_and_editors(layered, warehouse):
    warehouse.client("viewer")
    add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")

    snapshot(warehouse, layered["system"])

    for role, expected in (("editor", 1), ("owner", 1), ("viewer", 0)):
        unread = warehouse.client(role).get("/api/v1/notifications").json()["items"]
        found = [n for n in unread if n["kind"] == "source_changes"]
        assert len(found) == expected, role
        if expected:
            assert found[0]["ref_type"] == "staging_source_changes"
            assert found[0]["ref_id"] == str(layered["system"])


def test_a_viewer_reads_but_cannot_decide(layered, warehouse):
    add_source_column(warehouse, layered["ids"]["customers"]["id"], "email")
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "new_column")

    for verb in ("accept", "reject"):
        response = warehouse.client("viewer").post(
            f"{path(warehouse)}/{verb}", json={"change_ids": [found["id"]]}
        )
        assert response.status_code == 403
    assert rows(warehouse) == [found]


def test_accept_selected_applies_every_row_at_once(layered, warehouse):
    customers = layered["ids"]["customers"]
    add_source_column(warehouse, customers["id"], "email")
    set_definition(warehouse, customers["columns"]["id"], "bigint", True)
    snapshot(warehouse, layered["system"])

    assert decide(warehouse, "accept", *rows(warehouse)) == 2

    columns = columns_of(warehouse, layered["stg"])
    assert "email" in columns and columns["id"]["data_type"]["type"] == "bigint"
    assert rows(warehouse) == []


def test_a_real_extraction_lists_its_source_changes_and_notifies(
    warehouse: RoleClients, sample_source
):
    from tests.sources.test_extraction import add_system as add_extraction_system
    from tests.sources.test_extraction import connect, extract

    system = add_extraction_system(warehouse)
    connect(warehouse, system, sample_source.connection_body())

    job = extract(warehouse, system)

    assert job["status"] == "succeeded"
    assert {r["kind"] for r in rows(warehouse)} == {"new_table"}
    assert staging_tables(warehouse) == {}
    unread = warehouse.client("editor").get("/api/v1/notifications").json()["items"]
    assert [n["kind"] for n in unread if n["kind"] == "source_changes"] == ["source_changes"]


def test_a_failing_snapshot_hook_is_logged_and_does_not_raise(caplog: pytest.LogCaptureFixture):
    from dawam.platform.hooks import notify_snapshot_created

    def broken(*_args) -> None:
        raise RuntimeError("boom")

    notify_snapshot_created(broken, uuid.uuid4(), uuid.uuid4(), None)

    assert "following a new Snapshot failed" in caplog.text


def test_each_row_says_what_it_reaches(layered, warehouse):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    set_definition(warehouse, layered["ids"]["customers"]["columns"]["id"], "bigint", True)
    snapshot(warehouse, layered["system"])

    assert row(warehouse, "removed_column")["reaches"] == {"core": 2, "mart": 1, "kpi": 1}
    assert row(warehouse, "retyped")["reaches"] == {"core": 0, "mart": 0, "kpi": 0}


def test_an_edited_load_expression_is_no_rename(layered, warehouse):
    stg_name = columns_of(warehouse, layered["stg"])["name"]["id"]
    run(
        warehouse,
        "update column_mappings set sql_expression = :expr where dw_column_id = :id",
        expr='CAST("public"."customers"."name" AS varchar(40))',
        id=stg_name,
    )

    snapshot(warehouse, layered["system"])

    assert rows(warehouse) == []


def test_a_rename_rewrites_the_name_in_an_edited_load_expression(layered, warehouse):
    stg_name = columns_of(warehouse, layered["stg"])["name"]["id"]
    run(
        warehouse,
        "update column_mappings set sql_expression = :expr where dw_column_id = :id",
        expr='CAST("public"."customers"."name" AS varchar(40))',
        id=stg_name,
    )
    found = renamed_in_source(warehouse, layered)

    decide(warehouse, "reject", found)

    [[sql]] = query(
        warehouse,
        "select sql_expression from column_mappings where dw_column_id = :id",
        id=stg_name,
    )
    assert sql == 'CAST("public"."customers"."full_name" AS varchar(40))'
    snapshot(warehouse, layered["system"])
    assert rows(warehouse) == []


def test_a_row_cannot_be_marked_as_a_rename_of_itself(layered, warehouse):
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])
    removed = row(warehouse, "removed_column")

    response = warehouse.client("editor").post(
        f"{path(warehouse)}/{removed['id']}/rename", json={"new_change_id": removed["id"]}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_rename"


def test_accept_checks_the_source_again_and_deletes_nothing_that_came_back(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    remove_source(warehouse, "column", source)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_column")
    # The column is back in the source after the list was loaded.
    run(warehouse, "update src_columns set status = 'present' where id = :id", id=source)

    assert decide(warehouse, "accept", found) == 0

    assert "name" in columns_of(warehouse, layered["stg"])
    assert get_column(warehouse, layered["name"])["name"] == "name"
    assert rows(warehouse) == []


def test_accept_takes_a_rename_confirmed_after_the_list_was_loaded(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    remove_source(warehouse, "column", source)
    added = add_source_column(
        warehouse, layered["ids"]["customers"]["id"], "full_name", "varchar(40)"
    )
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_column")
    merged = warehouse.client("editor").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{layered['system']}/renames",
        json={"object_type": "column", "removed_id": str(source), "added_id": str(added)},
    )
    assert merged.status_code == 200, merged.text

    assert decide(warehouse, "accept", found) == 0  # not deleted: it is a Renamed row now

    assert "name" in columns_of(warehouse, layered["stg"])
    assert [r["kind"] for r in rows(warehouse)] == ["renamed"]


def test_the_staging_check_follows_the_rows_without_a_design_change(layered, warehouse):
    def removal_failures() -> list[dict]:
        response = warehouse.client("viewer").get(f"{base(warehouse)}/score")
        assert response.status_code == 200, response.text
        return [
            f
            for f in response.json()["failed_checks"]
            if f["check_code"] == "no_source_removed_inputs"
        ]

    assert removal_failures() == []
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    snapshot(warehouse, layered["system"])
    assert removal_failures()

    decide(warehouse, "reject", row(warehouse, "removed_column"))

    assert removal_failures() == []


def test_a_column_staged_before_its_source_name_was_recorded_keeps_a_pending_rename(
    layered, warehouse
):
    stg_name = columns_of(warehouse, layered["stg"])["name"]["id"]
    run(warehouse, "update dw_columns set generated = null where id = :id", id=stg_name)
    source = layered["ids"]["customers"]["columns"]["name"]
    remove_source(warehouse, "column", source)
    added = add_source_column(
        warehouse, layered["ids"]["customers"]["id"], "full_name", "varchar(40)"
    )
    merged = warehouse.client("editor").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{layered['system']}/renames",
        json={"object_type": "column", "removed_id": str(source), "added_id": str(added)},
    )
    assert merged.status_code == 200, merged.text

    snapshot(warehouse, layered["system"])

    [found] = rows(warehouse)
    assert (found["kind"], found["before"], found["after"]) == ("renamed", "name", "full_name")


def test_a_legacy_column_with_an_edited_expression_is_no_rename(layered, warehouse):
    stg_name = columns_of(warehouse, layered["stg"])["name"]["id"]
    run(warehouse, "update dw_columns set generated = null where id = :id", id=stg_name)
    run(
        warehouse,
        "update column_mappings set sql_expression = :expr where dw_column_id = :id",
        expr="UPPER(public.customers.nm)",
        id=stg_name,
    )

    snapshot(warehouse, layered["system"])

    assert rows(warehouse) == []


def test_opening_a_row_writes_nothing_even_when_the_source_moved_on(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    remove_source(warehouse, "column", source)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "removed_column")
    run(warehouse, "update src_columns set status = 'present' where id = :id", id=source)
    before = query(warehouse, "select id, kind, status from staging_source_changes")

    assert impact(warehouse, found) == []  # nothing differs any more

    assert query(warehouse, "select id, kind, status from staging_source_changes") == before


def test_a_rename_rewrites_only_its_own_schema_in_an_edited_expression(layered, warehouse):
    stg_name = columns_of(warehouse, layered["stg"])["name"]["id"]
    run(
        warehouse,
        "update column_mappings set sql_expression = :expr where dw_column_id = :id",
        expr="COALESCE(public.customers.name, archive.customers.name)",
        id=stg_name,
    )
    found = renamed_in_source(warehouse, layered)

    decide(warehouse, "accept", found)

    [[sql]] = query(
        warehouse,
        "select sql_expression from column_mappings where dw_column_id = :id",
        id=stg_name,
    )
    assert sql == "COALESCE(public.customers.full_name, archive.customers.name)"


def test_staging_generation_clears_the_new_table_rows_it_made_obsolete(
    warehouse: RoleClients,
):
    system = add_system(warehouse)
    seed(warehouse, system, "public", {"customers": CUSTOMER, "orders": CUSTOMER})
    snapshot(warehouse, system)
    found = rows(warehouse)
    assert sorted(r["kind"] for r in found) == ["new_table", "new_table"]

    assert generate(warehouse).status_code == 200

    [[waiting]] = query(warehouse, "select count(*) from staging_source_changes")
    assert waiting == 0  # cleared by generation itself, not only on the next read
    assert rows(warehouse) == []
    # A stale row held from before still adds no second table.
    assert decide_status(warehouse, "accept", found[0]) == 404
    assert sorted(staging_tables(warehouse)) == [
        "stg_crm_public_customers",
        "stg_crm_public_orders",
    ]


def test_accepting_a_new_table_row_staged_in_the_meantime_adds_nothing(warehouse: RoleClients):
    system = add_system(warehouse)
    seed(warehouse, system, "public", {"customers": CUSTOMER})
    snapshot(warehouse, system)
    found = row(warehouse, "new_table")
    # Staging gains the table outside Source changes, without anything listed again.
    assert generate(warehouse).status_code == 200
    run(
        warehouse,
        "insert into staging_source_changes select * from json_populate_record("
        "null::staging_source_changes, cast(:row as json))",
        row=__import__("json").dumps(
            {
                "id": found["id"],
                "data_warehouse_id": str(query(warehouse, "select id from data_warehouses")[0][0]),
                "source_system_id": found["source_system_id"],
                "snapshot_id": found["snapshot_id"],
                "snapshot_taken_at": found["snapshot_taken_at"],
                "kind": "new_table",
                "status": "waiting",
                "source_table_id": found["source_table_id"],
                "object_label": found["object_label"],
                "created_at": found["snapshot_taken_at"],
            }
        ),
    )

    warehouse.client("editor").post(f"{path(warehouse)}/accept", json={"change_ids": [found["id"]]})

    assert list(staging_tables(warehouse)) == ["stg_crm_public_customers"]
    [[count]] = query(warehouse, "select count(*) from dw_tables where layer = 'staging'")
    assert count == 1


def decide_status(roles: RoleClients, verb: str, *found: dict) -> int:
    return (
        roles.client("editor")
        .post(f"{path(roles)}/{verb}", json={"change_ids": [r["id"] for r in found]})
        .status_code
    )


def test_a_removed_table_deletes_the_direct_copies_of_its_columns_in_a_table_mapped_from_it(
    warehouse: RoleClients,
):
    system = add_system(warehouse)
    ids = seed(warehouse, system, "sales", {"legacy_notes": [("id", "integer"), ("note", "text")]})
    assert generate(warehouse).status_code == 200
    snapshot(warehouse, system)
    notes = table(warehouse, "dim_customer_note", "core")
    branch = warehouse.client("editor").post(
        f"{base(warehouse)}/tables/{notes['id']}/mapping/branches",
        json={"name": "Notes", "driving_input": "stg_crm_sales_legacy_notes"},
    )
    assert branch.status_code == 201, branch.text
    note = column(warehouse, notes["id"], "note")
    map_column(warehouse, note, "stg_crm_sales_legacy_notes.note")
    noted = kpi(warehouse, "Notes", "SELECT COUNT(note) FROM dim_customer_note", [note])
    remove_source(warehouse, "table", ids["legacy_notes"]["id"])
    snapshot(warehouse, system)
    found = row(warehouse, "removed_table")

    listed = impact(warehouse, found)

    assert listed[0][:3] == ("staging", "delete", "stg_crm_sales_legacy_notes")
    assert ("core", "delete", "core.dim_customer_note.note", "direct copy: deleted") in listed
    assert ("core", "unmap", "core.dim_customer_note") in [i[:3] for i in listed]
    assert ("kpi", "not_linked", "Notes", "links and formula removed") in listed
    assert found["reaches"]["core"] >= 1 and found["reaches"]["kpi"] == 1

    decide(warehouse, "accept", found)

    kept = warehouse.client("viewer").get(f"{base(warehouse)}/tables/{notes['id']}")
    assert kept.status_code == 200  # the table stays, unmapped
    assert "note" not in [c["name"] for c in kept.json()["columns"]]
    assert get_kpi(warehouse, noted)["formula_sql"] in ("", None)


def renamed_table_in_source(roles: RoleClients, layered: dict) -> dict:
    """``customers`` dropped and ``clients`` added in the same schema: two rows."""
    remove_source(roles, "table", layered["ids"]["customers"]["id"])
    seed(roles, layered["system"], "public", {"clients": CUSTOMER})
    snapshot(roles, layered["system"])
    assert sorted(r["kind"] for r in rows(roles)) == ["new_table", "removed_table"]
    return {"removed": row(roles, "removed_table"), "added": row(roles, "new_table")}


def mark_table_rename(roles: RoleClients, layered: dict) -> dict:
    pair = renamed_table_in_source(roles, layered)
    response = roles.client("editor").post(
        f"{path(roles)}/{pair['removed']['id']}/rename",
        json={"new_change_id": pair["added"]["id"]},
    )
    assert response.status_code == 204, response.text
    [found] = rows(roles)
    return found


def load_sql(roles: RoleClients, table_id: str) -> dict[str, str]:
    return {
        name: sql
        for name, sql in query(
            roles,
            "select c.name, m.sql_expression from dw_columns c join column_mappings m"
            " on m.dw_column_id = c.id where c.table_id = :t and m.branch_id is null",
            t=table_id,
        )
    }


def test_a_removed_and_a_new_table_of_one_schema_list_the_schema_for_the_rename_picker(
    layered, warehouse
):
    pair = renamed_table_in_source(warehouse, layered)

    assert pair["removed"]["source_schema"] == pair["added"]["source_schema"] == "public"


def test_marking_a_table_rename_confirms_it_on_the_source_schema_and_makes_one_renamed_row(
    layered, warehouse
):
    found = mark_table_rename(warehouse, layered)

    assert (found["kind"], found["object_label"], found["before"], found["after"]) == (
        "renamed",
        "stg_crm_public_customers",
        "stg_crm_public_customers",
        "stg_crm_public_clients",
    )
    assert (found["source_column_id"], found["dw_column_id"]) == (None, None)
    # The Core mappings that name the Staging Table are rewritten; Mart and the KPI read
    # Core, which keeps its names.
    assert found["reaches"] == {"core": 2, "mart": 0, "kpi": 0}
    assert found["reaches"] == reach_of(warehouse, found)
    [source] = query(
        warehouse,
        "select name, status from src_tables where id = :id",
        id=layered["ids"]["customers"]["id"],
    )
    assert tuple(source) == ("clients", "present")


def test_accepting_a_table_rename_renames_staging_fixes_the_load_and_rewrites_downstream(
    layered, warehouse
):
    branch = warehouse.client("editor").post(
        f"{base(warehouse)}/tables/{layered['name']['table_id']}/mapping/branches",
        json={
            "name": "All",
            "driving_input": "stg_crm_public_customers",
            "filters": "stg_crm_public_customers.id > 0",
        },
    )
    assert branch.status_code == 201, branch.text
    found = mark_table_rename(warehouse, layered)
    assert impact(warehouse, found)[0] == (
        "staging",
        "rename",
        "stg_crm_public_customers → stg_crm_public_clients",
        "load SQL fixed",
    )

    decide(warehouse, "accept", found)

    tables = staging_tables(warehouse)
    assert "stg_crm_public_clients" in tables and "stg_crm_public_customers" not in tables
    assert tables["stg_crm_public_clients"]["id"] == layered["stg"]["id"]  # the same table
    sql = load_sql(warehouse, layered["stg"]["id"])
    assert (sql["id"], sql["name"]) == ("public.clients.id", "public.clients.name")
    assert mapping_sql(warehouse, layered["name"]) == ("direct", "stg_crm_public_clients.name")
    assert mapping_sql(warehouse, layered["upper"]) == (
        "derived",
        "UPPER(stg_crm_public_clients.name)",
    )
    [saved] = (
        warehouse.client("viewer")
        .get(f"{base(warehouse)}/tables/{layered['name']['table_id']}/mapping")
        .json()["branches"]
    )
    assert (saved["driving_input"], saved["filters"]) == (
        "stg_crm_public_clients",
        "stg_crm_public_clients.id > 0",
    )
    assert get_column(warehouse, layered["name"])["name"] == "name"  # nothing deleted
    assert get_kpi(warehouse, layered["kpi"])["formula_sql"] == (
        "SELECT COUNT(DISTINCT name) FROM dim_customer_m"
    )
    broken = query(
        warehouse,
        "select count(*) from column_mappings where cast(validation as text) like '%broken%'",
    )
    assert broken[0][0] == 0
    assert rows(warehouse) == []
    snapshot(warehouse, layered["system"])
    assert rows(warehouse) == []  # nothing differs any more


def test_a_rejected_table_rename_keeps_the_name_and_still_fixes_the_load_sql(layered, warehouse):
    found = mark_table_rename(warehouse, layered)

    decide(warehouse, "reject", found)

    assert "stg_crm_public_customers" in staging_tables(warehouse)
    sql = load_sql(warehouse, layered["stg"]["id"])
    assert sql["name"] == "public.clients.name"
    assert mapping_sql(warehouse, layered["name"]) == ("direct", "stg_crm_public_customers.name")
    snapshot(warehouse, layered["system"])
    assert rows(warehouse) == []


def test_a_table_rename_confirmed_on_the_source_page_turns_the_rows_into_a_renamed_row(
    layered, warehouse
):
    remove_source(warehouse, "table", layered["ids"]["customers"]["id"])
    added = seed(warehouse, layered["system"], "public", {"clients": CUSTOMER})
    snapshot(warehouse, layered["system"])
    merged = warehouse.client("editor").post(
        f"/api/v1/workspaces/{warehouse.workspace_id}/systems/{layered['system']}/renames",
        json={
            "object_type": "table",
            "removed_id": str(layered["ids"]["customers"]["id"]),
            "added_id": str(added["clients"]["id"]),
        },
    )
    assert merged.status_code == 200, merged.text

    [found] = rows(warehouse)
    assert (found["kind"], found["after"]) == ("renamed", "stg_crm_public_clients")


@pytest.mark.parametrize("other", ["system", "schema", "column"])
def test_a_removed_table_is_marked_only_as_renamed_to_a_new_table_of_its_schema(
    layered, warehouse, other
):
    if other == "column":  # a New column of another staged table of the schema
        orders = seed(warehouse, layered["system"], "public", {"orders": CUSTOMER})
        snapshot(warehouse, layered["system"])
        decide(warehouse, "accept", row(warehouse, "new_table"))
        add_source_column(warehouse, orders["orders"]["id"], "email")
    remove_source(warehouse, "table", layered["ids"]["customers"]["id"])
    if other == "system":
        erp = add_system(warehouse, "erp")
        seed(warehouse, erp, "public", {"clients": CUSTOMER})
        snapshot(warehouse, erp)
    elif other == "schema":
        seed(warehouse, layered["system"], "sales", {"clients": CUSTOMER})
    snapshot(warehouse, layered["system"])
    added = row(warehouse, "new_column" if other == "column" else "new_table")

    response = warehouse.client("editor").post(
        f"{path(warehouse)}/{row(warehouse, 'removed_table')['id']}/rename",
        json={"new_change_id": added["id"]},
    )

    assert response.status_code == 422


def test_a_table_rename_and_a_column_rename_in_it_are_accepted_together(layered, warehouse):
    mark_table_rename(warehouse, layered)
    remove_source(warehouse, "column", layered["ids"]["customers"]["columns"]["name"])
    add_source_column(warehouse, layered["ids"]["customers"]["id"], "full_name", "varchar(40)")
    snapshot(warehouse, layered["system"])
    response = warehouse.client("editor").post(
        f"{path(warehouse)}/{row(warehouse, 'removed_column')['id']}/rename",
        json={"new_change_id": row(warehouse, "new_column")["id"]},
    )
    assert response.status_code == 204, response.text
    found = rows(warehouse)
    assert sorted((r["kind"], r["dw_column_id"] is None) for r in found) == [
        ("renamed", False),
        ("renamed", True),
    ]

    decide(warehouse, "accept", *found)

    tables = staging_tables(warehouse)
    assert tables["stg_crm_public_clients"]["id"] == layered["stg"]["id"]
    sql = load_sql(warehouse, layered["stg"]["id"])
    assert sql["full_name"] == "public.clients.full_name"
    assert sql["id"] == "public.clients.id"
    assert get_column(warehouse, layered["name"])["name"] == "full_name"
    assert mapping_sql(warehouse, layered["upper"]) == (
        "derived",
        "UPPER(stg_crm_public_clients.full_name)",
    )
    assert rows(warehouse) == []


def test_a_table_staged_before_its_source_name_was_recorded_keeps_a_pending_rename(
    layered, warehouse
):
    run(warehouse, "update dw_tables set generated = null where id = :id", id=layered["stg"]["id"])

    found = mark_table_rename(warehouse, layered)

    assert (found["kind"], found["after"]) == ("renamed", "stg_crm_public_clients")


def reach_of(roles: RoleClients, found: dict) -> dict[str, int]:
    """What the row's impact lists: its distinct objects per Layer."""
    response = roles.client("viewer").post(
        f"{path(roles)}/impact", json={"change_ids": [found["id"]]}
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    return {
        layer: len({(i["object_type"], i["object_id"]) for i in items if i["layer"] == layer})
        for layer in ("core", "mart", "kpi")
    }


def test_reaches_counts_what_the_impact_lists_not_every_reader(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    set_definition(warehouse, source, "varchar(40)", False)
    snapshot(warehouse, layered["system"])
    decide(warehouse, "accept", row(warehouse, "now_not_null"))
    core = layered["name"]["table_id"]
    # Readers a nullability change leaves as they are: an already-nullable direct copy and
    # a nullable derived column.
    copy = column(warehouse, core, "name_copy", is_nullable=True)
    map_column(warehouse, copy, "stg_crm_public_customers.name")
    lower = column(warehouse, core, "name_lower", is_nullable=True)
    map_column(warehouse, lower, "LOWER(stg_crm_public_customers.name)", "derived")
    set_definition(warehouse, source, "varchar(40)", True)
    snapshot(warehouse, layered["system"])

    found = row(warehouse, "now_nullable")

    assert (
        found["reaches"]
        == reach_of(warehouse, found)
        == {
            "core": 2,
            "mart": 1,
            "kpi": 0,
        }
    )
    remove_source(warehouse, "column", source)
    snapshot(warehouse, layered["system"])
    removed = row(warehouse, "removed_column")
    assert removed["reaches"] == reach_of(warehouse, removed)


def test_a_row_the_source_moved_on_from_reaches_what_opening_it_shows(layered, warehouse):
    source = layered["ids"]["customers"]["columns"]["name"]
    set_definition(warehouse, source, "varchar(80)", True)
    snapshot(warehouse, layered["system"])
    found = row(warehouse, "retyped")
    remove_source(warehouse, "column", source)  # gone since the row was listed

    service = SourceChangesService(
        warehouse.app.state.engine,
        workspaces=WorkspaceService(warehouse.app.state.engine, clock=_now),
        clock=_now,
        downstream=warehouse.app.state.downstream,
    )
    with Session(warehouse.app.state.engine) as db:
        record = db.get(StagingSourceChangeRecord, uuid.UUID(found["id"]))
        dw = db.get(DataWarehouseRecord, record.data_warehouse_id)
        [view] = service._views(db, dw, [record])

    # Explained as the removal it is now: direct copies deleted, the KPI Not linked.
    assert view.reaches == reach_of(warehouse, found) == {"core": 2, "mart": 1, "kpi": 1}
