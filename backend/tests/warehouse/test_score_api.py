"""The DW score, end to end (spec §6.11, stories 114-118, 121): recalculation after design
changes, the stored trend and latest results, and the assistant's ``get_checks`` tool."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from dawam.modules.warehouse import ScoreScheduler, ScoreService
from dawam.modules.workspaces import WorkspaceService
from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.roles import RoleClients
from tests.warehouse.test_column_mappings import (
    _staging_table,
    _warehouse_id,
    base,
    column,
    mapping_path,
    table,
)
from tests.warehouse.test_mapping_branches import add_branch, put_branch_column

model = test_chat.model
"""The assistant tests' fixture: an assigned agent model."""

GRAIN = "One row per order line"


@pytest.fixture
def warehouse(roles: RoleClients) -> RoleClients:
    response = roles.client("editor").post(base(roles), json={"target_platform": "postgresql"})
    assert response.status_code == 201, response.text
    return roles


def score(roles: RoleClients, role="viewer") -> dict:
    response = roles.client(role).get(f"{base(roles)}/score")
    assert response.status_code == 200, response.text
    return response.json()


def history(roles: RoleClients) -> list[dict]:
    response = roles.client("viewer").get(f"{base(roles)}/score/history")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def failed(result: dict, code: str) -> list[dict]:
    return [f for f in result["failed_checks"] if f["check_code"] == code]


def names(checks: list[dict]) -> list[str]:
    return [c["object_name"] for c in checks]


def layer(result: dict, name: str) -> dict:
    return next(item for item in result["layers"] if item["layer"] == name)


