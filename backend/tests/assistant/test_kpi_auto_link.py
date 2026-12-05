"""Auto-link: the AI suggests what KPIs link to, as a background job whose suggestions wait
for a decision (spec §6.13). Jobs run inline in tests and the model is the scripted fake
provider."""

from __future__ import annotations

import importlib
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant import KPI_AUTO_LINK_JOB
from dawam.modules.assistant.kpi_auto_link import AUTO_LINK_PROMPT, _read, _schema_text
from dawam.modules.assistant.kpi_job_api import _auto_link_out
from dawam.modules.jobs import JobService, QueuedJobRunner
from dawam.modules.kpis.tables import KpiLinkSuggestionRecord, KpiRecord
from dawam.modules.llm import FakeAdapter, Reply
from dawam.modules.warehouse import DwSchema, SchemaColumn, SchemaTable, column_layers
from dawam.modules.warehouse.tables import (
    DataWarehouseRecord,
    DwColumnRecord,
    DwTableRecord,
    LineageEdgeRecord,
)
from tests.assistant import test_chat
from tests.assistant.test_chat import ask, conversation, tool
from tests.kpis import test_kpi_links
from tests.kpis.test_kpis import a_system, created, kpis_path
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)


def base(roles: RoleClients) -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}"


def answer(fake_llm: FakeAdapter, *answers: dict[str, Any]) -> None:
    fake_llm.script(Reply(text=json.dumps({"answers": list(answers)})))


def start(roles: RoleClients, body: dict[str, Any] | None = None, role="editor"):
    return roles.client(role).post(f"{base(roles)}/kpi-auto-link", json=body or {"scope": "all"})


def waiting(roles: RoleClients) -> dict[str, dict[str, Any]]:
    items = roles.client("editor").get(f"{base(roles)}/kpi-link-suggestions").json()["items"]
    return {i["kpi_name"]: i for i in items}


def staging_table(app, roles: RoleClients, name: str) -> str:
    """A Staging table with one column, its id (the modelling API only makes Core and Mart
    ones)."""
    now = datetime.now(UTC)
    with Session(app.state.engine) as db, db.begin():
        warehouse_id = db.scalars(
            sa.select(DataWarehouseRecord.id).where(
                DataWarehouseRecord.workspace_id == roles.workspace_id
            )
        ).one()
        table = DwTableRecord(
            data_warehouse_id=warehouse_id,
            layer="staging",
            name=name,
            kind="dimension",
            created_at=now,
            updated_at=now,
            version=1,
        )
        db.add(table)
        db.flush()
        column = DwColumnRecord(
            table_id=table.id,
            name="amount",
            ordinal=1,
            data_type={"type": "decimal"},
            is_nullable=True,
            role="attribute",
            created_at=now,
            updated_at=now,
            version=1,
        )
        db.add(column)
        db.flush()
        return str(column.id)


def skipped(roles: RoleClients) -> list[tuple[str, str]]:
    items = (
        roles.client("editor")
        .get(
            f"{base(roles)}/data-warehouse/skipped-actions",
            params={"source": "auto_link", "layer": "kpi"},
        )
        .json()["items"]
    )
    assert all(i["action"] == "link_kpi" for i in items)
    return [(i["target"], i["reason"]) for i in items]


def job(roles: RoleClients) -> dict[str, Any]:
    return roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]


