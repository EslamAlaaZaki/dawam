"""Auto-link drafts each KPI's Formula SQL with its links (#706): the case table, the ``keep``
answer, the SQL checks and their fix rounds, the scopes, and accepting, editing and rejecting
links and SQL together. Jobs run inline in tests and the model is the scripted fake provider."""

from __future__ import annotations

import importlib
import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.assistant.internal.structured import parse_auto_link
from dawam.modules.assistant.kpi_auto_link import AUTO_LINK_PROMPT
from dawam.modules.kpis import KpiLinkSuggestionService
from dawam.modules.kpis.link_suggestions import _bind_parameter
from dawam.modules.kpis.tables import KpiLinkSuggestionRecord, KpiRecord
from dawam.modules.llm import FakeAdapter
from dawam.modules.warehouse import DwSchema
from tests.assistant import test_chat
from tests.assistant.test_kpi_auto_link import answer, base, job, skipped, staging_table, waiting
from tests.kpis import test_kpi_links
from tests.kpis.test_kpis import created, kpis_path
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # Core fact_loan (amount, rate), Mart mart_loan (amount_m)

AMOUNT_SQL = "SELECT SUM(amount) AS total FROM fact_loan"
AMOUNT_SQL_SPACED = "select  sum(amount) as TOTAL\nfrom FACT_LOAN"  # the same, ignoring case
OTHER_AMOUNT_SQL = "SELECT SUM(amount) / 1000 AS total_k FROM fact_loan"
RATE_SQL = "SELECT AVG(rate) AS avg_rate FROM fact_loan"
READS_BOTH = "SELECT SUM(amount * rate) AS weighted FROM fact_loan"  # rate isn't linked
LEFT_OUT = "The Formula SQL was left out"
NO_SQL = "No Formula SQL drafted."
AFTER_1 = "Formula SQL not drafted after 1 fix round: "  # a links suggestion waits


def run(roles: RoleClients, fake_llm: FakeAdapter, kpi: dict, entry: dict, rounds: int = 1):
    """Auto-link one KPI with the same answer in every round (a fix round that skips the
    same again stops the job)."""
    for _ in range(rounds):
        answer(fake_llm, {"kpi_id": kpi["id"], **entry})
    roles.app.state.services.clock.advance(timedelta(seconds=1))  # the newest job is this one
    started = start(roles, {"kpi_id": kpi["id"]})
    assert started.status_code == 202, started.text
    assert job(roles)["status"] == "succeeded", job(roles)


def start(roles: RoleClients, body: dict[str, Any]):
    return roles.client("editor").post(f"{base(roles)}/kpi-auto-link", json=body)


def kpi_with(roles: RoleClients, warehouse: dict, links: str, sql: str | None) -> dict:
    """A KPI with ``links`` (``none``, ``amount`` or ``mark``) and Formula SQL ``sql``."""
    kpi = created(roles, name="Total loans", **({"formula_sql": sql} if sql else {}))
    if links == "amount":
        put = test_kpi_links.put_links(roles, kpi, [warehouse["amount"]["id"]])
    elif links == "mark":
        put = test_kpi_links.put_mark(roles, kpi, "No write-offs", reason="not_in_sources")
    else:
        return kpi
    assert put.status_code == 200, put.text
    return kpi | {"version": put.json()["version"]}