def fact(roles: RoleClients, name="fact_sales", layer="core", **body) -> dict:
    payload = {"layer": layer, "name": name, "kind": "fact", "grain": GRAIN}
    response = roles.client("editor").post(
        f"{base(roles)}/tables", json=payload | {"fact_type": "transactional"} | body
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_the_score_needs_a_data_warehouse(roles: RoleClients):
    response = roles.client("viewer").get(f"{base(roles)}/score")
    assert response.status_code == 404
    assert roles.client("viewer").get(f"{base(roles)}/score/history").status_code == 404


def test_an_empty_model_is_not_scored(warehouse: RoleClients):
    result = score(warehouse)

    assert result["score"] is None and result["grade"] is None
    assert [(item["layer"], item["scored"]) for item in result["layers"]] == [
        ("staging", False),
        ("core", False),
        ("mart", False),
        ("kpis", False),
    ]
    assert result["failed_checks"] == []


def test_failed_checks_carry_severity_a_link_and_a_fix_hint(warehouse: RoleClients):
    sales = fact(warehouse)

    result = score(warehouse)

    [no_dimension] = failed(result, "fact_has_dimension_fk")
    assert no_dimension["severity"] == "error"
    assert no_dimension["object_name"] == "fact_sales"
    assert no_dimension["object_type"] == "table"
    assert no_dimension["link"] == f"?table={sales['id']}"
    assert no_dimension["fix_hint"]
    assert result["grade"] in ("C", "D", "F")  # an error caps the grade at C
    assert [t["name"] for t in result["tables"]] == ["fact_sales"]
    assert layer(result, "core")["scored"] and not layer(result, "mart")["scored"]


def test_a_column_check_links_to_the_column(warehouse: RoleClients):
    sales = fact(warehouse)
    amount = column(warehouse, sales["id"], "amount", "decimal", role="measure")

    [missing] = failed(score(warehouse), "measure_has_additivity")

    assert missing["object_type"] == "column" and missing["object_id"] == amount["id"]
    assert missing["link"] == f"?table={sales['id']}&column={amount['id']}"


def test_the_score_follows_every_design_change(warehouse: RoleClients):
    customers = table(warehouse, "dim_customer", "core")
    sales = fact(warehouse)
    before = score(warehouse)
    assert failed(before, "fact_has_dimension_fk")

    # Adding a foreign key to the dimension fixes the error without anyone asking for a score.
    key = warehouse.client("editor").post(
        f"{base(warehouse)}/tables/{sales['id']}/columns",
        json={
            "name": "customer_key",
            "data_type": {"type": "bigint"},
            "role": "fk",
            "references_table_id": customers["id"],
        },
    )
    assert key.status_code == 201, key.text
    after = score(warehouse)
    assert not failed(after, "fact_has_dimension_fk")
    assert after["score"] > before["score"]

    # Editing the grain away, deleting a column and the table itself are design changes too.
    patched = warehouse.client("editor").patch(
        f"{base(warehouse)}/tables/{sales['id']}",
        json={"version": 1, "grain": "x"},
    )
    assert patched.status_code == 200, patched.text
    assert len(history(warehouse)) >= 3
    deleted = warehouse.client("owner").delete(f"{base(warehouse)}/tables/{sales['id']}")
    assert deleted.status_code == 204, deleted.text
    assert [t["name"] for t in score(warehouse)["tables"]] == ["dim_customer"]


def test_a_manual_mapping_edit_recalculates(warehouse: RoleClients):
    core = table(warehouse, "crm_customer", "core")
    column(warehouse, core["id"], "full_name")
    mart = table(warehouse, "dim_customer", "mart")
    name = column(warehouse, mart["id"], "name")
    runs = len(history(warehouse))
    assert "dim_customer.name" in names(failed(score(warehouse), "column_covered"))

    saved = warehouse.client("editor").put(
        f"{mapping_path(warehouse, mart['id'])}/columns/{name['id']}",
        json={"mapping_type": "direct", "sql_expression": "crm_customer.full_name"},
    )

    assert saved.status_code == 200, saved.text
    assert "dim_customer.name" not in names(failed(score(warehouse), "column_covered"))
    assert len(history(warehouse)) > runs


def test_branch_coverage_and_deleting_a_branch_recalculate(warehouse: RoleClients):
    crm = table(warehouse, "crm_customer", "core")
    column(warehouse, crm["id"], "full_name")
    cb = table(warehouse, "cb_customer", "core")
    column(warehouse, cb["id"], "full_name")
    mart = table(warehouse, "dim_customer", "mart")
    name = column(warehouse, mart["id"], "name")
    model = {"mart": mart, "name": name}
    first = add_branch(warehouse, model).json()["branches"][0]["id"]
    second = add_branch(warehouse, model, name="CB", driving_input="cb_customer").json()[
        "branches"
    ][1]["id"]
    put_branch_column(
        warehouse,
        model,
        first,
        "name",
        mapping_type="direct",
        sql_expression="crm_customer.full_name",
    )

    [gap] = [
        f
        for f in failed(score(warehouse), "column_covered")
        if f["object_name"] == "dim_customer.name"
    ]
    assert "CB" in gap["message"]  # not mapped in the second branch

    deleted = warehouse.client("editor").delete(
        f"{mapping_path(warehouse, mart['id'])}/branches/{second}"
    )
    assert deleted.status_code in (200, 204), deleted.text
    assert "dim_customer.name" not in names(failed(score(warehouse), "column_covered"))


def test_the_naming_rules_are_scored(warehouse: RoleClients):
    table(warehouse, "customer", "core")

    [bad] = failed(score(warehouse), "naming_conventions")

    assert bad["severity"] == "warning" and "dim_" in bad["message"]
    changed = warehouse.client("editor").get(base(warehouse)).json()
    patch = warehouse.client("editor").patch(
        base(warehouse),
        json={"version": changed["version"], "naming_rules": {"dimension_prefix": ""}},
    )
    assert patch.status_code == 200, patch.text
    assert not failed(score(warehouse), "naming_conventions")


def test_staging_is_scored_apart_and_core_mappings_are_traced(warehouse: RoleClients, app):
    engine = app.state.engine
    staging_id = _staging_table(engine, _warehouse_id(engine), "stg_crm_dbo_orders", ["amt", "old"])
    flag = '[{"code": "lossy_type", "message": "NUMBER became numeric(38,10)."}]'
    with engine.begin() as conn:
        # The source dropped "old": its Removed row waits in Source changes.
        conn.execute(
            sa.text(
                "insert into staging_source_changes (id, data_warehouse_id, source_system_id,"
                " snapshot_id, snapshot_taken_at, kind, status, source_table_id,"
                " source_column_id, dw_table_id, dw_column_id, object_label, created_at)"
                " select gen_random_uuid(), t.data_warehouse_id, gen_random_uuid(),"
                " gen_random_uuid(), now(), 'removed_column', 'waiting', gen_random_uuid(),"
                " gen_random_uuid(), t.id, c.id, 'stg_crm_dbo_orders.old', now()"
                " from dw_columns c join dw_tables t on t.id = c.table_id where c.name = 'old'"
            ),
        )
        conn.execute(
            sa.text(f"update dw_columns set review_flags = '{flag}' where name = 'amt'"),
        )
    core = table(warehouse, "crm_orders", "core")
    amount = column(warehouse, core["id"], "amount")
    saved = warehouse.client("editor").put(
        f"{mapping_path(warehouse, core['id'])}/columns/{amount['id']}",
        json={
            "mapping_type": "derived",
            "sql_expression": "stg_crm_dbo_orders.amt + stg_crm_dbo_orders.old",
        },
    )
    assert saved.status_code == 200, saved.text

    result = score(warehouse)

    staging = layer(result, "staging")
    assert staging["scored"] and staging["score"] < 100
    [removed_input] = failed(result, "no_source_removed_inputs")[:1]
    assert {(f["layer"], f["severity"]) for f in failed(result, "no_source_removed_inputs")} == {
        ("core", "error"),
        ("staging", "warning"),
    }
    assert removed_input["fix_hint"]
    [unresolved] = failed(result, "review_flags_resolved")
    assert unresolved["table_id"] == str(staging_id) and "numeric(38,10)" in unresolved["message"]
    assert result["score"] is not None  # Core alone makes the Data Warehouse score

    # Setting the flagged type yourself resolves the flag.
    with engine.connect() as conn:
        amt = conn.execute(sa.text("select id from dw_columns where name = 'amt'")).scalar_one()
    retyped = warehouse.client("editor").patch(
        f"{base(warehouse)}/tables/{staging_id}/columns/{amt}",
        json={"version": 1, "data_type": {"type": "decimal", "precision": 18, "scale": 2}},
    )
    assert retyped.status_code == 200, retyped.text
    assert not failed(score(warehouse), "review_flags_resolved")

    # A renamed staging column is recorded as an override (which resolves a name flag the
    # same way), and the Core mapping that reads it follows the rename at once.
    renamed = warehouse.client("editor").patch(
        f"{base(warehouse)}/tables/{staging_id}/columns/{amt}",
        json={"version": 2, "name": "amount"},
    )
    assert renamed.status_code == 200, renamed.text
    with engine.connect() as conn:
        edited = conn.execute(
            sa.text("select edited_fields from dw_columns where id = :id"), {"id": amt}
        ).scalar_one()
    assert set(edited) == {"data_type", "name"}
    assert not failed(score(warehouse), "inputs_exist")
    with engine.connect() as conn:
        sql = conn.execute(
            sa.text("select sql_expression from column_mappings where dw_column_id = :id"),
            {"id": amount["id"]},
        ).scalar_one()
    assert sql == "stg_crm_dbo_orders.amount + stg_crm_dbo_orders.old"


def test_each_run_adds_a_summary_but_only_the_latest_results_are_kept(warehouse: RoleClients, app):
    table(warehouse, "dim_customer", "core")
    table(warehouse, "dim_account", "core")
    table(warehouse, "dim_branch", "core")

    runs = history(warehouse)

    assert len(runs) >= 3
    stamps = [datetime.fromisoformat(r["created_at"]) for r in runs]
    assert stamps == sorted(stamps) and len(set(stamps)) == len(stamps)
    assert runs[-1]["score"] is not None and runs[-1]["grade"] in "ABCDF"
    assert {item["layer"] for item in runs[-1]["layers"]} == {"staging", "core", "mart", "kpis"}
    with app.state.engine.connect() as conn:
        rows = conn.execute(sa.text("select count(*) from score_check_results")).scalar_one()
        distinct = conn.execute(
            sa.text(
                "select count(*) from (select distinct check_code, object_id from "
                "score_check_results) s"
            )
        ).scalar_one()
    assert rows == distinct  # one result per check and object, whatever the number of runs
    assert len(failed(score(warehouse), "dimension_has_keys")) == 3  # no natural key yet


def test_history_is_limited_to_the_latest_runs_oldest_first(warehouse: RoleClients):
    for name in ("dim_a", "dim_b", "dim_c"):
        table(warehouse, name, "core")

    everything = history(warehouse)
    latest = warehouse.client("viewer").get(f"{base(warehouse)}/score/history?limit=2").json()

    assert latest["items"] == everything[-2:]


def test_a_failing_recalculation_never_fails_the_change(warehouse: RoleClients, app, monkeypatch):
    def boom(self, data_warehouse_id, **kw):
        raise RuntimeError("scoring broke")

    monkeypatch.setattr(ScoreService, "recalculate", boom)

    response = warehouse.client("editor").post(
        f"{base(warehouse)}/tables", json={"layer": "core", "name": "dim_a", "kind": "dimension"}
    )

    assert response.status_code == 201, response.text


def test_two_hundred_tables_are_scored_within_three_seconds(warehouse: RoleClients, app):
    engine = app.state.engine
    now = datetime.now(UTC)
    with engine.begin() as conn:
        dw = conn.execute(sa.text("select id from data_warehouses")).scalar_one()
        dims = [uuid.uuid4() for _ in range(100)]
        for i in range(200):
            is_dim = i < 100
            table_id = dims[i] if is_dim else uuid.uuid4()
            conn.execute(
                sa.text(
                    "insert into dw_tables (id, data_warehouse_id, layer, name, kind, fact_type,"
                    " grain, is_aggregate, scd_type, is_conformed, description, created_at,"
                    " updated_at, version) values (:id, :dw, :layer, :name, :kind, :ft, :grain,"
                    " false, :scd, false, '', :now, :now, 1)"
                ),
                {
                    "id": table_id,
                    "dw": dw,
                    "layer": "core" if i % 2 else "mart",
                    "name": f"{'dim' if is_dim else 'fact'}_t{i}",
                    "kind": "dimension" if is_dim else "fact",
                    "ft": None if is_dim else "transactional",
                    "grain": None if is_dim else GRAIN,
                    "scd": 1 if is_dim else None,
                    "now": now,
                },
            )
            for ordinal, (name, role, ref) in enumerate(
                [("t_key", "sk", None), ("t_code", "nk", None), ("fk_a", "fk", dims[i % 100])]
                + [(f"m{j}", "measure", None) for j in range(17)]
            ):
                conn.execute(
                    sa.text(
                        "insert into dw_columns (id, table_id, name, ordinal, data_type,"
                        " is_nullable, role, references_table_id, description, is_system,"
                        " created_at, updated_at, version) values (:id, :t, :name, :o,"
                        " cast('{\"type\": \"integer\"}' as json), true, :role, :ref, '', false,"
                        " :now, :now, 1)"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "t": table_id,
                        "name": name,
                        "o": ordinal,
                        "role": role,
                        "ref": ref,
                        "now": now,
                    },
                )
    service = ScoreService(
        engine,
        workspaces=WorkspaceService(engine, clock=app.state.services.clock),
        clock=app.state.services.clock,
    )

    # Warm up once: the first run also pays one-off SQL compilation. Then time three runs and
    # keep the fastest, which filters out scheduler noise. Scoring takes ~0.65 s on a laptop
    # but sat at 2.0-2.15 s on shared CI runners, so the budget is 3 s: still well under what a
    # real regression (an N+1 query, a quadratic check) would cost.
    service.recalculate(dw)
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        report = service.recalculate(dw)
        timings.append(time.perf_counter() - started)
        assert report is not None and len(report.tables) == 200
    elapsed = min(timings)
    assert elapsed < 3, f"scoring 200 tables took {elapsed:.2f}s (runs: {timings})"


# --- debouncing ----------------------------------------------------------------------


def test_a_burst_of_changes_is_scored_once_after_the_quiet_moment():
    runs: list[uuid.UUID] = []
    done = threading.Event()

    def recalculate(warehouse_id: uuid.UUID) -> None:
        runs.append(warehouse_id)
        done.set()

    scheduler = ScoreScheduler(recalculate, debounce_seconds=0.05)
    one, other = uuid.uuid4(), uuid.uuid4()
    for _ in range(5):
        scheduler.request(one)
    scheduler.request(other)
    assert runs == []  # nothing is scored while the burst goes on
    time.sleep(0.4)
    assert sorted(runs) == sorted([one, other])
    scheduler.request(one)  # a later change starts a new window
    time.sleep(0.3)
    assert runs.count(one) == 2


def test_a_zero_debounce_scores_at_once_and_a_shutdown_drops_pending_runs():
    runs: list[uuid.UUID] = []
    ScoreScheduler(runs.append, debounce_seconds=0).request(uuid.uuid4())
    assert len(runs) == 1
    pending = ScoreScheduler(runs.append, debounce_seconds=0.05)
    pending.request(uuid.uuid4())
    pending.shutdown()
    time.sleep(0.2)
    assert len(runs) == 1


# --- failed runs ---------------------------------------------------------------------


def test_a_failed_run_is_recorded_and_the_next_success_clears_it(warehouse: RoleClients, app):
    engine = app.state.engine
    service = ScoreService(
        engine,
        workspaces=WorkspaceService(engine, clock=lambda: datetime.now(UTC)),
        clock=lambda: datetime.now(UTC),
    )
    before = score(warehouse)
    assert before["last_failure_at"] is None

    def broken(_id: uuid.UUID) -> None:
        raise RuntimeError("the database went away\nTraceback (most recent call last)")

    ScoreScheduler(broken, debounce_seconds=0, on_failure=service.record_failure).request(
        _warehouse_id(engine)
    )

    failed_run = score(warehouse)
    assert failed_run["last_failure_at"] is not None
    assert "last_failure_reason" not in failed_run  # the reason stays server-side
    with app.state.engine.connect() as conn:
        stored = conn.execute(sa.text("select score_failure_reason from data_warehouses")).scalar()
    assert stored == "RuntimeError: the database went away"
    assert failed_run["calculated_at"] == before["calculated_at"]  # still the old score

    service.recalculate(_warehouse_id(engine))

    assert score(warehouse)["last_failure_at"] is None


def test_recording_a_failure_is_not_itself_a_design_change(warehouse: RoleClients, app):
    engine = app.state.engine
    runs = len(history(warehouse))
    ScoreScheduler(
        lambda _id: 1 / 0,
        debounce_seconds=0,
        on_failure=ScoreService(
            engine,
            workspaces=WorkspaceService(engine, clock=lambda: datetime.now(UTC)),
            clock=lambda: datetime.now(UTC),
        ).record_failure,
    ).request(_warehouse_id(engine))

    assert len(history(warehouse)) == runs


def test_the_scheduler_survives_a_failing_failure_hook():
    def broken(*_args) -> None:
        raise RuntimeError("no")

    ScoreScheduler(broken, debounce_seconds=0, on_failure=broken).request(uuid.uuid4())


def test_recalculate_runs_the_score_now_and_clears_a_failure(warehouse: RoleClients, app):
    engine = app.state.engine
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "update data_warehouses set score_failed_at = now(),"
                " score_failure_reason = 'RuntimeError: x'"
            )
        )
    runs = len(history(warehouse))

    response = warehouse.client("editor").post(f"{base(warehouse)}/score/recalculate")

    assert response.status_code == 200, response.text
    assert response.json()["last_failure_at"] is None
    assert len(history(warehouse)) == runs + 1