def test_all_picks_kpis_without_links_and_invalid_answers_are_dropped(
    roles, model, warehouse, fake_llm: FakeAdapter, app
):
    total = created(roles, name="Total loans", definition="Sum of loan amounts")
    mix = created(roles, name="Loan mix")
    staging_table(app, roles, "stg_writeoffs")
    linked = created(roles, name="Already linked")
    assert test_kpi_links.put_links(roles, linked, [warehouse["amount"]["id"]]).status_code == 200
    core_amount = warehouse["amount"]["id"]
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount_m"]["id"]]},
        {
            "kpi_id": mix["id"],
            "cannot_compute": "Needs the write-off amount",
            "reason": "needs_redesign",
            "staging_tables": ["stg_writeoffs", "stg_made_up"],
        },
        {"kpi_id": linked["id"], "columns": [core_amount]},  # not a KPI the job read
        {"kpi_id": str(uuid.uuid4()), "columns": [core_amount]},
    )

    started = start(roles)

    assert started.status_code == 202, started.text
    prompt = " ".join(m.content or "" for m in fake_llm.calls[-1].messages)
    assert "Total loans" in prompt and "Sum of loan amounts" in prompt
    assert "Already linked" not in prompt
    assert "stg_writeoffs" in prompt
    system = fake_llm.calls[-1].messages[0].content or ""
    assert "never answer `cannot_compute` just because Mart lacks a" in system
    job = roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]
    assert job["status"] == "succeeded" and job["scope"] == "all"
    assert (job["linked"], job["cannot_compute"], job["skipped"]) == (1, 1, 2)
    assert len(fake_llm.calls) == 1  # unknown ids can't be sent back: no fix round
    shown = waiting(roles)
    assert [c["column_name"] for c in shown["Total loans"]["columns"]] == ["amount_m"]
    assert shown["Loan mix"]["cannot_compute_note"] == "Needs the write-off amount"
    assert shown["Loan mix"]["cannot_compute_reason"] == "needs_redesign"
    assert shown["Loan mix"]["staging_tables"] == ["stg_writeoffs"]  # the made-up one is dropped
    assert shown["Loan mix"]["stale"] is False


def test_each_dropped_answer_is_skipped_with_its_reason_and_a_bad_column_skips_the_kpi(
    roles, model, warehouse, fake_llm: FakeAdapter, app
):
    gone, staged, empty, half, garbled = (
        created(roles, name=n) for n in ("Gone", "Staged", "Empty", "Half", "Garbled")
    )
    staging = staging_table(app, roles, "stg_loans")
    ghost = str(uuid.uuid4())
    answers = (
        {"kpi_id": gone["id"], "columns": [ghost]},
        {"kpi_id": staged["id"], "columns": [staging]},
        {"kpi_id": empty["id"]},
        {"kpi_id": half["id"], "columns": [warehouse["amount"]["id"], ghost]},
        {"kpi_id": garbled["id"], "columns": ["col-1"]},
        {"kpi_id": "kpi-1", "columns": [warehouse["amount"]["id"]]},
    )
    answer(fake_llm, *answers)
    answer(fake_llm, *answers)  # the fix round skips the same again: it stops

    start(roles)

    assert job(roles)["status"] == "succeeded"
    assert len(fake_llm.calls) == 2
    fix = fake_llm.calls[1].messages[-1].content or ""
    assert "Fix round 1 of 2" in fix and "Not a valid KPI id" not in fix
    assert sorted(skipped(roles)) == sorted(
        [
            ("kpi-1", "Not a valid KPI id."),
            ("Gone", f"Column {ghost} doesn't exist or was deleted."),
            ("Staged", f"Column {staging} isn't in Core or Mart (it's in staging)."),
            ("Empty", "The answer has neither columns nor a note."),
            ("Half", f"Column {ghost} doesn't exist or was deleted."),
            ("Garbled", "Not a valid column id: col-1."),
        ]
    )
    assert job(roles)["skipped"] == 6
    assert waiting(roles) == {}


def test_fix_rounds_send_back_the_skipped_kpis_and_stop_after_two(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    fake_llm.script(Reply(text="not json"))  # unreadable: the whole batch is skipped
    for _ in range(2):  # Total loans: another missing column each round; Loan mix left out
        answer(fake_llm, {"kpi_id": total["id"], "columns": [str(uuid.uuid4())]})

    start(roles)

    assert len(fake_llm.calls) == 3
    first_fix = fake_llm.calls[1].messages[-1].content or ""
    assert "The AI's reply was not readable." in first_fix and "Loan mix" in first_fix
    assert "Loan mix" not in (fake_llm.calls[2].messages[-1].content or "")  # withdrawn
    assert [target for target, _ in skipped(roles)] == ["Total loans"]
    assert "doesn't exist or was deleted" in skipped(roles)[0][1]
    assert (job(roles)["linked"], job(roles)["skipped"]) == (0, 1)
    assert mix["id"] not in {s["kpi_id"] for s in waiting(roles).values()}


def test_a_fix_round_can_link_and_an_empty_one_withdraws_and_a_clean_run_clears(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    answer(fake_llm)  # neither KPI answered
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]},
        {"kpi_id": mix["id"], "columns": ["bad"]},
    )
    answer(fake_llm, {"kpi_id": mix["id"], "columns": ["bad"]})  # the same: skipped for good
    start(roles)
    assert "The AI didn't answer this KPI." in (fake_llm.calls[1].messages[-1].content or "")
    assert job(roles)["linked"] == 1 and skipped(roles) == [
        ("Loan mix", "Not a valid column id: bad.")
    ]

    answer(fake_llm, {"kpi_id": mix["id"], "columns": ["bad"]})
    answer(fake_llm)  # an empty fix round withdraws it
    start(roles)

    assert skipped(roles) == []