# Each row of #706's case table: what the KPI has (links, SQL), what the AI answers, how many
# rounds it answers the same, and what shows: the suggestion (or none), ``unchanged``, a skip.
CASES = [
    # 1: no links, no SQL, can't compute: a Can't be computed row.
    ("1", "none", None, {"cannot_compute": "Needs write-offs"}, 1, {"cannot": True}, 0, None),
    # 2: no links, no SQL, new links and valid SQL: links and SQL.
    ("2", "none", None, {"columns": ["amount"], "formula_sql": AMOUNT_SQL}, 1,
     {"columns": ["amount"], "sql": AMOUNT_SQL}, 0, None),
    # 3: new links and no SQL: links only.
    # An answer with links but no SQL goes back in a fix round, then is a Skipped row.
    ("3", "none", None, {"columns": ["amount"]}, 2, {"columns": ["amount"], "sql": None}, 0,
     f"{AFTER_1}no Formula SQL drafted."),
    # 3: new links and SQL that fails its checks: links only, and a skip.
    ("3-failed", "none", None, {"columns": ["amount"], "formula_sql": READS_BOTH}, 2,
     {"columns": ["amount"], "sql": None}, 0,
     f"{AFTER_1}the Formula SQL was left out: it reads fact_loan.rate"),
    # 4: no links, has SQL, new links and other SQL: links, current and proposed SQL.
    ("4", "none", RATE_SQL, {"columns": ["amount"], "formula_sql": AMOUNT_SQL}, 1,
     {"columns": ["amount"], "sql": AMOUNT_SQL, "current_sql": RATE_SQL}, 0, None),
    # 5: no links, has SQL, new links and the same SQL: links only.
    ("5", "none", AMOUNT_SQL, {"columns": ["amount"], "formula_sql": AMOUNT_SQL_SPACED}, 1,
     {"columns": ["amount"], "sql": None, "fix": False}, 0, None),
    # 6: linked, can't compute: nothing, the links stay.
    ("6", "amount", None, {"cannot_compute": "Needs write-offs"}, 1, None, 1, None),
    # 7: linked, no SQL, the same links with valid SQL: Change SQL.
    ("7", "amount", None, {"columns": ["amount"], "formula_sql": AMOUNT_SQL}, 1,
     {"columns": ["amount"], "current": ["amount"], "sql": AMOUNT_SQL}, 0, None),
    # 8: linked, no SQL, the same links without SQL: nothing.
    ("8", "amount", None, {"columns": ["amount"]}, 2, None, 0, NO_SQL),  # skipped, not unchanged
    # 8: the same links with SQL that fails: nothing, and a skip.
    ("8-failed", "amount", None, {"columns": ["amount"], "formula_sql": "SELEC amount FRM"}, 2,
     None, 0, LEFT_OUT),
    # 9: linked, has SQL, the same links and the same SQL: nothing.
    ("9", "amount", AMOUNT_SQL, {"columns": ["amount"], "formula_sql": AMOUNT_SQL_SPACED}, 1,
     None, 1, None),
    # 10: linked, has SQL, the same links and other SQL: Change SQL, current and proposed.
    ("10", "amount", AMOUNT_SQL, {"columns": ["amount"], "formula_sql": OTHER_AMOUNT_SQL}, 1,
     {"columns": ["amount"], "sql": OTHER_AMOUNT_SQL, "current_sql": AMOUNT_SQL}, 0, None),
    # 11: linked, has SQL, the same links, SQL that fails: nothing, the SQL stays, a skip.
    ("11", "amount", AMOUNT_SQL, {"columns": ["amount"], "formula_sql": READS_BOTH}, 2, None, 0,
     LEFT_OUT),
    # 12: linked, no SQL, other links with valid SQL: change links and proposed SQL.
    ("12", "amount", None, {"columns": ["rate"], "formula_sql": RATE_SQL}, 1,
     {"columns": ["rate"], "current": ["amount"], "sql": RATE_SQL}, 0, None),
    # 13: linked, no SQL, other links, SQL that fails: change links only, a skip.
    ("13", "amount", None, {"columns": ["rate"], "formula_sql": AMOUNT_SQL}, 2,
     {"columns": ["rate"], "current": ["amount"], "sql": None, "fix": False}, 0,
     f"{AFTER_1}the Formula SQL was left out: it reads fact_loan.amount"),
    # 14: linked, has SQL, other links with valid SQL: change links, current and proposed SQL.
    ("14", "amount", AMOUNT_SQL, {"columns": ["rate"], "formula_sql": RATE_SQL}, 1,
     {"columns": ["rate"], "sql": RATE_SQL, "current_sql": AMOUNT_SQL, "fix": False}, 0, None),
    # 15: linked, has SQL, other links without SQL: change links with the SQL-fix warning.
    ("15", "amount", AMOUNT_SQL, {"columns": ["rate"]}, 2,
     {"columns": ["rate"], "sql": None, "current_sql": AMOUNT_SQL, "fix": True}, 0,
     f"{AFTER_1}no Formula SQL drafted."),
    # 16: marked, can't compute for the same reason: nothing.
    ("16", "mark", None, {"cannot_compute": "Still none", "reason": "not_in_sources"}, 1, None,
     1, None),
    # 18: marked, new links with SQL: as row 2.
    ("18", "mark", None, {"columns": ["amount"], "formula_sql": AMOUNT_SQL}, 1,
     {"columns": ["amount"], "sql": AMOUNT_SQL}, 0, None),
]  # fmt: skip