@pytest.mark.parametrize(("role", "status"), [("viewer", 403), ("editor", 200), ("owner", 200)])
def test_only_owners_and_editors_can_recalculate(warehouse: RoleClients, role: str, status: int):
    response = warehouse.client(role).post(f"{base(warehouse)}/score/recalculate")

    assert response.status_code == status, response.text


def test_recalculate_needs_a_data_warehouse(roles: RoleClients):
    response = roles.client("editor").post(f"{base(roles)}/score/recalculate")

    assert response.status_code == 404


def test_staging_words_the_sql_check_as_dawams_own(warehouse: RoleClients, app):
    engine = app.state.engine
    staging_id = _staging_table(engine, _warehouse_id(engine), "stg_crm_dbo_orders", ["amt"])
    score(warehouse)  # a first run exists; then plant a failed result for it to read
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "insert into score_check_results (id, data_warehouse_id, check_code, severity,"
                " layer, object_type, object_id, table_id, object_name, passed, message)"
                " values (:id, :wh, 'mapping_parses', 'error', :layer, 'table', :t, :t,"
                " 'stg_crm_dbo_orders', false, 'Does not parse: x.')"
            ),
            {"id": uuid.uuid4(), "wh": _warehouse_id(engine), "t": staging_id, "layer": "staging"},
        )

    [found] = failed(score(warehouse), "mapping_parses")

    assert found["title"] == "Generated SQL is valid"