def test_one_kpi_run_replaces_only_its_skipped_row(roles, model, warehouse, fake_llm: FakeAdapter):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    for _ in range(2):
        answer(fake_llm, {"kpi_id": total["id"]}, {"kpi_id": mix["id"]})
    start(roles)
    assert {t for t, _ in skipped(roles)} == {"Total loans", "Loan mix"}

    answer(fake_llm, {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]})
    assert start(roles, {"kpi_id": total["id"]}).status_code == 202

    assert list(waiting(roles)) == ["Total loans"]
    assert skipped(roles) == [("Loan mix", "The answer has neither columns nor a note.")]


def test_one_job_runs_per_workspace_and_it_needs_core_or_mart(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    queue = QueuedJobRunner()
    queue.register(KPI_AUTO_LINK_JOB, lambda params, ctx: None)
    state = roles.app.state
    JobService(state.engine, runner=queue, clock=state.services.clock).submit(
        roles.workspace_id,
        KPI_AUTO_LINK_JOB,
        {"scope": "all"},
        title="Auto-link KPIs",
        created_by=roles.user("editor").id,
    )

    refused = start(roles)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "kpi_auto_link_running"


def test_it_is_unavailable_without_core_or_mart_tables(roles, model, fake_llm: FakeAdapter):
    created(roles, name="Total loans")
    roles.client("editor").post(
        f"{base(roles)}/data-warehouse", json={"target_platform": "postgresql"}
    )

    refused = start(roles)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "kpi_auto_link_unavailable"


def test_all_overwrites_every_waiting_suggestion(roles, model, warehouse, fake_llm: FakeAdapter):
    mix = created(roles, name="Loan mix")
    answer(fake_llm, {"kpi_id": mix["id"], "cannot_compute": "Needs the write-off amount"})
    start(roles)

    answer(fake_llm, {"kpi_id": mix["id"], "columns": [warehouse["amount"]["id"]]})
    start(roles)  # the suggestion is current, and is read again anyway

    assert len(fake_llm.calls) == 2
    assert [c["column_name"] for c in waiting(roles)["Loan mix"]["columns"]] == ["amount"]


def test_all_reads_a_linked_kpi_again_after_a_model_change_and_stores_only_changes(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    amount = warehouse["amount"]["id"]
    assert test_kpi_links.put_links(roles, total, [amount]).status_code == 200
    start(roles)
    assert fake_llm.calls == []  # linked against the current model

    test_kpi_links.column(roles, warehouse["core"]["id"], "fee", "measure", additivity="additive")
    answer(fake_llm, {"kpi_id": total["id"], "columns": [amount]})
    start(roles)

    assert len(fake_llm.calls) == 1
    assert waiting(roles) == {}  # same columns: nothing stored
    start(roles)
    assert len(fake_llm.calls) == 1  # and checked against this model

    test_kpi_links.column(roles, warehouse["core"]["id"], "fee2", "measure", additivity="additive")
    answer(fake_llm, {"kpi_id": total["id"], "columns": [warehouse["amount_m"]["id"]]})
    start(roles)

    shown = waiting(roles)["Total loans"]
    assert [c["column_name"] for c in shown["columns"]] == ["amount_m"]
    assert [c["column_name"] for c in shown["current_columns"]] == ["amount"]


def test_all_reads_a_marked_kpi_again_once_the_model_changed(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    mix = created(roles, name="Loan mix")
    assert (
        test_kpi_links.put_mark(roles, mix, "No data", reason="not_in_sources").status_code == 200
    )
    start(roles)
    assert fake_llm.calls == []  # marked against the current model

    test_kpi_links.column(roles, warehouse["core"]["id"], "fee", "measure", additivity="additive")
    answer(fake_llm, {"kpi_id": mix["id"], "columns": [warehouse["amount"]["id"]]})
    start(roles)

    assert len(fake_llm.calls) == 1
    marked = roles.client("editor").get(f"{kpis_path(roles)}/{mix['id']}/links").json()
    assert marked["not_computable"] is True  # the mark stays until the suggestion is accepted
    assert list(waiting(roles)) == ["Loan mix"]
    # rejected: not asked again until the model changes once more
    rejected = roles.client("editor").delete(f"{base(roles)}/kpi-link-suggestions/{mix['id']}")
    assert rejected.status_code == 204
    start(roles)
    assert len(fake_llm.calls) == 1


def test_accept_saves_links_or_the_mark_and_accept_all_skips_out_of_date_ones(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]},
        {"kpi_id": mix["id"], "cannot_compute": "Needs the write-off amount"},
    )
    start(roles)
    editor = roles.client("editor")
    path = f"{base(roles)}/kpi-link-suggestions"

    accepted = editor.post(f"{path}/{total['id']}/accept", json={"version": total["version"]})
    stale = editor.post(f"{path}/{mix['id']}/accept", json={"version": 99})

    assert accepted.status_code == 204
    links = editor.get(f"{kpis_path(roles)}/{total['id']}/links").json()
    assert [i["column_name"] for i in links["items"]] == ["amount"]
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "version_conflict"
    assert list(waiting(roles)) == ["Loan mix"]
    # an unrelated model change leaves it as it is
    test_kpi_links.column(roles, warehouse["core"]["id"], "fee", "measure", additivity="additive")
    assert waiting(roles)["Loan mix"]["out_of_date"] is None
    assert editor.post(f"{path}/accept-all").json() == {"accepted": 1, "skipped": 0}


def test_a_suggestion_goes_out_of_date_on_read_and_accepting_it_is_409(
    roles, model, warehouse, fake_llm: FakeAdapter, app
):
    renamed, deleted, removed = (created(roles, name=n) for n in ("Renamed", "Deleted", "Removed"))
    rate = warehouse["rate"]["id"]
    answer(
        fake_llm,
        {"kpi_id": renamed["id"], "columns": [warehouse["amount"]["id"]]},
        {"kpi_id": deleted["id"], "columns": [rate]},
        {"kpi_id": removed["id"], "columns": [warehouse["amount_m"]["id"]]},
    )
    start(roles)
    editor = roles.client("editor")
    core = f"{base(roles)}/data-warehouse/tables/{warehouse['core']['id']}/columns"
    assert editor.patch(
        f"{core}/{warehouse['amount']['id']}", json={"version": 1, "name": "principal"}
    ).is_success
    assert editor.delete(f"{core}/{rate}").status_code == 204
    with Session(app.state.engine) as db, db.begin():
        db.execute(
            sa.update(KpiRecord)
            .where(KpiRecord.id == uuid.UUID(removed["id"]))
            .values(review_state="rejected")
        )

    shown = waiting(roles)

    assert shown["Renamed"]["out_of_date"] == (
        "Column fact_loan.amount was renamed to fact_loan.principal."
    )
    assert shown["Deleted"]["out_of_date"] == (
        "Column fact_loan.rate was deleted or is no longer in Core or Mart."
    )
    assert shown["Removed"]["out_of_date"] == "The KPI isn't in the KPIs tab."
    assert all(s["stale"] for s in shown.values())
    path = f"{base(roles)}/kpi-link-suggestions"
    for kpi in (renamed, deleted):
        refused = editor.post(f"{path}/{kpi['id']}/accept", json={"version": kpi["version"]})
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "suggestion_stale"
    assert editor.post(f"{path}/accept-all").json() == {"accepted": 0, "skipped": 3}
    assert editor.delete(f"{path}/{deleted['id']}").status_code == 204


def test_accept_all_and_the_mark(roles, model, warehouse, fake_llm: FakeAdapter, app):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    staging_table(app, roles, "stg_writeoffs")
    answer(
        fake_llm,
        {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]},
        {
            "kpi_id": mix["id"],
            "cannot_compute": "Needs the write-off amount",
            "reason": "needs_redesign",
            "staging_tables": ["stg_writeoffs"],
        },
    )
    start(roles)
    editor = roles.client("editor")

    done = editor.post(f"{base(roles)}/kpi-link-suggestions/accept-all")

    assert done.json() == {"accepted": 2, "skipped": 0}
    marked = editor.get(f"{kpis_path(roles)}/{mix['id']}/links").json()
    assert marked["not_computable"] is True
    assert marked["not_computable_note"] == "Needs the write-off amount"
    assert marked["not_computable_reason"] == "needs_redesign"
    assert marked["not_computable_tables"] == ["stg_writeoffs"]
    assert waiting(roles) == {}


