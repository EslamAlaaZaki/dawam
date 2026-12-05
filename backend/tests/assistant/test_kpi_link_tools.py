"""The assistant's KPI tools: list_kpis (spec §6.13). The model is the scripted fake provider."""

from __future__ import annotations

from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.kpis import test_kpi_links
from tests.kpis.test_kpis import a_system, created
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)
warehouse = test_kpi_links.model  # a Data Warehouse with Core and Mart tables (a fixture)


def test_list_kpis_answers_the_filter_questions_in_one_call(
    roles: RoleClients, model, warehouse, fake_llm
):
    system = a_system(roles)
    plain = created(roles, name="Loan count", definition="How many loans", source_system_id=system)
    done = created(roles, name="Total loans", formula_sql="SELECT SUM(amount) FROM fact_loan")
    assert test_kpi_links.put_links(roles, done, [warehouse["amount"]["id"]]).status_code == 200

    status, seen = use(roles, fake_llm, "list_kpis", has_formula_sql=False)
    assert status == "ok"
    body = payload(seen)
    assert [k["id"] for k in body["kpis"]] == [plain["id"]] and body["total"] == 1
    row = body["kpis"][0]
    assert row["scope"] == "Core" and row["has_formula_sql"] is False
    assert row["open"] == {"tool": "get_object", "id": plain["id"]}

    body = payload(use(roles, fake_llm, "list_kpis", system_id=system)[1])
    assert [k["id"] for k in body["kpis"]] == [plain["id"]]

    body = payload(use(roles, fake_llm, "list_kpis", cross_system=True, has_links=True)[1])
    [row] = body["kpis"]
    assert row["id"] == done["id"] and row["scope"] == "cross-system"
    assert row["linked_columns"] == [
        {"id": warehouse["amount"]["id"], "column": "fact_loan.amount"}
    ]

    body = payload(use(roles, fake_llm, "list_kpis", name_contains="LOAN")[1])
    assert body["total"] == 2 and "next_cursor" not in body


def test_list_kpis_hides_suggested_kpis_from_a_viewer(roles: RoleClients, model, fake_llm):
    status, _ = use(roles, fake_llm, "list_kpis", review_state="suggested")
    assert status == "refused"


def test_list_kpis_gives_each_kpi_its_own_links_when_they_share_a_column(
    roles: RoleClients, model, warehouse, fake_llm
):
    amount, rate = warehouse["amount"]["id"], warehouse["rate"]["id"]
    total = created(roles, name="Total loans")
    mix = created(roles, name="Loan mix")
    created(roles, name="Unlinked")
    assert test_kpi_links.put_links(roles, total, [amount]).status_code == 200
    assert test_kpi_links.put_links(roles, mix, [rate, amount]).status_code == 200

    body = payload(use(roles, fake_llm, "list_kpis")[1])

    links = {k["name"]: [c["column"] for c in k["linked_columns"]] for k in body["kpis"]}
    assert links == {
        "Loan mix": ["fact_loan.amount", "fact_loan.rate"],
        "Total loans": ["fact_loan.amount"],
        "Unlinked": [],
    }