# --- the assistant's tool ------------------------------------------------------------


def checks(roles: RoleClients, fake_llm, **arguments) -> dict:
    status, seen = use(roles, fake_llm, "get_checks", **arguments)
    assert status == "ok", seen
    return payload(seen)


def rows(result: dict, code: str) -> list[dict]:
    return [row for row in result["checks"] if row["check"] == code]


NO_DIMENSION = "fact_has_dimension_fk"


def test_get_checks_sums_up_each_failed_check_with_its_catalogue_text(
    warehouse: RoleClients,
    model,
    fake_llm,
):
    fact(warehouse)

    result = checks(warehouse, fake_llm)

    assert result["grade"] in ("C", "D", "F") and result["capped_at_c_by_errors"] in (True, False)
    assert {item["layer"]: item["score"] for item in result["layers"]}["mart"] == "not scored"
    assert result["calculated_at"] and result["last_failure_at"] is None
    assert result["last_failure_reason"] is None
    [row] = rows(result, NO_DIMENSION)
    assert (row["status"], row["severity"], row["layer"], row["fails"]) == (
        "failed",
        "error",
        "core",
        1,
    )
    assert row["title"] and row["category"] and row["fix_hint"]
    assert "objects" not in row  # the summary by default
    assert {r["status"] for r in result["checks"]} == {"failed"}