@pytest.mark.parametrize(
    ("row", "links", "sql", "entry", "rounds", "shown", "unchanged", "skip"),
    CASES,
    ids=[c[0] for c in CASES],
)
def test_each_row_of_the_case_table(
    roles, model, warehouse, fake_llm: FakeAdapter, row, links, sql, entry, rounds, shown,
    unchanged, skip,
):  # fmt: skip
    kpi = kpi_with(roles, warehouse, links, sql)
    entry = dict(entry)
    if "columns" in entry:
        entry["columns"] = [warehouse[c]["id"] for c in entry["columns"]]

    run(roles, fake_llm, kpi, entry, rounds)

    found = waiting(roles).get("Total loans")
    if shown is None:
        assert found is None
    elif shown.get("cannot"):
        assert found is not None and found["columns"] == []
        assert found["cannot_compute_reason"] == "not_in_sources"
    else:
        assert found is not None
        assert [c["column_name"] for c in found["columns"]] == shown["columns"]
        assert [c["column_name"] for c in found["current_columns"]] == shown.get(
            "current", ["amount"] if links == "amount" else []
        )
        assert found["formula_sql"] == shown["sql"]
        assert found["current_formula_sql"] == shown.get("current_sql", sql)
        assert found["sql_fix_needed"] is shown.get("fix", False)
        assert found["stale"] is False
    assert job(roles)["unchanged"] == unchanged
    reasons = [reason for _, reason in skipped(roles)]
    if skip is None:
        assert reasons == []
    else:
        assert len(reasons) == 1 and reasons[0].startswith(skip), reasons
        assert len(fake_llm.calls) == 2  # sent back in a fix round
    kept = roles.client("editor").get(f"{kpis_path(roles)}/{kpi['id']}").json()
    assert kept["formula_sql"] == sql  # nothing changes until a member accepts


def test_row_6_removes_an_older_waiting_suggestion(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "amount", None)
    run(roles, fake_llm, kpi, {"columns": [warehouse["rate"]["id"]]})
    assert "Total loans" in waiting(roles)

    run(roles, fake_llm, kpi, {"cannot_compute": "Needs write-offs"})

    assert waiting(roles) == {}
    assert job(roles)["unchanged"] == 1


def test_row_17_a_marked_kpi_for_another_reason_shows_the_new_one(
    roles, model, warehouse, fake_llm, app
):
    kpi = kpi_with(roles, warehouse, "mark", None)
    staging_table(app, roles, "stg_writeoffs")

    run(
        roles,
        fake_llm,
        kpi,
        {
            "cannot_compute": "Write-offs aren't modelled",
            "reason": "needs_redesign",
            "staging_tables": ["stg_writeoffs"],
        },
    )

    found = waiting(roles)["Total loans"]
    assert found["cannot_compute_reason"] == "needs_redesign"
    assert found["staging_tables"] == ["stg_writeoffs"]
    assert found["formula_sql"] is None


def test_a_can_t_compute_answer_never_carries_sql(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "none", None)

    run(roles, fake_llm, kpi, {"cannot_compute": "Needs write-offs", "formula_sql": AMOUNT_SQL})

    assert waiting(roles)["Total loans"]["formula_sql"] is None


def test_a_fix_round_can_mend_the_sql(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "none", None)
    amount = warehouse["amount"]["id"]
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": READS_BOTH})
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": AMOUNT_SQL})

    start(roles, {"kpi_id": kpi["id"]})

    fix = fake_llm.calls[1].messages[-1].content or ""
    assert "Fix round 1 of 2" in fix and "fact_loan.rate, which aren't linked" in fix
    assert waiting(roles)["Total loans"]["formula_sql"] == AMOUNT_SQL
    assert skipped(roles) == []
    assert (job(roles)["linked"], job(roles)["unchanged"]) == (1, 0)  # counted once


