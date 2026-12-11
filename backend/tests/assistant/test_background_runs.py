"""Answers run in the background (ADR 0015): sending returns at once, the answer keeps going
with no page open, and the stream replays and follows it from anywhere. Stop, Delete,
interrupted runs, Retry and each conversation's ``activity`` in the list.

The scripted fake provider answers; ``Gated`` holds a chosen model call until the test lets
it go, so a test can act while an answer is running.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import redis
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from dawam.modules.assistant import ASSISTANT_JOB, close_lost_runs
from dawam.modules.assistant.tables import (
    MessageFileRecord,
    MessageRecord,
    RunRecord,
    RunToolResultRecord,
)
from dawam.modules.files import FileService
from dawam.modules.jobs.tables import JobRecord
from dawam.modules.llm import FakeAdapter, LlmError, Reply
from dawam.modules.llm.gateway import AUTH
from dawam.platform.csrf import CSRF_HEADER
from dawam.platform.errors import ApiError
from tests.assistant.test_chat import (  # noqa: F401 (model and settings are fixtures)
    add_kpi,
    ask,
    base,
    conversation,
    done,
    model,
    settings,
    stream,
    text_of,
    tool,
)
from tests.helpers import csrf_token, sign_in
from tests.roles import PASSWORD, RoleClients

WAIT = 10.0
pytestmark = pytest.mark.usefixtures("model")  # every test has an assigned agent model


class Gated(FakeAdapter):
    """Holds its ``at``-th model call (counting from 1) until ``release``; ``reached`` is set
    once a call is held."""

    def __init__(self, at: int = 1) -> None:
        super().__init__()
        self._at = at
        self.reached = threading.Event()
        self.gate = threading.Event()

    def chat(self, name, messages, tools, stream, json_schema, reasoning=None) -> Iterator[Any]:
        number = sum(1 for c in self.calls if c.kind == "chat") + 1
        if number >= self._at and not self.gate.is_set():
            self.reached.set()
            assert self.gate.wait(WAIT), "the test never released the model call"
        yield from super().chat(name, messages, tools, stream, json_schema, reasoning)

    def release(self) -> None:
        self.gate.set()


def gated(services, *replies: Reply | LlmError, at: int = 1) -> Gated:
    adapter = Gated(at)
    adapter.script(*replies)
    services.llm_adapters = lambda kind, config: adapter
    return adapter


def send(client: TestClient, roles: RoleClients, cid: str, content: str = "hi") -> dict:
    response = client.post(f"{base(roles)}/conversations/{cid}/messages", json={"content": content})
    assert response.status_code == 202, response.text
    return response.json()


def finish(app: FastAPI) -> None:
    assert app.state.assistant_runner.wait(WAIT), "an answer is still running"


def run_row(app: FastAPI, run_id: str) -> RunRecord:
    with Session(app.state.engine) as db:
        run = db.get(RunRecord, uuid.UUID(run_id))
        assert run is not None
        return run


def activity(client: TestClient, roles: RoleClients) -> dict[str, str | None]:
    items = client.get(f"{base(roles)}/conversations").json()["items"]
    return {c["id"]: c["activity"] for c in items}


@contextmanager
def second_tab(app: FastAPI, roles: RoleClients) -> Iterator[TestClient]:
    """Another browser session of the owner: a reload, or a second tab."""
    with TestClient(app) as client:
        assert sign_in(client, roles.user("owner").email, PASSWORD).status_code == 200
        client.headers[CSRF_HEADER] = csrf_token(client)
        yield client


# -- running with no page open -------------------------------------------------------------


def test_sending_returns_at_once_and_the_answer_finishes_with_no_client_connected(
    roles, fake_llm, app
):
    fake_llm.script(Reply(text="Saved without a reader"))
    owner = roles.client("owner")
    cid = conversation(owner, roles)

    sent = send(owner, roles, cid, "Anyone there?")
    finish(app)  # nobody reads the stream

    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert [m["content"] for m in detail["messages"]] == ["Anyone there?", "Saved without a reader"]
    assert detail["messages"][0]["run"]["id"] == sent["run_id"]
    assert detail["messages"][0]["run"]["status"] == "completed"


def test_the_stream_replays_what_was_written_then_follows_live(roles, services, app):
    adapter = gated(
        services,
        Reply(text="Looking", tool_calls=(tool("list_kpis"),)),
        Reply(text="and found it"),
        at=2,
    )
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    sent = send(owner, roles, cid)
    assert adapter.reached.wait(WAIT)  # "Looking" and the tool call are already out

    threading.Timer(0.3, adapter.release).start()  # the rest comes while the stream is open
    with second_tab(app, roles) as reloaded:
        events = stream(reloaded, roles, cid)

    names = [name for name, _ in events]
    assert names[0] == "started" and names[-1] == "done"
    assert "step" in names and "tool" in names
    assert names.index("step") < names.index("tool")
    assert text_of(events) == "Lookingand found it"  # both steps' text, nothing lost
    assert all(data["run_id"] == sent["run_id"] for _, data in events)
    [(_, step)] = [e for e in events if e[0] == "step"]
    assert step["name"] == "list_kpis"
    assert done(events)["run"]["status"] == "completed"


def test_a_finished_answer_whose_events_expired_streams_its_saved_done(roles, fake_llm, app):
    fake_llm.script(Reply(text="Done long ago"))
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    sent = send(owner, roles, cid)
    finish(app)
    app.state.assistant_live.forget(uuid.UUID(cid))  # its events expired

    events = stream(owner, roles, cid)

    assert [name for name, _ in events] == ["done"]
    final = done(events)
    assert final["run_id"] == sent["run_id"] and final["run"]["status"] == "completed"
    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert final["message_id"] == detail["messages"][1]["id"]
    assert final["model"] == "assistant-model"


def test_a_conversation_with_no_answer_streams_nothing(roles):
    owner = roles.client("owner")

    assert stream(owner, roles, conversation(owner, roles)) == []


def test_two_conversations_answer_at_once(roles, services, app):
    adapter = gated(services, Reply(text="first"), Reply(text="second"))
    owner = roles.client("owner")
    one, two = conversation(owner, roles), conversation(owner, roles)
    send(owner, roles, one)
    send(owner, roles, two)

    assert adapter.reached.wait(WAIT)
    assert activity(owner, roles) == {one: "answering", two: "answering"}
    adapter.release()
    finish(app)

    assert {text_of(stream(owner, roles, c)) for c in (one, two)} == {"first", "second"}
    assert activity(owner, roles) == {one: None, two: None}


# -- stop and delete -----------------------------------------------------------------------


def test_stop_works_from_another_session_after_a_reload(roles, services, app):
    kpi = add_kpi(roles)
    adapter = gated(
        services,
        Reply(text="Looking", tool_calls=(tool("get_object", kind="kpi", id=kpi),)),
        Reply(text="this answer is never written"),
        at=2,
    )
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    send(owner, roles, cid, "Dig into it")
    assert adapter.reached.wait(WAIT)

    with second_tab(app, roles) as reloaded:
        assert reloaded.post(f"{base(roles)}/conversations/{cid}/stop").status_code == 204
        adapter.release()
        events = stream(reloaded, roles, cid)

    assert done(events)["run"]["status"] == "cancelled"
    assert text_of(events) == "Looking"
    saved = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert [m["content"] for m in saved["messages"]] == ["Dig into it", "Looking"]
    retried = owner.post(f"{base(roles)}/conversations/{cid}/retry")
    assert retried.status_code == 409 and retried.json()["error"]["code"] == "nothing_to_retry"


def test_deleting_an_answering_conversation_stops_its_answer_quietly(roles, services, app):
    adapter = gated(
        services,
        Reply(text="Listing", tool_calls=(tool("list_kpis"),)),
        Reply(text="never saved"),
        at=2,
    )
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    sent = send(owner, roles, cid)
    assert adapter.reached.wait(WAIT)

    assert owner.delete(f"{base(roles)}/conversations/{cid}").status_code == 204
    adapter.release()
    finish(app)

    run = run_row(app, sent["run_id"])
    assert run.status == "cancelled" and run.answer_message_id is None
    with Session(app.state.engine) as db:
        assert db.scalar(sa.select(sa.func.count()).select_from(RunToolResultRecord)) == 0
        contents = db.scalars(
            sa.select(MessageRecord.content).where(MessageRecord.conversation_id == uuid.UUID(cid))
        ).all()
    assert contents == ["hi"]
    assert owner.get(f"{base(roles)}/conversations/{cid}/stream").status_code == 404


# -- interrupted -----------------------------------------------------------------------------


def lost_run(app: FastAPI, cid: str, partial: str, *, stopping: bool = False) -> uuid.UUID:
    """A run left ``running`` by a process that died: no heartbeat, some text streamed;
    ``stopping`` when Stop had been asked for."""
    conversation_id = uuid.UUID(cid)
    message_id, run_id = uuid.uuid4(), uuid.uuid4()
    now = app.state.services.clock()
    with Session(app.state.engine) as db, db.begin():
        db.add(
            MessageRecord(
                id=message_id,
                conversation_id=conversation_id,
                position=1,
                role="user",
                content="A long question",
                page_context={"type": "kpi", "id": None, "label": "Net Revenue"},
                created_at=now,
            )
        )
        db.flush()
        db.add(
            RunRecord(
                id=run_id,
                conversation_id=conversation_id,
                user_message_id=message_id,
                status="running",
                cancel_requested=stopping,
                tool_calls=[],
                input_tokens=0,
                output_tokens=0,
                duration_ms=0,
                started_at=now,
            )
        )
    live = app.state.assistant_live
    live.forget(conversation_id)
    live.publish(conversation_id, "text", {"run_id": str(run_id), "text": partial})
    return run_id


def test_a_running_answer_whose_heartbeat_is_gone_is_closed_as_interrupted(roles, fake_llm, app):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    run_id = lost_run(app, cid, "Half an ans")

    assert activity(owner, roles) == {cid: None}  # reading closed it
    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    run = detail["messages"][0]["run"]
    assert (run["id"], run["status"], run["error_code"]) == (str(run_id), "failed", "interrupted")
    assert run["error_message"] == "The answer was interrupted; ask again."
    assert detail["messages"][1]["content"] == "Half an ans"  # the text so far is kept

    fake_llm.script(Reply(text="ok"))  # never stuck on run_in_progress
    assert done(ask(owner, roles, cid, "Again"))["run"]["status"] == "completed"


def test_lost_runs_are_closed_at_startup_and_a_live_one_is_left_alone(roles, app):
    owner = roles.client("owner")
    lost, alive = conversation(owner, roles), conversation(owner, roles)
    lost_id = lost_run(app, lost, "")
    alive_id = lost_run(app, alive, "")
    app.state.assistant_live.beat(alive_id)

    close_lost_runs(app.state.engine, app.state.assistant_live, app.state.services.clock)

    assert run_row(app, str(lost_id)).status == "failed"
    assert run_row(app, str(lost_id)).answer_message_id is None  # nothing had been written
    assert run_row(app, str(alive_id)).status == "running"


def test_a_lost_run_that_was_being_stopped_is_closed_as_stopped_with_no_retry(roles, app):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    run_id = lost_run(app, cid, "Half", stopping=True)

    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()

    run = detail["messages"][0]["run"]
    assert (run["id"], run["status"], run["error_code"]) == (str(run_id), "cancelled", None)
    assert detail["messages"][1]["content"] == "Half"
    retried = owner.post(f"{base(roles)}/conversations/{cid}/retry")
    assert retried.status_code == 409 and retried.json()["error"]["code"] == "nothing_to_retry"


def test_reads_keep_working_while_redis_is_down(roles, app, monkeypatch):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    run_id = lost_run(app, cid, "Half")

    def down(*_: object) -> set[uuid.UUID]:
        raise redis.ConnectionError("Redis is down")

    monkeypatch.setattr(app.state.assistant_live, "alive", down)

    assert owner.get(f"{base(roles)}/conversations").status_code == 200
    assert owner.get(f"{base(roles)}/conversations/{cid}").status_code == 200
    assert run_row(app, str(run_id)).status == "running"  # the check waits for Redis


# -- retry -------------------------------------------------------------------------------------

FAILURE = [LlmError(AUTH, "bad key")]


def test_retry_replaces_the_failed_answer_and_asks_the_same_question_once(roles, fake_llm, app):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    fake_llm.script(*FAILURE)
    failed = done(
        ask(owner, roles, cid, "Explain it", context={"type": "kpi", "label": "Net Revenue"})
    )
    assert failed["run"]["status"] == "failed"
    fake_llm.calls.clear()
    fake_llm.script(Reply(text="Here it is"))

    retried = owner.post(f"{base(roles)}/conversations/{cid}/retry")

    assert retried.status_code == 202, retried.text
    final = done(stream(owner, roles, cid))
    assert final["run"]["status"] == "completed" and final["run_id"] == retried.json()["run_id"]
    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert [m["content"] for m in detail["messages"]] == ["Explain it", "Here it is"]
    assert detail["messages"][0]["run"]["id"] == retried.json()["run_id"]
    [call] = [c for c in fake_llm.calls if c.kind == "chat"]
    asked = [m.content for m in call.messages if m.role == "user"]
    assert asked == ["Explain it"]
    assert "Net Revenue" in (call.messages[0].content or "")  # the same page as before


def test_retry_replaces_an_interrupted_answer_with_its_partial_text(roles, fake_llm, app):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    lost_run(app, cid, "Half")
    fake_llm.script(Reply(text="Whole"))

    assert owner.post(f"{base(roles)}/conversations/{cid}/retry").status_code == 202
    done(stream(owner, roles, cid))

    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert [m["content"] for m in detail["messages"]] == ["A long question", "Whole"]


def test_a_retry_that_cannot_start_leaves_the_failed_answer_as_it_was(
    roles, fake_llm, app, monkeypatch
):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    fake_llm.script(*FAILURE)
    failed = done(ask(owner, roles, cid, "Hi"))
    with Session(app.state.engine) as db, db.begin():
        question = db.scalars(
            sa.select(MessageRecord.id).where(MessageRecord.conversation_id == uuid.UUID(cid))
        ).one()
        db.add(
            MessageFileRecord(
                message_id=question,
                file_id=uuid.uuid4(),
                file_name="notes.md",
                source_kind="data_warehouse",
                source_id=uuid.uuid4(),
                source_name="Data Warehouse",
            )
        )

    def broken(*_: object, **__: object) -> list[object]:
        raise ApiError(503, "storage_unavailable", "The file store cannot be reached.")

    monkeypatch.setattr(FileService, "mentioned", broken)

    assert owner.post(f"{base(roles)}/conversations/{cid}/retry").status_code == 503
    detail = owner.get(f"{base(roles)}/conversations/{cid}").json()
    assert detail["messages"][0]["run"]["id"] == failed["run_id"]
    assert detail["messages"][0]["run"]["status"] == "failed"


def test_retry_is_refused_after_a_completed_answer_or_with_none(roles, fake_llm):
    owner = roles.client("owner")
    cid = conversation(owner, roles)
    url = f"{base(roles)}/conversations/{cid}/retry"
    assert owner.post(url).json()["error"]["code"] == "nothing_to_retry"
    fake_llm.script(Reply(text="Fine"))
    ask(owner, roles, cid, "Hi")

    refused = owner.post(url)

    assert refused.status_code == 409 and refused.json()["error"]["code"] == "nothing_to_retry"


def test_only_a_member_who_may_post_retries(roles, fake_llm):
    owner, viewer = roles.client("owner"), roles.client("viewer")
    cid = conversation(owner, roles)
    owner.patch(f"{base(roles)}/conversations/{cid}", json={"shared_with_workspace": True})
    fake_llm.script(*FAILURE)
    ask(owner, roles, cid, "Hi")

    refused = viewer.post(f"{base(roles)}/conversations/{cid}/retry")

    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "read_only_conversation"


# -- activity ----------------------------------------------------------------------------------


def test_a_conversation_whose_job_waits_for_the_member_needs_a_reply(roles, app):
    owner = roles.client("owner")
    waiting, other = conversation(owner, roles), conversation(owner, roles)
    now = app.state.services.clock()
    with Session(app.state.engine) as db, db.begin():
        for status, cid in (("paused", waiting), ("succeeded", other)):
            db.add(
                JobRecord(
                    workspace_id=roles.workspace_id,
                    type=ASSISTANT_JOB,
                    title="A task",
                    params={"conversation_id": cid, "workspace_id": str(roles.workspace_id)},
                    status=status,
                    progress=0,
                    log="",
                    created_at=now,
                )
            )

    assert activity(owner, roles) == {waiting: "needs_reply", other: None}