def test_get_checks_detail_lists_the_failed_objects_up_to_the_limit(
    warehouse: RoleClients,
    model,
    fake_llm,
):
    fact(warehouse)
    fact(warehouse, "fact_returns")

    [row] = rows(checks(warehouse, fake_llm, detail=True, check_code=NO_DIMENSION), NO_DIMENSION)
    [capped] = rows(
        checks(warehouse, fake_llm, detail=True, check_code=NO_DIMENSION, limit=1), NO_DIMENSION
    )

    assert row["fails"] == 2
    assert {o["object"] for o in row["objects"]} == {"fact_sales", "fact_returns"}
    assert all(o["problem"] and o["link"] and o["object_id"] for o in row["objects"])
    assert len(capped["objects"]) == 1 and capped["fails"] == 2
    assert capped["objects_truncated"] is True and "objects_truncated" not in row


def test_get_checks_filters_combine(warehouse: RoleClients, model, fake_llm):
    sales = fact(warehouse)
    fact(warehouse, "fact_returns")

    errors = checks(warehouse, fake_llm, severity="error")
    infos = checks(warehouse, fake_llm, severity="info", layer="mart")
    one_table = checks(warehouse, fake_llm, table_id=sales["id"], detail=True)
    by_category = checks(warehouse, fake_llm, category=rows(errors, NO_DIMENSION)[0]["category"])

    assert errors["checks"] and {r["severity"] for r in errors["checks"]} == {"error"}
    assert infos["checks"] == []
    assert one_table["checks"]
    for row in one_table["checks"]:
        assert all(o["object"].split(".")[0] == "fact_sales" for o in row["objects"])
    assert by_category["checks"]
    assert {r["category"] for r in by_category["checks"]} == {
        rows(errors, NO_DIMENSION)[0]["category"]
    }