def test_a_kpi_counts_once_by_its_last_answer(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    amount = warehouse["amount"]["id"]
    # Row 11 in round 0 (unchanged, SQL skipped), then row 10 in the fix round.
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": READS_BOTH})
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": OTHER_AMOUNT_SQL})

    start(roles, {"kpi_id": kpi["id"]})

    assert (job(roles)["linked"], job(roles)["unchanged"], job(roles)["skipped"]) == (1, 0, 0)
    assert waiting(roles)["Total loans"]["formula_sql"] == OTHER_AMOUNT_SQL


def test_an_sql_edit_made_while_the_job_runs_makes_the_suggestion_out_of_date(
    roles, model, warehouse, fake_llm, monkeypatch
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    original = KpiLinkSuggestionService.targets

    calls: list[int] = []

    def then_edited(self, *args, **kwargs):  # the member edits the SQL once the job has read it
        found = original(self, *args, **kwargs)
        calls.append(1)
        if len(calls) < 2:  # the start's check, then the job's read
            return found
        with Session(roles.app.state.engine) as db, db.begin():
            db.execute(sa.update(KpiRecord).values(formula_sql=RATE_SQL))
        return found

    monkeypatch.setattr(KpiLinkSuggestionService, "targets", then_edited)

    run(
        roles,
        fake_llm,
        kpi,
        {"columns": [warehouse["amount"]["id"]], "formula_sql": OTHER_AMOUNT_SQL},
    )

    shown = waiting(roles)["Total loans"]
    assert shown["out_of_date"] == "The KPI's Formula SQL changed since this was suggested."


@pytest.mark.parametrize(
    ("links", "sql", "skip"),
    [
        ("amount", AMOUNT_SQL, None),
        ("mark", None, None),
        ("none", None, "Kept the current value, but the KPI has no links."),
        ("amount", None, "Kept the current value, but the KPI has no Formula SQL."),
    ],
    ids=["links-and-sql", "mark", "no-links", "links-without-sql"],
)
def test_keep_stores_nothing_only_for_a_kpi_that_has_what_it_needs(
    roles, model, warehouse, fake_llm, links, sql, skip
):
    kpi = kpi_with(roles, warehouse, links, sql)

    run(roles, fake_llm, kpi, {"keep": True}, rounds=1 if skip is None else 2)

    assert waiting(roles) == {}
    if skip is None:
        assert job(roles)["unchanged"] == 1 and skipped(roles) == []
        assert len(fake_llm.calls) == 1
    else:
        assert skipped(roles) == [("Total loans", skip)]
        assert "Fix round 1 of 2" in (fake_llm.calls[1].messages[-1].content or "")


def test_the_prompt_carries_each_kpi_s_links_mark_and_sql_and_asks_to_keep_them(
    roles, model, warehouse, fake_llm, app
):
    staging_table(app, roles, "stg_writeoffs")
    linked = created(roles, name="Linked", formula_sql=AMOUNT_SQL)
    test_kpi_links.put_links(roles, linked, [warehouse["amount"]["id"]])
    marked = created(roles, name="Marked")
    test_kpi_links.put_mark(roles, marked, "None", reason="needs_redesign")
    with Session(roles.app.state.engine) as db, db.begin():
        db.execute(sa.text("UPDATE kpis SET not_computable_tables = '[\"stg_writeoffs\"]'"))
    answer(fake_llm, {"kpi_id": linked["id"], "keep": True}, {"kpi_id": marked["id"], "keep": True})

    start(roles, {"scope": "all"})

    prompt = fake_llm.calls[-1].messages[-1].content or ""
    assert "current links: fact_loan.amount" in prompt
    assert f"current formula SQL: {AMOUNT_SQL}" in prompt
    assert "can't-compute mark: needs_redesign (stg_writeoffs)" in prompt
    assert "Formula SQL in postgresql SQL" in prompt
    system = fake_llm.calls[-1].messages[0].content or ""
    assert "Start from the member's SQL rather than rewriting it for style" in system
    assert "`keep: true`" in system
    assert job(roles)["unchanged"] == 2


def test_the_scopes_pick_their_kpis_with_no_cap(roles, model, warehouse, fake_llm):
    unlinked = created(roles, name="Unlinked")
    marked = created(roles, name="Marked")
    test_kpi_links.put_mark(roles, marked, "None")
    no_sql = created(roles, name="No SQL")
    test_kpi_links.put_links(roles, no_sql, [warehouse["amount"]["id"]])
    full = created(roles, name="Full", formula_sql=AMOUNT_SQL)
    test_kpi_links.put_links(roles, full, [warehouse["amount"]["id"]])
    every = {"Unlinked", "Marked", "No SQL", "Full"}

    def asked(scope: str) -> set[str]:
        fake_llm.calls.clear()
        answer(fake_llm)
        answer(fake_llm)  # the fix round withdraws them
        got = start(roles, {"scope": scope})
        assert got.status_code == 202, got.text
        assert got.json()["scope"] == scope
        kpis = (fake_llm.calls[0].messages[-1].content or "").split("<data")[1]
        return {name for name in every if f": {name}" in kpis}

    assert asked("all") == every
    assert asked("unlinked") == {"Unlinked"}
    assert asked("without_sql") == {"No SQL"}
    refused = start(roles, {"scope": "everything"})
    assert refused.status_code == 422
    assert unlinked and full


def test_a_scoped_run_replaces_only_its_kpis_skipped_rows(roles, model, warehouse, fake_llm):
    linked = created(roles, name="Linked")
    test_kpi_links.put_links(roles, linked, [warehouse["amount"]["id"]])
    unlinked = created(roles, name="Unlinked")
    for _ in range(2):
        answer(fake_llm, {"kpi_id": linked["id"], "keep": True}, {"kpi_id": unlinked["id"]})
    start(roles, {"scope": "all"})
    assert {t for t, _ in skipped(roles)} == {"Linked", "Unlinked"}

    answer(
        fake_llm,
        {"kpi_id": unlinked["id"], "columns": [warehouse["rate"]["id"]], "formula_sql": RATE_SQL},
    )
    start(roles, {"scope": "unlinked"})

    assert [t for t, _ in skipped(roles)] == ["Linked"]


def test_a_rejected_suggestion_comes_back_on_the_next_run(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "amount", None)
    entry = {"columns": [warehouse["amount"]["id"]], "formula_sql": AMOUNT_SQL}
    run(roles, fake_llm, kpi, entry)
    path = f"{base(roles)}/kpi-link-suggestions/{kpi['id']}"
    assert roles.client("editor").delete(path).status_code == 204

    run(roles, fake_llm, kpi, entry)

    assert waiting(roles)["Total loans"]["formula_sql"] == AMOUNT_SQL


def test_accept_saves_links_and_sql_together_and_reject_discards_both(
    roles, model, warehouse, fake_llm
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    run(roles, fake_llm, kpi, {"columns": [warehouse["rate"]["id"]], "formula_sql": RATE_SQL})
    editor = roles.client("editor")
    path = f"{base(roles)}/kpi-link-suggestions/{kpi['id']}"
    shown = waiting(roles)["Total loans"]

    accepted = editor.post(f"{path}/accept", json={"version": shown["version"]})

    assert accepted.status_code == 204, accepted.text
    saved = editor.get(f"{kpis_path(roles)}/{kpi['id']}").json()
    assert saved["formula_sql"] == RATE_SQL and saved["version"] == shown["version"] + 1
    links = editor.get(f"{kpis_path(roles)}/{kpi['id']}/links").json()
    assert [i["column_name"] for i in links["items"]] == ["rate"]

    run(roles, fake_llm, kpi, {"columns": [warehouse["amount"]["id"]], "formula_sql": AMOUNT_SQL})
    assert editor.delete(path).status_code == 204
    kept = editor.get(f"{kpis_path(roles)}/{kpi['id']}").json()
    assert kept["formula_sql"] == RATE_SQL


def test_accepting_replaces_the_mark(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "mark", None)
    run(roles, fake_llm, kpi, {"columns": [warehouse["amount"]["id"]], "formula_sql": AMOUNT_SQL})
    shown = waiting(roles)["Total loans"]

    roles.client("editor").post(
        f"{base(roles)}/kpi-link-suggestions/{kpi['id']}/accept",
        json={"version": shown["version"]},
    )

    links = roles.client("editor").get(f"{kpis_path(roles)}/{kpi['id']}/links").json()
    assert links["not_computable"] is False
    assert [i["column_name"] for i in links["items"]] == ["amount"]


def test_edit_saves_links_and_sql_and_settles_the_suggestion(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    run(roles, fake_llm, kpi, {"columns": [warehouse["rate"]["id"]]})
    editor = roles.client("editor")
    links = f"{kpis_path(roles)}/{kpi['id']}/links"
    version = waiting(roles)["Total loans"]["version"]
    body = {"version": version, "dw_column_ids": [warehouse["rate"]["id"]]}

    refused = editor.put(links, json=body | {"formula_sql": "SELECT nope FROM nowhere"})
    saved = editor.put(links, json=body | {"formula_sql": RATE_SQL})

    assert refused.status_code == 422 and refused.json()["error"]["code"] == "invalid_kpi"
    assert saved.status_code == 200, saved.text
    assert editor.get(f"{kpis_path(roles)}/{kpi['id']}").json()["formula_sql"] == RATE_SQL
    assert waiting(roles) == {}
    # Leaving formula_sql out keeps it; null clears it.
    version = saved.json()["version"]
    kept = editor.put(links, json={"version": version, "dw_column_ids": [warehouse["rate"]["id"]]})
    assert kept.json()["version"] == version
    cleared = editor.put(
        links,
        json={"version": version, "dw_column_ids": [warehouse["rate"]["id"]], "formula_sql": None},
    )
    assert cleared.json()["version"] == version + 1
    assert editor.get(f"{kpis_path(roles)}/{kpi['id']}").json()["formula_sql"] is None


def test_a_suggestion_goes_out_of_date_when_the_kpi_s_sql_changes(
    roles, model, warehouse, fake_llm
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    entry = {"columns": [warehouse["amount"]["id"]], "formula_sql": OTHER_AMOUNT_SQL}
    run(roles, fake_llm, kpi, entry)
    editor = roles.client("editor")
    path = f"{kpis_path(roles)}/{kpi['id']}"
    version = waiting(roles)["Total loans"]["version"]

    described = editor.patch(path, json={"version": version, "definition": "Loans out"})
    assert waiting(roles)["Total loans"]["out_of_date"] is None  # not the SQL
    changed = editor.patch(
        path, json={"version": described.json()["version"], "formula_sql": RATE_SQL}
    )

    assert changed.status_code == 200, changed.text
    shown = waiting(roles)["Total loans"]
    assert shown["out_of_date"] == "The KPI's Formula SQL changed since this was suggested."
    refused = editor.post(
        f"{base(roles)}/kpi-link-suggestions/{kpi['id']}/accept",
        json={"version": shown["version"]},
    )
    assert refused.json()["error"]["code"] == "suggestion_stale"


def test_accept_all_leaves_the_ones_that_need_an_sql_fix(roles, model, warehouse, fake_llm):
    fix = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    fine = created(roles, name="Loan mix")
    answer(
        fake_llm,
        {"kpi_id": fix["id"], "columns": [warehouse["rate"]["id"]]},
        {"kpi_id": fine["id"], "columns": [warehouse["rate"]["id"]], "formula_sql": RATE_SQL},
    )
    start(roles, {"scope": "all"})

    done = roles.client("editor").post(f"{base(roles)}/kpi-link-suggestions/accept-all")

    assert done.json() == {"accepted": 1, "skipped": 0, "needs_sql_fix": 1}
    assert list(waiting(roles)) == ["Total loans"]


def test_parse_auto_link_reads_formula_sql_and_keep():
    kpi = str(uuid.uuid4())
    reply = {"answers": [{"kpi_id": kpi, "columns": [], "formula_sql": "SELECT 1", "keep": True}]}

    assert parse_auto_link(json.dumps(reply)) == reply["answers"]
    assert parse_auto_link(json.dumps({"answers": [{"kpi_id": kpi, "keep": "yes"}]})) is None


def test_the_migration_keeps_the_kpi_s_sql_on_older_suggestions(
    roles, model, warehouse, fake_llm, app
):
    kpi = kpi_with(roles, warehouse, "none", AMOUNT_SQL)
    run(roles, fake_llm, kpi, {"columns": [warehouse["amount"]["id"]]})
    migration = importlib.import_module(
        "dawam.migrations.versions.20261213_a3c7e9b2d518_auto_link_formula_sql"
    )
    with Session(app.state.engine) as db, db.begin():
        db.execute(sa.update(KpiLinkSuggestionRecord).values(kpi_formula_sql=None))
        db.execute(sa.text(migration.BACKFILL))

    assert waiting(roles)["Total loans"]["out_of_date"] is None


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) AS total FROM fact_loan WHERE amount > :min_amount",
        "SELECT SUM(amount) AS total FROM fact_loan WHERE amount > ?",
        "SELECT SUM(amount) AS total FROM fact_loan WHERE amount > $1",
    ],
    ids=["colon", "question-mark", "dollar"],
)
def test_sql_with_a_bind_parameter_goes_back_in_the_fix_rounds(
    roles, model, warehouse, fake_llm, sql
):
    kpi = kpi_with(roles, warehouse, "none", None)

    run(roles, fake_llm, kpi, {"columns": [warehouse["amount"]["id"]], "formula_sql": sql}, 2)

    assert len(fake_llm.calls) == 2
    assert "bind parameter" in (fake_llm.calls[1].messages[-1].content or "")
    [(_, reason)] = skipped(roles)
    assert reason.startswith(f"{AFTER_1}the Formula SQL was left out: it uses the bind parameter")
    assert waiting(roles)["Total loans"]["formula_sql"] is None


def test_a_bind_parameter_like_text_inside_a_string_is_fine(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "none", None)
    sql = "SELECT SUM(amount) AS total, ':x ? $1' AS note FROM fact_loan"

    run(roles, fake_llm, kpi, {"columns": [warehouse["amount"]["id"]], "formula_sql": sql})

    assert waiting(roles)["Total loans"]["formula_sql"] == sql


def test_a_missing_sql_can_be_drafted_in_a_fix_round(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "none", None)
    amount = warehouse["amount"]["id"]
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount]})
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": AMOUNT_SQL})

    start(roles, {"kpi_id": kpi["id"]})

    assert NO_SQL in (fake_llm.calls[1].messages[-1].content or "")
    assert waiting(roles)["Total loans"]["formula_sql"] == AMOUNT_SQL
    assert skipped(roles) == []