def test_accept_all_for_one_source_system(roles, model, warehouse, fake_llm: FakeAdapter):
    cbs = a_system(roles)
    mine = created(roles, name="Total loans", source_system_id=cbs)
    other = created(roles, name="Loan mix")
    amount = warehouse["amount"]["id"]
    answer(
        fake_llm,
        {"kpi_id": mine["id"], "columns": [amount]},
        {"kpi_id": other["id"], "columns": [amount]},
    )
    start(roles)

    done = roles.client("editor").post(
        f"{base(roles)}/kpi-link-suggestions/accept-all", params={"source_system_id": cbs}
    )

    assert done.json() == {"accepted": 1, "skipped": 0}
    assert list(waiting(roles)) == ["Loan mix"]


def test_saving_links_by_hand_deletes_the_waiting_suggestion(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    total = created(roles, name="Total loans")
    answer(fake_llm, {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]})
    start(roles)

    saved = test_kpi_links.put_links(roles, total, [warehouse["amount_m"]["id"]])

    assert saved.status_code == 200
    assert waiting(roles) == {}


def test_viewers_get_403(roles, model, warehouse, fake_llm: FakeAdapter):
    viewer = roles.client("viewer")

    assert start(roles, role="viewer").status_code == 403
    assert viewer.get(f"{base(roles)}/kpi-auto-link").status_code == 403
    assert viewer.get(f"{base(roles)}/kpi-link-suggestions").status_code == 403