def test_get_checks_lists_passed_and_disabled_checks_with_their_catalogue_text(
    warehouse: RoleClients,
    model,
    fake_llm,
):
    sales = fact(warehouse)
    disabled = warehouse.client("owner").put(
        f"{base(warehouse)}/score/disabled-checks/{NO_DIMENSION}",
        json={"reason": "Dimensions come later"},
    )
    assert disabled.status_code == 200, disabled.text

    passed = checks(warehouse, fake_llm, status="passed", layer="core")
    off = checks(warehouse, fake_llm, status="disabled")
    on_sales = checks(warehouse, fake_llm, status="disabled", table_id=sales["id"])
    elsewhere = checks(warehouse, fake_llm, status="disabled", table_id=str(uuid.uuid4()))
    kpis = checks(warehouse, fake_llm, status="all", layer="kpis")

    assert passed["checks"] and {r["status"] for r in passed["checks"]} == {"passed"}
    assert {r["layer"] for r in passed["checks"]} == {"core"}
    for row in passed["checks"]:
        assert row["title"] and row["category"] and row["severity"] and row["fix_hint"]
        assert row["objects"] >= 1
    [listed] = off["checks"]
    assert (listed["check"], listed["status"], listed["reason"]) == (
        NO_DIMENSION,
        "disabled",
        "Dimensions come later",
    )
    assert (
        listed["title"] and listed["fix_hint"] and listed["disabled_by"] and listed["disabled_at"]
    )
    assert [r["check"] for r in on_sales["checks"]] == [NO_DIMENSION]
    assert elsewhere["checks"] == []  # no such table: no check runs on it
    assert kpis["checks"] == []  # a fact check is not a KPI one; no KPIs ran