def test_a_waiting_links_suggestion_names_its_missing_sql_after_a_failed_fix_round(
    roles, model, warehouse, fake_llm
):
    kpi = kpi_with(roles, warehouse, "none", None)
    amount = warehouse["amount"]["id"]
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [amount], "formula_sql": READS_BOTH})
    for _ in range(2):
        answer(fake_llm, {"kpi_id": kpi["id"]})  # neither columns nor a note

    start(roles, {"kpi_id": kpi["id"]})

    assert [c["column_name"] for c in waiting(roles)["Total loans"]["columns"]] == ["amount"]
    assert skipped(roles) == [
        (
            "Total loans",
            "Formula SQL not drafted after 2 fix rounds: the answer has neither columns nor "
            "a note.",
        )
    ]


def test_the_prompt_asks_for_sql_that_runs_as_written():
    assert "An answer with columns always has `formula_sql`" in AUTO_LINK_PROMPT
    assert "a date key too, is a link" in AUTO_LINK_PROMPT
    assert "no bind parameters" in AUTO_LINK_PROMPT
    assert "groups by its date key instead of filtering on a" in AUTO_LINK_PROMPT


def test_links_without_sql_left_out_of_a_fix_round_still_get_a_skipped_row(
    roles, model, warehouse, fake_llm
):
    new = kpi_with(roles, warehouse, "none", None)
    linked = created(roles, name="Loan mix")
    test_kpi_links.put_links(roles, linked, [warehouse["amount"]["id"]])
    amount = warehouse["amount"]["id"]
    answer(
        fake_llm,
        {"kpi_id": new["id"], "columns": [amount]},
        {"kpi_id": linked["id"], "columns": [amount]},
    )
    answer(fake_llm)  # the fix round leaves both out

    start(roles, {"scope": "all"})

    assert len(fake_llm.calls) == 2
    assert sorted(skipped(roles)) == [
        ("Loan mix", NO_SQL),  # its links stay and nothing waits
        ("Total loans", f"{AFTER_1}the AI didn't answer this KPI."),
    ]
    assert waiting(roles)["Total loans"]["formula_sql"] is None