def test_the_old_link_tools_are_gone_and_the_new_one_starts_the_job(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    created(roles, name="Total loans")

    fake_llm.calls.clear()
    fake_llm.script(
        Reply(tool_calls=(tool("start_kpi_auto_link"),)),
        Reply(text=json.dumps({"answers": []})),  # the job's answer
        Reply(text=json.dumps({"answers": []})),  # its fix round withdraws the KPI
        Reply(text="Started."),
    )
    client = roles.client("editor")
    events = ask(client, roles, conversation(client, roles), "Link my KPIs")

    [(_, shown)] = [e for e in events if e[0] == "tool"]
    assert shown["status"] == "ok"
    job = roles.client("editor").get(f"{base(roles)}/kpi-auto-link").json()["job"]
    assert job["status"] == "succeeded"
    offered = {t.name for call in fake_llm.calls for t in call.tools}
    assert "propose_kpi_links" not in offered and "get_kpi_link_candidates" not in offered


def test_a_core_column_a_mart_column_reads_is_still_a_valid_link(
    roles, model, warehouse, fake_llm: FakeAdapter, app
):
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    amount = warehouse["amount"]["id"]
    answer(fake_llm, {"kpi_id": total["id"], "columns": [amount]})
    start(roles)
    with Session(app.state.engine) as db, db.begin():  # a Mart column now reads Core's amount
        db.add(
            LineageEdgeRecord(
                kind="value",
                from_type="dw_column",
                from_id=uuid.UUID(amount),
                to_type="dw_column",
                to_id=uuid.UUID(warehouse["amount_m"]["id"]),
            )
        )

    # The Mart total may lack the KPI's breakdown, so the Core link stays valid.
    assert waiting(roles)["Total loans"]["out_of_date"] is None
    answer(fake_llm, {"kpi_id": mix["id"], "columns": [amount]})
    assert start(roles, {"kpi_id": mix["id"]}).status_code == 202
    assert skipped(roles) == []
    assert set(waiting(roles)) == {"Total loans", "Loan mix"}


def test_the_skipped_list_reads_the_kpis_current_name(
    roles, model, warehouse, fake_llm: FakeAdapter
):
    mix = created(roles, name="Loan mix")
    for _ in range(2):
        answer(fake_llm, {"kpi_id": mix["id"]})
    start(roles)

    renamed = roles.client("editor").patch(
        f"{kpis_path(roles)}/{mix['id']}", json={"version": mix["version"], "name": "Loan split"}
    )

    assert renamed.status_code == 200, renamed.text
    assert skipped(roles) == [("Loan split", "The answer has neither columns nor a note.")]


def test_the_migration_names_the_columns_of_older_suggestions(
    roles, model, warehouse, fake_llm: FakeAdapter, app
):
    total = created(roles, name="Total loans")
    answer(fake_llm, {"kpi_id": total["id"], "columns": [warehouse["amount"]["id"]]})
    start(roles)
    migration = importlib.import_module(
        "dawam.migrations.versions.20261211_e7a3c9d1b524_kpi_link_suggestion_column_names"
    )
    with Session(app.state.engine) as db, db.begin():
        db.execute(sa.update(KpiLinkSuggestionRecord).values(column_names={}))
        db.execute(sa.text(migration.BACKFILL))

    with Session(app.state.engine) as db:
        row = db.get(KpiLinkSuggestionRecord, uuid.UUID(total["id"]))
        assert row is not None
        assert row.column_names == {warehouse["amount"]["id"]: "fact_loan.amount"}


def test_column_layers_tells_a_staging_column_from_a_missing_one(roles, model, warehouse, app):
    staging = uuid.UUID(staging_table(app, roles, "stg_loans"))
    core = uuid.UUID(warehouse["amount"]["id"])

    with Session(app.state.engine) as db:
        found = column_layers(db, roles.workspace_id, [staging, core, uuid.uuid4()])

    assert found == {staging: "staging", core: "core"}


def test_a_fix_round_ignores_a_kpi_it_did_not_ask_about_and_skips_one_answered_twice():
    asked, other = uuid.uuid4(), uuid.uuid4()
    names = {asked: "Total loans", other: "Loan mix"}

    kept, skips = _read(
        [
            {"kpi_id": str(other), "cannot_compute": "Needs data"},
            {"kpi_id": str(asked), "cannot_compute": "Needs data"},
            {"kpi_id": str(asked), "columns": [str(uuid.uuid4())]},
            {"kpi_id": str(asked), "cannot_compute": "Once more"},
        ],
        names,
        {asked},
    )

    assert kept == []
    assert [(s.kpi_id, s.reason) for s in skips] == [(asked, "The AI answered this KPI twice.")]


def test_an_older_job_reads_its_dropped_count_as_skipped():
    def job(result: dict[str, int]) -> Any:
        return SimpleNamespace(
            id=uuid.uuid4(),
            status="succeeded",
            error=None,
            result=result,
            params={},
            created_at=datetime.now(UTC),
            finished_at=datetime.now(UTC),
        )

    assert _auto_link_out(job({"linked": 1, "dropped": 2})).skipped == 2
    assert _auto_link_out(job({"skipped": 3, "dropped": 2})).skipped == 3


def test_the_schema_names_each_key_s_table_and_the_prompt_asks_for_columns_that_join():
    fact_id, dim_id = uuid.uuid4(), uuid.uuid4()

    def col(table_id: uuid.UUID, table: str, layer: str, name: str, **extra: Any) -> SchemaColumn:
        return SchemaColumn(uuid.uuid4(), table_id, table, layer, name, "fk", None, **extra)

    schema = DwSchema(
        "postgresql",
        {"core": "core", "mart": "mart"},
        (
            SchemaTable(dim_id, "core", "dim_customer", "dimension", ()),
            SchemaTable(
                fact_id,
                "mart",
                "fact_sales",
                "fact",
                (
                    col(
                        fact_id,
                        "fact_sales",
                        "mart",
                        "dim_customer_key",
                        references_table_id=dim_id,
                    ),
                    col(fact_id, "fact_sales", "mart", "fact_sales_key", is_system=True),
                ),
            ),
        ),
    )

    text = _schema_text(schema)
    assert "dim_customer_key [id" in text and "fk, joins core.dim_customer]" in text
    assert "fact_sales_key" not in text
    assert "The linked columns must join" in AUTO_LINK_PROMPT
    assert "link it only when it has every column the KPI needs" in AUTO_LINK_PROMPT
