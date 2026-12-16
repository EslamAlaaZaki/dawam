"""Change-only DW generation (#702): the model answers with actions on objects named by their
current name; DAWAM skips the invalid ones (and what depends on them) with a reason, drops
those that change nothing, and gives the model at most 2 fix rounds."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from dawam.modules.assistant.dw_generation import _design
from dawam.modules.assistant.internal.agent import ToolCallRecord, call_line
from dawam.modules.llm import Reply
from dawam.modules.warehouse import ActionPlan, DesignAction, SkippedActionService
from dawam.modules.warehouse.generation import DwIndexHandler, _Planner
from dawam.modules.warehouse.generation_actions import DEPENDS, JOINT, MALFORMED, MANAGED
from dawam.modules.workspaces import WorkspaceService
from dawam.platform.errors import ApiError
from tests.assistant.test_chat import tool
from tests.assistant.test_generate_dw import (
    accept,
    accept_all,
    as_actions,
    customer,
    dw,
    generate_first,
    generation,
    rename,
    results,
    run,
    sales,
    status,
    suggested,
    tables,
    update,
)
from tests.assistant.test_generate_dw import staged as staged  # a fixture
from tests.assistant.test_jobs import model as model  # a fixture
from tests.kpis.test_kpis import created
from tests.roles import RoleClients

TEXT = {"type": "string", "length": 50}


def plan(roles: RoleClients, *raw: dict[str, Any], layer: str = "core") -> ActionPlan:
    """Planning as the job does it, for well-formed actions."""
    designs = [_design(a) for a in raw]
    assert all(isinstance(d, DesignAction) for d in designs), designs
    return generation(roles).plan_actions(
        roles.user("editor"), roles.workspace_id, designs, layer=layer
    )


def reasons(planned: ActionPlan, count: int) -> list[str | None]:
    return [planned.skipped.get(i) for i in range(count)]


def table(target: str, **spec: Any) -> dict[str, Any]:
    return {"action": "add_table", "target": target, "table": spec}


def column(target: str, **spec: Any) -> dict[str, Any]:
    return {
        "action": "add_column",
        "target": target,
        "column": {"data_type": TEXT, "role": "attribute", **spec},
    }


def index(target: str, *columns: str, action: str = "add_index") -> dict[str, Any]:
    return {"action": action, "target": target, "columns": list(columns)}


def remove(target: str, reason: str = "Not needed.") -> dict[str, Any]:
    action = "remove_column" if target.count(".") == 2 else "remove_table"
    return {"action": action, "target": target, "reason": reason}


def dimension(**extra: Any) -> dict[str, Any]:
    nk = {"name": "region_code", "data_type": TEXT, "role": "nk"}
    return {"kind": "dimension", "scd_type": 1, "columns": [nk], **extra}


def skips(roles: RoleClients, layer: str = "core") -> list[str]:
    state = roles.app.state
    clock = state.services.clock
    service = SkippedActionService(
        state.engine, workspaces=WorkspaceService(state.engine, clock=clock), clock=clock
    )
    found = service.list(roles.user("editor"), roles.workspace_id, "dw_generation", layer)
    return [f"{s.action} {s.target}" for s in found]


def items(planned: ActionPlan) -> list[str]:
    return [f"{i.operation} {i.label}" for i in planned.plan.items if not i.key.startswith("a:")]


# -- each action on its own ------------------------------------------------------------------


def test_a_malformed_action_is_skipped_with_what_is_wrong():
    assert _design({"action": "drop_table", "target": "core.x"}).startswith("Malformed")
    assert "data_type" in str(_design({"action": "add_column", "target": "core.t.c", "column": {}}))
    rename_by_update = {"action": "update_column", "target": "core.t.c", "column": {"name": "d"}}
    assert "rename_column" in str(_design(rename_by_update))


def test_a_target_that_is_missing_deleted_or_of_another_layer_is_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fact = tables(staged)["core.fact_sales"]
    staged.client("owner").delete(
        f"/api/v1/workspaces/{staged.workspace_id}/data-warehouse/tables/{fact['id']}"
    )

    planned = plan(
        staged,
        update("core.dim_nobody", description="x"),
        update("core.fact_sales", description="x"),
        update("core.dim_customer.nothing", description="x"),
        update("mart.fact_x", description="x"),
        update("dim_customer", description="x"),
    )

    found = reasons(planned, 5)
    assert found[0] == "There is no table core.dim_nobody."
    assert found[1] == "core.fact_sales is deleted."
    assert found[2] == "dim_customer has no column nothing."
    assert found[3] == "This run changes the Core Layer only."
    assert "layer.table" in str(found[4])


def test_core_actions_in_a_mart_run_are_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(staged, update("core.dim_customer", description="x"), layer="mart")

    assert planned.skipped == {0: "This run changes the Mart Layer only."}


def test_names_must_follow_the_rules_and_never_clash(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        table("core.region", **dimension()),  # no dim_ prefix
        table(
            "core.dim_region",
            **dimension(
                columns=[{"name": "dw_created_ts", "data_type": TEXT, "role": "attribute"}]
            ),
        ),
        table("core.dim_customer", **dimension()),  # exists
        rename("core.fact_sales", "dim_customer"),  # another table's name
        column("core.dim_customer.segment"),  # fine
    )

    found = reasons(planned, 5)
    assert "naming rules" in str(found[0])
    assert "DAWAM adds a column named dw_created_ts" in str(found[1])  # reserved
    assert "already exists" in str(found[2])
    assert "has that name" in str(found[3])
    assert found[4] is None
    assert "create core.dim_customer.segment" in items(planned)


def test_a_design_rule_skips_only_the_action_that_breaks_it(staged, model, fake_llm):
    fact = {**sales(), "grain": None}
    del fact["layer"], fact["name"]

    planned = plan(
        staged,
        table("core.dim_customer", **{**customer(), "layer": None}),
        table("core.fact_sales", **fact),
    )

    assert reasons(planned, 2) == [
        None,
        "A fact states its grain and fact type: set `table.grain` (what one row is, e.g. "
        '"one row per account per month").',
    ]
    assert any(i.endswith("core.dim_customer") for i in items(planned))


def test_a_reason_names_each_field_to_set_and_its_values(staged, model, fake_llm):
    fact = {**sales(), "grain": None, "fact_type": None}
    no_role = {"action": "add_column", "target": "core.t.c", "column": {"data_type": TEXT}}

    planned = plan(
        staged, table("core.dim_customer", **customer()), table("core.fact_sales", **fact)
    )

    assert (
        "`table.fact_type` (one of transactional, periodic_snapshot, accumulating_snapshot, "
        "factless)"
    ) in str(planned.skipped[1])
    assert "`table.grain`" in str(planned.skipped[1])
    assert _design(no_role) == (
        "A new column gives its name, data_type and role: set `role` (`role` is one of sk, nk, "
        "fk, measure, attribute, degenerate_dimension, audit)."
    )


def test_unknown_keys_are_named_and_a_skipped_fact_gets_a_fact_example(staged, model, fake_llm):
    fact = {**sales(), "grain": None}
    sent = {**table("core.fact_sales", **fact), "grain": "One row per order."}
    odd = {**table("core.dim_customer", **customer()), "colour": "blue"}

    run(staged, fake_llm, [odd, sent], [])

    told = results(fake_llm)[1]
    assert "Unknown key `grain`; did you mean `table.grain`?" in told
    assert "periodic_snapshot" in told and "one row per account per month" in told
    assert "unknown_keys" in told and "Unknown key `colour`." in told


def test_everything_that_depends_on_a_skipped_action_is_skipped_too(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fk = {"role": "fk", "references": "core.region", "data_type": {"type": "bigint"}}

    planned = plan(
        staged,
        table("core.region", **dimension()),  # breaks the naming rules
        column("core.region.region_name"),
        index("core.region", "region_name"),
        column("core.fact_sales.region_key", **fk),
        column("core.dim_customer.segment"),
    )

    found = reasons(planned, 5)
    assert "naming rules" in str(found[0])
    assert found[1:4] == [DEPENDS, DEPENDS, DEPENDS]
    assert found[4] is None


def test_an_action_that_changes_nothing_is_dropped_without_a_word(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        update("core.dim_customer", description="One row per customer version."),
        index("core.dim_customer", "city"),
        index("core.dim_customer", "city"),
        remove("core.fact_sales"),
        remove("core.fact_sales.amount"),
    )

    assert planned.skipped == {}
    assert 2 in planned.dropped and 4 in planned.dropped
    found = items(planned)
    assert len(found) == 2, found  # no change for the update, one index, one removal
    assert found[0].startswith("create core.dim_customer (index") and found[1] == (
        "delete core.fact_sales"
    )


def test_objects_dawam_manages_are_never_touched(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        update("core.dim_customer.dim_customer_key", description="x"),
        update("core.dim_customer.scd_valid_from", description="x"),
        update("core.dim_customer.dw_created_ts", description="x"),
        update("core.dim_date", description="x"),
    )

    assert reasons(planned, 4) == [MANAGED] * 4


def test_contradictions_in_one_answer_are_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        remove("core.fact_sales"),
        update("core.fact_sales", description="x"),
        rename("core.dim_customer", "dim_client"),
        rename("core.dim_customer", "dim_buyer"),
        update("core.dim_customer.city", description="a"),
        update("core.dim_customer.city", description="b"),
        remove("core.dim_customer.name"),
        update("core.dim_customer.name", description="c"),
    )

    found = reasons(planned, 8)
    assert all(found), found
    assert "send one of them" in str(found[0]) and "send one of them" in str(found[1])
    assert "twice" in str(found[2]) and "twice" in str(found[3])
    assert "two values for description" in str(found[4])
    assert "send one of them" in str(found[6]) and "send one of them" in str(found[7])


def test_a_later_action_names_a_renamed_object_by_its_current_name(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fk = {"role": "fk", "references": "core.dim_client", "data_type": {"type": "bigint"}}

    planned = plan(
        staged,
        rename("core.dim_customer", "dim_client"),
        update("core.dim_customer", description="Buyers."),  # the current name: kept
        update("core.dim_client", description="Buyers."),  # the new name: skipped
        rename("core.dim_customer.city", "town"),
        index("core.dim_customer", "town"),  # the new name: skipped
        column("core.fact_sales.buyer_key", role_name="buyer", **fk),  # the new name: skipped
    )

    found = reasons(planned, 6)
    assert found[:2] == [None, None] and found[3] is None
    for i in (2, 4, 5):
        assert "current name" in str(found[i]), found[i]


def test_a_column_added_twice_the_same_way_is_one_add(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        column("core.dim_customer.segment"),
        column("core.dim_customer.segment"),
        index("core.dim_customer", "segment"),
    )

    assert planned.skipped == {} and planned.dropped == {0}
    found = [i for i in items(planned) if "segment" in i]
    assert found == [
        "create core.dim_customer.segment",
        "create core.dim_customer (index ix_dim_customer_segment)",
    ]


def test_a_column_added_twice_differently_is_one_skipped_line(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        column("core.dim_customer.segment"),
        column("core.dim_customer.segment", description="Another."),
        index("core.dim_customer", "segment"),
    )

    assert planned.dropped == {0}
    assert planned.skipped == {
        1: "Adds core.dim_customer.segment 2 times, differently: send one.",
        2: DEPENDS,
    }


def test_a_removed_tables_name_is_not_free_in_the_same_answer(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(staged, remove("core.fact_sales"), table("core.fact_sales", **sales()))

    assert planned.skipped.keys() == {1}
    assert "Deleted list until it is purged" in planned.skipped[1]


# -- an index is optional: a bad one never costs its table --------------------------------------


def roled_sales(*indexes: list[str], seller: bool = False) -> dict[str, Any]:
    """core.fact_sales whose customer key has the role ``buyer`` (DAWAM names it
    buyer_dim_customer_key; its date key is order_date_date_key), with these indexes. With
    ``seller``, a second key to dim_customer, declared under the same name."""
    spec = sales(indexes=[{"columns": c, "why": "Filtered on."} for c in indexes])
    key = next(c for c in spec["columns"] if c["name"] == "customer_key")
    keys = [{**key, "role_name": "buyer"}]
    if seller:
        keys.append({**key, "role_name": "seller"})
    spec["columns"] = [*keys, *(c for c in spec["columns"] if c is not key)]
    return table("core.fact_sales", **spec)


def new_indexes(planned: ActionPlan, label: str) -> list[list[str]]:
    [created_table] = [
        i for i in planned.plan.items if i.operation == "create" and i.label == label
    ]
    return [i["columns"] for i in created_table.payload.get("indexes", [])]


def test_an_index_on_an_unknown_column_is_left_out_and_its_table_kept(staged, model, fake_llm):
    planned = plan(
        staged, table("core.dim_customer", **customer()), roled_sales(["nowhere"], ["order_no"])
    )

    assert planned.skipped == {}
    assert new_indexes(planned, "core.fact_sales") == [["order_no"]]
    [(owner, left, why)] = planned.left_out
    assert owner == 1
    assert (left.action, left.target, list(left.columns)) == (
        "add_index",
        "core.fact_sales",
        ["nowhere"],
    )
    assert why.startswith("nowhere: no column of this table; its columns are ")
    assert "buyer_dim_customer_key" in why and "order_date_date_key" in why
    assert not any(n.object.startswith("core.fact_sales index") for n in planned.plan.notes)


def test_an_index_names_a_foreign_key_by_its_role_and_target(staged, model, fake_llm):
    planned = plan(
        staged,
        table("core.dim_customer", **customer()),
        roled_sales(
            ["dim_buyer_dim_customer_key", "order_date_key"],  # a guess, the declared name
            ["buyer_customer_key"],
            ["dim_order_date_date_key"],
        ),
    )

    assert planned.skipped == {} and planned.left_out == []
    assert new_indexes(planned, "core.fact_sales") == [
        ["buyer_dim_customer_key", "order_date_date_key"],
        ["buyer_dim_customer_key"],
        ["order_date_date_key"],
    ]


def test_an_index_column_two_foreign_keys_could_be_is_never_guessed(staged, model, fake_llm):
    planned = plan(
        staged,
        table("core.dim_customer", **customer()),
        roled_sales(["customer_key"], ["order_no"], seller=True),
    )

    assert planned.skipped == {}
    assert new_indexes(planned, "core.fact_sales") == [["order_no"]]
    [(_, left, why)] = planned.left_out
    assert list(left.columns) == ["customer_key"]
    assert "buyer_dim_customer_key or seller_dim_customer_key" in why


def test_a_guess_a_plain_column_could_be_too_is_never_resolved(staged, model, fake_llm):
    spec = roled_sales(["customer_dim_key"], ["", "order_no"])
    key = next(c for c in spec["table"]["columns"] if c["name"] == "customer_key")
    key["role_name"] = None
    plain = {"name": "customer_key", "data_type": TEXT, "role": "degenerate_dimension"}
    spec["table"]["columns"].append(plain)

    planned = plan(staged, table("core.dim_customer", **customer()), spec)

    assert planned.skipped == {}
    assert new_indexes(planned, "core.fact_sales") == []
    whys = [why for _, _, why in planned.left_out]
    assert whys == [
        "customer_dim_key could be customer_key or dim_customer_key; name one.",
        "An index column is blank; name each column.",
    ]


def test_an_index_names_a_foreign_key_the_same_answer_adds_by_role(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fk = {"role": "fk", "references": "date", "data_type": {"type": "integer"}}

    planned = plan(
        staged,
        column("core.fact_sales.ship_date_key", role_name="ship_date", **fk),
        index("core.fact_sales", "dim_ship_date_key"),
    )

    assert planned.skipped == {}
    assert "create core.fact_sales (index ix_fact_sales_ship_date_date_key)" in items(planned)


def test_an_index_the_dry_run_refuses_skips_only_itself(staged, model, fake_llm, monkeypatch):
    generate_first(staged, fake_llm)

    def refuse(*_: Any, **__: Any) -> None:
        raise ApiError(409, "index_exists", "The table has an index on these columns.")

    monkeypatch.setattr(DwIndexHandler, "validate", refuse)
    planned = plan(staged, index("core.dim_customer", "city"), column("core.dim_customer.segment"))

    assert planned.skipped == {0: "The table has an index on these columns."}
    assert items(planned) == ["create core.dim_customer.segment"]


def test_a_bad_add_index_skips_only_itself(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        table("core.dim_region", **dimension()),
        index("core.dim_region", "nowhere"),
        index("core.dim_region", "region_code"),
        index("core.dim_customer", "nowhere"),
        index("core.dim_customer", "city"),
    )

    found = reasons(planned, 5)
    assert found[0] is None and found[2] is None and found[4] is None
    assert str(found[1]).startswith("nowhere: no column of this table; its columns are ")
    assert "region_code" in str(found[1]) and "city" in str(found[3])
    assert planned.left_out == []
    assert new_indexes(planned, "core.dim_region") == [["region_code"]]
    assert "create core.dim_customer (index ix_dim_customer_city)" in items(planned)


def test_an_index_on_an_existing_table_names_its_foreign_keys_by_role(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(staged, index("core.fact_sales", "dim_order_date_key", "customer_key"))

    assert planned.skipped == {}
    assert items(planned) == [
        "create core.fact_sales (index ix_fact_sales_order_date_date_key_dim_customer_key)"
    ]


def test_a_lookup_on_a_key_that_takes_none_is_dropped_with_a_note(staged, model, fake_llm):
    lookup = {"nk_inputs": ["x.y"]}
    fk = {"role": "fk", "references": "core.dim_customer", "data_type": {"type": "bigint"}}
    region = dimension(
        columns=[*dimension()["columns"], {"name": "customer_key", "lookup": lookup, **fk}]
    )

    planned = plan(
        staged, table("core.dim_customer", **customer()), table("core.dim_region", **region)
    )

    assert planned.skipped == {}
    assert any(n.code == "lookup_not_needed" for n in planned.plan.notes)


# -- the job: rows, rounds, skips --------------------------------------------------------------


def test_a_rename_and_an_update_of_one_object_are_one_row(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    run(
        staged,
        fake_llm,
        [rename("core.dim_customer", "dim_client"), update("core.dim_customer", scd_type=1)],
    )

    [row] = suggested(staged)
    assert row["kind"] == "change"
    assert {c["field"] for c in row["changes"]} == {"name", "scd_type"}
    accept(staged, row["id"])
    assert tables(staged)["core.dim_client"]["scd_type"] == 1


def bad(n: int) -> dict[str, Any]:
    """An add a fix round may send (it changes no other object), always skipped."""
    return column(f"core.dim_nobody_{n}.c")


def test_fix_rounds_stop_after_two(staged, model, fake_llm):
    job = run(staged, fake_llm, [bad(0)], [bad(1)], [bad(2)], [bad(3)])

    assert job["status"] == "succeeded"
    assert job["outcome"] == "0 suggestions, 1 skipped after 2 fix rounds."
    told = results(fake_llm)[1:]
    assert all(f"Fix round {n} of 2" in told[n - 1] for n in (1, 2))
    assert "Done" in told[2] and '"finished"' in told[3]
    assert skips(staged) == ["add_column core.dim_nobody_2.c"]


def test_fix_rounds_stop_early_when_a_round_skips_the_same(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), bad(0)], [bad(0)], [bad(1)])

    told = results(fake_llm)[1:]
    assert "Fix round 1 of 2" in told[0] and "Done" in told[1] and '"finished"' in told[2]
    assert skips(staged) == ["add_column core.dim_nobody_0.c"]


def test_a_fix_round_ignores_changes_to_objects_that_were_not_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    job = run(
        staged,
        fake_llm,
        [bad(0)],
        [
            update("core.dim_customer", description="Reworded."),
            rename("core.fact_sales", "fact_orders"),
            remove("core.dim_customer.city"),
            column("core.dim_customer.segment"),  # an add: taken
        ],
    )

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    [row] = suggested(staged)
    assert row["kind"] == "column" and row["column_name"] == "segment"
    told = results(fake_llm)[2]  # the fix round's answer
    assert '"ignored"' in told and "core.fact_sales" in told


def test_a_fix_round_may_correct_a_skipped_change(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fk = {"role": "fk", "references": "core.dim_nobody", "data_type": {"type": "bigint"}}
    fixed = {**fk, "references": "core.dim_customer"}

    run(
        staged,
        fake_llm,
        [update("core.fact_sales.customer_key", **fk)],
        [update("core.fact_sales.customer_key", **fixed)],
    )

    told = results(fake_llm)
    assert "Fix round 1 of 2" in told[1] and '"ignored"' not in told[2]


def test_a_left_out_index_is_its_own_skipped_action_a_fix_round_may_correct(
    staged, model, fake_llm
):
    bad_index = customer(indexes=[{"columns": ["nowhere"], "why": "Filtered on."}])

    job = run(staged, fake_llm, [bad_index], [index("core.dim_customer", "city")])

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    told = results(fake_llm)
    assert '"add_index"' in told[1] and "its columns are" in told[1]
    assert "Fix round 1 of 2" in told[1]
    assert skips(staged) == []
    [row] = suggested(staged)
    assert [i["columns"] for i in row["table"]["indexes"]] == [["city"]]


def test_a_left_out_index_sent_again_with_its_table_stays_skipped(staged, model, fake_llm):
    bad_index = customer(indexes=[{"columns": ["nowhere"], "why": "Filtered on."}])

    job = run(staged, fake_llm, [bad_index], [bad_index])

    assert job["status"] == "succeeded" and job["outcome"].startswith("1 suggestion, 1 skipped")
    assert skips(staged) == ["add_index core.dim_customer"]


def test_a_corrected_index_stops_the_left_out_one_coming_back(staged, model, fake_llm):
    bad_index = customer(indexes=[{"columns": ["nowhere"], "why": "Filtered on."}])

    job = run(staged, fake_llm, [bad_index], [index("core.dim_customer", "city"), bad_index])

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    assert skips(staged) == []


def test_an_empty_fix_round_withdraws_the_skipped_actions(staged, model, fake_llm):
    job = run(staged, fake_llm, [customer(), bad(0)], [])

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    assert "Done" in results(fake_llm)[2]
    assert skips(staged) == []


def test_a_malformed_action_in_a_fix_round_is_skipped(staged, model, fake_llm):
    job = run(staged, fake_llm, [customer(), bad(0)], [{"action": "add_table", "target": 3}])

    assert job["status"] == "succeeded" and job["skipped"] == 1
    assert "Malformed" in results(fake_llm)[2]


def test_an_empty_first_answer_means_no_changes(staged, model, fake_llm):
    run(staged, fake_llm, [customer(), bad(0)], [])
    assert suggested(staged)
    created(staged, name="Complaint resolution time", definition="days to resolve complaints")

    job = run(staged, fake_llm, [])

    assert job["status"] == "succeeded"
    assert job["outcome"] == ("No changes suggested. 1 KPI not covered: Complaint resolution time")
    assert suggested(staged) == [] and skips(staged) == []


def test_skips_are_stored_with_the_kpis_not_covered_and_a_clean_run_clears_them(
    staged, model, fake_llm
):
    created(staged, name="Complaint resolution time", definition="days to resolve complaints")

    job = run(staged, fake_llm, [customer(), sales(), bad(0)], [bad(0)])

    assert job["outcome"] == (
        "3 suggestions, 1 skipped after 1 fix round. 1 KPI not covered: Complaint resolution time"
    )
    first = results(fake_llm)[1]
    assert '"kpis_not_covered"' in first and "Complaint resolution time" in first
    assert skips(staged) == ["add_column core.dim_nobody_0.c"]

    run(staged, fake_llm, [customer()])
    assert skips(staged) == []


# -- review fixes -------------------------------------------------------------------------------


def test_a_null_field_is_left_out_and_never_fails_the_job(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    nulls = {"data_type": None, "role": None, "is_nullable": None, "description": "Town."}
    assert _design(update("core.dim_customer.city", **nulls)).fields == {"description": "Town."}
    assert "type" in str(_design(update("core.dim_customer.city", data_type={"length": 5})))

    job = run(staged, fake_llm, [update("core.dim_customer.city", **nulls)])

    assert job["status"] == "succeeded", job["error"]
    [row] = suggested(staged)
    assert [c["field"] for c in row["changes"]] == ["description"]


def test_an_action_the_planner_cannot_read_is_skipped_alone(staged, model, fake_llm, monkeypatch):
    generate_first(staged, fake_llm)
    original = _Planner.plan

    def plan_or_crash(self, specs):
        if any(s.name == "dim_boom" for s in specs):
            raise TypeError("unreadable")
        return original(self, specs)

    monkeypatch.setattr(_Planner, "plan", plan_or_crash)

    planned = plan(
        staged, table("core.dim_boom", **dimension()), column("core.dim_customer.segment")
    )

    assert reasons(planned, 2) == [MALFORMED, None]
    assert "create core.dim_customer.segment" in items(planned)


def test_index_and_foreign_key_changes_contradict_a_removal_or_go_with_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    run(staged, fake_llm, [index("core.dim_customer", "city")])
    accept_all(staged)

    planned = plan(
        staged,
        remove("core.dim_customer.city"),
        index("core.dim_customer", "name", "city"),
        index("core.dim_customer", "city", action="remove_index"),
        remove("core.dim_date"),  # managed: skipped, never a removal
        update("core.fact_sales.order_date_date_key", description="x"),
    )

    found = reasons(planned, 5)
    assert found[0] is None and "removes" in str(found[1]) and found[2] is None
    assert 2 in planned.dropped  # the column's removal takes its index
    assert found[3] == MANAGED and found[4] is None


def test_a_change_to_a_foreign_key_to_a_removed_table_contradicts_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        remove("core.dim_customer"),
        update("core.fact_sales.dim_customer_key", description="The buyer."),
    )

    found = reasons(planned, 2)
    assert "foreign key to core.dim_customer" in str(found[1]) and found[0] == found[1]


def test_a_foreign_keys_removal_goes_with_its_tables_removal(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(staged, remove("core.dim_customer"), remove("core.fact_sales.dim_customer_key"))

    assert planned.skipped == {} and planned.dropped == {1}


def test_removals_of_a_skipped_table_removal_depend_on_it(staged, model, fake_llm):
    generate_first(staged, fake_llm)

    planned = plan(
        staged,
        remove("core.fact_sales"),
        update("core.fact_sales", description="x"),  # contradicts the removal
        remove("core.fact_sales.amount"),
        table(
            "core.fact_sales", **{k: v for k, v in sales().items() if k not in ("layer", "name")}
        ),
    )

    found = reasons(planned, 4)
    assert "send one of them" in str(found[0]) and "send one of them" in str(found[1])
    assert found[2] == DEPENDS and found[3] == DEPENDS


def test_a_problem_skips_only_the_action_it_names(staged, model, fake_llm, monkeypatch):
    generate_first(staged, fake_llm)
    original = _Planner.plan
    calls = []

    def first_fails(self, specs):
        calls.append(1)
        if len(calls) == 1:
            raise ApiError(
                422,
                "invalid_generation",
                "Problems.",
                {"problems": ["core.dim_customer.segment_code: Too long."]},
            )
        return original(self, specs)

    monkeypatch.setattr(_Planner, "plan", first_fails)

    planned = plan(
        staged,
        column("core.dim_customer.segment"),
        column("core.dim_customer.region"),
        update("core.dim_customer", scd_type=1),
    )

    assert reasons(planned, 3) == ["Too long.", None, None]


def test_a_foreign_key_to_a_table_whose_key_the_answer_removes_is_skipped(staged, model, fake_llm):
    generate_first(staged, fake_llm)
    fk = {"role": "fk", "references": "core.dim_customer", "data_type": {"type": "bigint"}}

    planned = plan(
        staged,
        column("core.fact_sales.buyer_key", role_name="buyer", **fk),
        remove("core.dim_customer.dim_customer_key"),
    )

    found = reasons(planned, 2)
    assert "whose key core.dim_customer.dim_customer_key" in str(found[0])
    assert found[1] == MANAGED


def test_actions_that_fail_only_together_never_fail_the_job(staged, model, fake_llm, monkeypatch):
    generate_first(staged, fake_llm)
    original = _Planner.plan

    def together_fails(self, specs):
        names = {s.name for s in specs}
        if {"dim_one", "dim_two"} <= names:
            raise TypeError("only together")
        return original(self, specs)

    monkeypatch.setattr(_Planner, "plan", together_fails)

    planned = plan(
        staged,
        table("core.dim_one", **dimension()),
        table("core.dim_two", **dimension()),
        column("core.dim_customer.segment"),
    )

    assert reasons(planned, 3) == [JOINT, None, None]
    assert "create core.dim_two" in items(planned)


def test_a_planner_that_never_works_still_keeps_the_removals(staged, model, fake_llm, monkeypatch):
    generate_first(staged, fake_llm)

    def broken(self, specs):
        raise TypeError("broken")

    monkeypatch.setattr(_Planner, "plan", broken)

    planned = plan(staged, column("core.dim_customer.segment"), remove("core.fact_sales"))

    assert reasons(planned, 2) == [MALFORMED, None]
    assert items(planned) == ["delete core.fact_sales"]


def test_an_empty_first_answer_does_not_close_the_run(staged, model, fake_llm):
    """A model that first answers "no changes" (say, after its answer was refused) and then
    sends its actions still gets them suggested: the later answer is the first one."""
    job = run(staged, fake_llm, [], [customer()])

    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    told = results(fake_llm)
    assert "No changes collected" in told[1] and '"finished"' not in told[2]


def test_actions_sent_as_a_json_string_are_read(staged, model, fake_llm):
    fake_llm.script(
        Reply(tool_calls=(tool("generate_dw_schema", "r"),)),
        Reply(
            tool_calls=(
                tool("generate_dw_schema", "g0", actions=json.dumps(as_actions([customer()]))),
            )
        ),
        Reply(tool_calls=(tool("generate_dw_schema", "g1", actions="[not json"),)),
        Reply(text="Generated the model."),
    )
    staged.app.state.services.clock.advance(timedelta(seconds=1))
    assert staged.client("editor").post(f"{dw(staged)}/generation/core").status_code == 202

    job = status(staged)["job"]
    assert job["status"] == "succeeded" and job["outcome"] == "1 suggestion."
    assert "`actions` must be a JSON array" in results(fake_llm)[2]
    assert "starting '[not json'" in results(fake_llm)[2]


def test_actions_wrapped_in_an_object_or_sent_alone_are_read():
    from dawam.modules.assistant.dw_generation import _actions_of

    one = {"action": "add_table", "target": "core.dim_a"}
    assert _actions_of({}) is None
    assert _actions_of({"actions": [one]}) == [one]
    assert _actions_of({"actions": {"actions": [one]}}) == [one]
    assert _actions_of({"actions": one}) == [one]
    assert _actions_of({"actions": json.dumps({"actions": [one]})}) == [one]
    fenced = "```json\n" + json.dumps([one]) + "\n```"
    assert _actions_of({"actions": fenced}) == [one]
    assert _actions_of(one) == [one]


def test_a_job_log_line_says_why_a_call_failed():
    def record(status: str, content: str | None) -> ToolCallRecord:
        return ToolCallRecord("c1", "generate_dw_schema", {}, status, 1, content=content)  # type: ignore[arg-type]

    assert call_line(record("ok", "{}")) == "generate_dw_schema ok"
    failed = record("error", '<data source="tool:x">\nInvalid  arguments:\n actions</data>')
    assert call_line(failed) == "generate_dw_schema error: Invalid arguments: actions"
    long = call_line(record("error", "x" * 600))
    assert long.endswith("…") and len(long) == len("generate_dw_schema error: ") + 500