def _schema(platform: str) -> DwSchema:
    return DwSchema(platform, {"core": "core", "mart": "mart"}, ())


@pytest.mark.parametrize(
    ("platform", "sql", "found"),
    [
        ("postgresql", "SELECT a FROM t WHERE k >= :start_key", ":start_key"),
        ("postgresql", "SELECT a FROM t WHERE k = ?", "?"),
        ("sqlserver", "SELECT a FROM t WHERE k = @p", "@p"),
        ("postgresql", "SELECT a FROM t WHERE k = $1", "$1"),
        ("postgresql", "SELECT a::int FROM t", None),
        ("postgresql", "SELECT a FROM t WHERE at = '12:30'", None),
        ("postgresql", "SELECT $$a :b ? @c $1$$ AS x FROM t", None),
        ("sqlserver", "SELECT @@ROWCOUNT AS n FROM t", None),
        ("postgresql", "SELECT a FROM t WHERE d ? 'key'", None),
    ],
    ids=[
        "colon",
        "question-mark",
        "at",
        "dollar",
        "cast",
        "time-literal",
        "dollar-quoted",
        "system-variable",
        "json-operator",
    ],
)
def test_only_real_bind_parameters_are_flagged(platform, sql, found):
    flagged = _bind_parameter(_schema(platform), sql)

    assert (flagged is not None) == (found is not None), flagged