def test_get_checks_adds_the_trend_when_asked(warehouse: RoleClients, model, fake_llm):
    fact(warehouse)
    fact(warehouse, "fact_returns")

    without = checks(warehouse, fake_llm)
    result = checks(warehouse, fake_llm, include_trend=True)

    assert "trend" not in without
    trend = result["trend"]
    assert 2 <= len(trend) <= 10
    assert trend[-1]["total"] == result["score"]
    assert {"at", "total", "core", "mart", "staging"} <= set(trend[-1])


def test_get_object_shows_a_tables_failing_checks(warehouse: RoleClients, model, fake_llm):
    sales = fact(warehouse)

    status, seen = use(warehouse, fake_llm, "get_object", id=sales["id"])

    assert status == "ok"
    failing = payload(seen)["failing_checks"]
    [no_dimension] = [f for f in failing if f["check"] == NO_DIMENSION]
    assert (no_dimension["severity"], no_dimension["object"]) == ("error", "fact_sales")
    assert no_dimension["problem"]


def test_get_checks_before_the_data_warehouse_is_set_up_is_an_error_not_a_crash(
    roles: RoleClients,
    model,
    fake_llm,
):
    status, _ = use(roles, fake_llm, "get_checks")

    assert status == "error"


def add_foreign_key(roles: RoleClients, source: dict, target: dict) -> None:
    response = roles.client("editor").post(
        f"{base(roles)}/tables/{source['id']}/columns",
        json={
            "name": "customer_key",
            "data_type": {"type": "bigint"},
            "role": "fk",
            "references_table_id": target["id"],
        },
    )
    assert response.status_code == 201, response.text


def stars(roles: RoleClients, role="viewer") -> list[dict]:
    response = roles.client(role).get(f"{base(roles)}/score/stars")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_the_star_cards_need_a_data_warehouse(roles: RoleClients):
    assert roles.client("viewer").get(f"{base(roles)}/score/stars").status_code == 404


def test_a_star_card_shows_the_star_and_links_to_what_is_at_fault(warehouse: RoleClients):
    customers = table(warehouse, "dim_customer", "core")
    table(warehouse, "dim_unused", "core")
    sales = fact(warehouse)
    add_foreign_key(warehouse, sales, customers)
    amount = column(warehouse, sales["id"], "amount", "decimal", role="measure")

    [card] = stars(warehouse)  # dimensions have no card

    assert card["name"] == "fact_sales" and card["layer"] == "core"
    assert card["grain"] == GRAIN
    assert [(d["name"], d["column_name"]) for d in card["dimensions"]] == [
        ("dim_customer", "customer_key")
    ]
    assert card["dimensions"][0]["conformed"] is False
    assert card["date_dimension"] is None
    [measure] = card["measures"]
    assert measure["column_id"] == amount["id"] and measure["additivity"] is None
    [missing] = [c for c in card["failed_checks"] if c["check_code"] == "measure_has_additivity"]
    assert missing["link"] == f"?table={sales['id']}&column={amount['id']}"
    assert card["link"] == f"?table={sales['id']}"
    assert card["score"] < 100


def test_star_cards_list_the_worst_star_first(warehouse: RoleClients):
    customers = table(warehouse, "dim_customer", "core")
    add_foreign_key(warehouse, fact(warehouse, "fact_good"), customers)
    fact(warehouse, "fact_bad")

    assert [c["name"] for c in stars(warehouse)] == ["fact_bad", "fact_good"]
