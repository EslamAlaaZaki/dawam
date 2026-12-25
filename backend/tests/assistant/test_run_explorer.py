"""The admin run explorer through the HTTP API (ticket 27.2)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from decimal import Decimal

from sqlalchemy.orm import Session

from dawam.modules.assistant.tables import MessageRecord, RunRecord
from dawam.modules.llm import Reply, Usage
from dawam.platform.pagination import encode_cursor
from tests.llm.test_roles_budgets import BASE, register

from .test_chat import (  # noqa: F401  (model: fixture)
    add_kpi,
    ask,
    base,
    conversation,
    done,
    model,
    tool,
)
from .test_feedback import rate

RUNS = "/api/v1/admin/assistant/runs"
SECRET = "jane.doe@example.com"


def run_one(roles, fake_llm, question="What is Net Revenue?"):
    add_kpi(roles)
    fake_llm.script(
        Reply(tool_calls=[tool("list_kpis")], usage=Usage(10, 2)),
        Reply(text="It is Net Revenue.", usage=Usage(20, 8)),
    )
    owner = roles.client("owner")
    cid = conversation(owner, roles, title="Explore")
    owner.patch(f"{base(roles)}/conversations/{cid}", json={"shared_with_workspace": True})
    run = done(ask(owner, roles, cid, question))["run"]
    return cid, run


def test_only_admins_can_open_the_explorer(roles, model, fake_llm):  # noqa: F811
    _, run = run_one(roles, fake_llm)
    for who in ("owner", "editor", "viewer"):
        client = roles.client(who)
        assert client.get(RUNS).status_code == 403
        assert client.get(f"{RUNS}/{run['id']}").status_code == 403
    assert roles.client("anonymous").get(RUNS).status_code in (401, 403)
    assert roles.client("admin").get(RUNS).status_code == 200


def test_the_timeline_matches_the_stored_steps(roles, model, fake_llm):  # noqa: F811
    _, run = run_one(roles, fake_llm)
    admin = roles.client("admin")

    detail = admin.get(f"{RUNS}/{run['id']}").json()

    timeline = detail["timeline"]
    assert [(s["kind"], s["name"]) for s in timeline] == [
        ("model", "assistant-model"),
        ("tool", "list_kpis"),
    ]
    assert [s["status"] for s in timeline[1:]] == [c["status"] for c in run["tool_calls"]]
    assert timeline[1]["duration_ms"] == run["tool_calls"][0]["duration_ms"]
    assert (timeline[0]["input_tokens"], timeline[0]["output_tokens"]) == (
        run["input_tokens"],
        run["output_tokens"],
    )
    assert detail["run"]["prompt_version"]
    assert detail["run"]["tool_call_count"] == 1
    assert detail["run"]["member_email"] == roles.user("owner").email


def test_prompts_are_shown_redacted(roles, model, fake_llm):  # noqa: F811
    _, run = run_one(roles, fake_llm, question=f"Mail the result to {SECRET} please")
    admin = roles.client("admin")

    detail = admin.get(f"{RUNS}/{run['id']}").json()

    assert detail["timeline"][0]["prompt"].startswith("Mail the result to")
    assert SECRET not in detail["timeline"][0]["prompt"]
    assert SECRET not in admin.get(RUNS).text


def test_cost_comes_from_the_model_price_and_is_unknown_without_one(
    roles,
    model,  # noqa: F811
    fake_llm,
    admin_client,
):
    _, run = run_one(roles, fake_llm)
    admin = roles.client("admin")
    assert admin.get(f"{RUNS}/{run['id']}").json()["run"]["cost"] is None

    priced = admin_client.put(
        f"{BASE}/prices",
        json={
            "model_name": model["name"],
            "currency": "USD",
            "input_per_million": "3",
            "output_per_million": "15",
            "cached_input_per_million": "0.3",
        },
    )
    assert priced.status_code == 200, priced.text

    cost = admin.get(f"{RUNS}/{run['id']}").json()["run"]["cost"]
    assert cost["currency"] == "USD"
    expected = (Decimal(30) * 3 + Decimal(10) * 15) / 1_000_000
    assert Decimal(cost["amount"]) == expected


def test_feedback_and_filters(roles, model, fake_llm):  # noqa: F811
    cid, run = run_one(roles, fake_llm)
    assert rate(
        roles.client("owner"), roles, cid, run["id"], rating="down", comment="Nope"
    ).is_success
    assert rate(roles.client("viewer"), roles, cid, run["id"], rating="up").is_success
    admin = roles.client("admin")

    detail = admin.get(f"{RUNS}/{run['id']}").json()
    assert {f["member_email"]: f["rating"] for f in detail["feedback"]} == {
        roles.user("owner").email: "down",
        roles.user("viewer").email: "up",
    }
    assert (detail["run"]["thumbs_up"], detail["run"]["thumbs_down"]) == (1, 1)

    def ids(**params):
        response = admin.get(RUNS, params=params)
        assert response.status_code == 200, response.text
        return [r["id"] for r in response.json()["items"]]

    assert ids() == [run["id"]]
    assert ids(workspace_id=roles.workspace_id) == [run["id"]]
    assert ids(workspace_id=str(uuid.uuid4())) == []
    assert ids(member_id=roles.user("owner").id) == [run["id"]]
    assert ids(member_id=roles.user("viewer").id) == []
    assert ids(status="completed") == [run["id"]]
    assert ids(status="failed") == []
    assert ids(started_from="2999-01-01T00:00:00Z") == []
    assert ids(started_to="2999-01-01T00:00:00Z") == [run["id"]]
    assert admin.get(RUNS, params={"status": "bogus"}).status_code == 422
    assert admin.get(f"{RUNS}/{uuid.uuid4()}").status_code == 404


def test_run_pages_and_totals(app, roles, model, fake_llm, admin_client):  # noqa: F811
    cid, run = run_one(roles, fake_llm)
    assert rate(roles.client("owner"), roles, cid, run["id"], rating="up").is_success
    euro_model = register(admin_client, "euro-model", tested=False)
    for name, currency in [(model["name"], "USD"), (euro_model["name"], "EUR")]:
        assert admin_client.put(
            f"{BASE}/prices",
            json={
                "model_name": name,
                "currency": currency,
                "input_per_million": "3",
                "output_per_million": "15",
                "cached_input_per_million": "0.3",
            },
        ).is_success

    running, failed, newest = (uuid.UUID(int=i) for i in (1, 2, 3))
    run_id = uuid.UUID(run["id"])
    with Session(app.state.engine) as db, db.begin():
        template = db.get(RunRecord, run_id)
        template.duration_ms = 12
        answer_id = uuid.uuid4()
        at = template.started_at
        db.add(
            MessageRecord(
                id=answer_id,
                conversation_id=template.conversation_id,
                position=3,
                role="assistant",
                model_id=uuid.UUID(euro_model["id"]),
                content="An answer",
                created_at=at,
            )
        )
        db.flush()
        common = dict(
            conversation_id=template.conversation_id,
            user_message_id=template.user_message_id,
            cancel_requested=False,
            tool_calls=[],
            input_tokens=30,
            output_tokens=10,
        )
        db.add_all(
            [
                RunRecord(id=running, status="running", duration_ms=999, started_at=at, **common),
                RunRecord(
                    id=failed,
                    status="failed",
                    duration_ms=13,
                    started_at=at,
                    finished_at=at,
                    answer_message_id=answer_id,
                    **common,
                ),
            ]
        )

    # a client starts the app, which closes the running runs without a heartbeat
    app.state.assistant_live.beat(running)
    admin = roles.client("admin")

    def page(**params):
        response = admin.get(RUNS, params={"limit": 1, **params})
        assert response.status_code == 200, response.text
        return response.json()

    first = page()
    with Session(app.state.engine) as db, db.begin():
        db.add(
            RunRecord(
                id=newest,
                status="running",
                duration_ms=0,
                started_at=at + timedelta(seconds=1),
                **common,
            )
        )
    second = page(cursor=first["next_cursor"])
    third = page(cursor=second["next_cursor"])
    assert third["next_cursor"] is None
    assert second["totals"] is None and third["totals"] is None
    rows = [result["items"][0] for result in (first, second, third)]
    assert [r["id"] for r in rows] == [str(running), str(failed), str(run_id)]
    assert rows[0]["cost"] is None
    assert first["totals"] == {
        "runs": len(rows),
        "incomplete": 1,
        "average_duration_ms": 13,
        "cost": None,
        "mixed_currencies": True,
        "thumbs_up": sum(r["thumbs_up"] for r in rows),
        "thumbs_down": 0,
    }
    assert page()["items"][0]["id"] == str(newest)
    filtered = page(status="completed", workspace_id=roles.workspace_id)
    assert filtered["next_cursor"] is None
    assert filtered["totals"] == {
        "runs": 1,
        "incomplete": 0,
        "average_duration_ms": 12,
        "cost": rows[-1]["cost"],
        "mixed_currencies": False,
        "thumbs_up": 1,
        "thumbs_down": 0,
    }
    unpriced = page(status="running")["totals"]
    assert unpriced["cost"] is None and unpriced["average_duration_ms"] is None
    assert not unpriced["mixed_currencies"]


def test_invalid_run_cursor(roles):
    admin = roles.client("admin")
    for cursor in ("bogus", encode_cursor("not a date", str(uuid.uuid4()))):
        response = admin.get(RUNS, params={"cursor": cursor})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_cursor"