# -- a KPI's measures are never swapped for row counts (#714) ---------------------------------

COUNT_SQL = "SELECT COUNT(DISTINCT contact_id) AS n FROM dim_contact"
DROPS = "The suggestion drops every measure the KPI links."


def contact_id(roles: RoleClients) -> str:
    """A Core dimension's key column: a link that is no measure."""
    dim = test_kpi_links.table(roles, "dim_contact", "core")
    return test_kpi_links.column(roles, dim["id"], "contact_id", "attribute")["id"]


def test_links_without_a_measure_for_a_kpi_that_links_one_are_sent_back_then_skipped(
    roles, model, warehouse, fake_llm
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)

    run(roles, fake_llm, kpi, {"columns": [contact_id(roles)], "formula_sql": COUNT_SQL}, rounds=2)

    assert waiting(roles) == {}
    assert skipped(roles) == [("Total loans", DROPS)]
    assert "Fix round 1 of 2" in (fake_llm.calls[1].messages[-1].content or "")
    assert DROPS in (fake_llm.calls[1].messages[-1].content or "")
    kept = roles.client("editor").get(f"{kpis_path(roles)}/{kpi['id']}").json()
    assert kept["formula_sql"] == AMOUNT_SQL
    links = roles.client("editor").get(test_kpi_links.links_path(roles, kpi)).json()["items"]
    assert [c["column_name"] for c in links] == ["amount"]


def test_a_fix_round_can_bring_the_measure_back(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    answer(
        fake_llm,
        {"kpi_id": kpi["id"], "columns": [contact_id(roles)], "formula_sql": COUNT_SQL},
    )
    answer(
        fake_llm,
        {"kpi_id": kpi["id"], "columns": [warehouse["rate"]["id"]], "formula_sql": RATE_SQL},
    )

    start(roles, {"kpi_id": kpi["id"]})

    assert [c["column_name"] for c in waiting(roles)["Total loans"]["columns"]] == ["rate"]
    assert skipped(roles) == []


def test_a_kpi_with_no_measure_today_may_get_links_without_one(roles, model, warehouse, fake_llm):
    kpi = kpi_with(roles, warehouse, "none", None)
    dim = contact_id(roles)
    test_kpi_links.put_links(roles, kpi, [dim])

    run(roles, fake_llm, kpi, {"columns": [dim], "formula_sql": COUNT_SQL})

    assert waiting(roles)["Total loans"]["formula_sql"] == COUNT_SQL
    assert skipped(roles) == []


def test_the_prompt_prefers_existing_measures_over_row_counts():
    prompt = " ".join(AUTO_LINK_PROMPT.split())
    assert "Prefer a measure that already holds the number, a Mart measure first" in prompt
    assert "Count rows only when no measure holds the number" in AUTO_LINK_PROMPT


def test_a_fix_round_that_drops_the_measure_keeps_the_earlier_suggestion_and_counts_once(
    roles, model, warehouse, fake_llm
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)
    rate = warehouse["rate"]["id"]
    drop = {"kpi_id": kpi["id"], "columns": [contact_id(roles)], "formula_sql": COUNT_SQL}
    # Round 0: a measure but no SQL (stored, sent back); the fix rounds drop the measure.
    answer(fake_llm, {"kpi_id": kpi["id"], "columns": [rate]})
    answer(fake_llm, drop)
    answer(fake_llm, drop)

    start(roles, {"kpi_id": kpi["id"]})

    assert [c["column_name"] for c in waiting(roles)["Total loans"]["columns"]] == ["rate"]
    assert skipped(roles) == [
        (
            "Total loans",
            "Formula SQL not drafted after 2 fix rounds: "
            "the answer dropped every measure the KPI links.",
        )
    ]
    assert (job(roles)["linked"], job(roles)["skipped"]) == (0, 1)  # counted once, as skipped


@pytest.mark.parametrize("entry", [{"keep": True}, {"cannot_compute": "Needs write-offs"}])
def test_keep_and_can_t_compute_answers_are_not_checked_for_measures(
    roles, model, warehouse, fake_llm, entry
):
    kpi = kpi_with(roles, warehouse, "amount", AMOUNT_SQL)

    run(roles, fake_llm, kpi, entry)

    assert waiting(roles) == {} and skipped(roles) == []
    assert job(roles)["unchanged"] == 1
