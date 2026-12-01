"""The assistant's get_activity tool: the Workspace activity log, read-only."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from dawam.modules.activity import record_activity
from tests.assistant import test_chat
from tests.assistant.test_source_tools import payload, use
from tests.roles import RoleClients

model = test_chat.model  # the assistant's model (a fixture)

NOW = datetime(2031, 3, 10, 12, 0, tzinfo=UTC)


def record(roles: RoleClients, role: str, verb: str, kind: str, label: str, *, days=0, **more):
    state = roles.app.state
    with Session(state.engine) as db:
        record_activity(
            db,
            workspace_id=roles.workspace_id,
            actor_id=roles.user(role).id,
            verb=verb,
            object_type=kind,
            object_label=label,
            at=NOW - timedelta(days=days),
            **more,
        )
        db.commit()


def seed(roles: RoleClients) -> uuid.UUID:
    kpi = uuid.uuid4()
    record(
        roles,
        "editor",
        "kpi.updated",
        "kpi",
        "Revenue",
        object_id=kpi,
        days=0,
        details={"note": "mail jane.doe@example.com", "long": "x" * 900},
    )
    record(roles, "owner", "file.uploaded", "file", "spec.pdf", object_id="f-1", days=1)
    record(roles, "editor", "kpi.created", "kpi", "Margin", object_id=uuid.uuid4(), days=1)
    return kpi


def test_rows_are_newest_first_with_names_open_hint_and_redacted_cut_details(
    roles: RoleClients, model, fake_llm
):
    kpi = seed(roles)

    status, seen = use(
        roles, fake_llm, "get_activity", object_type="kpi", since="2031-03-01T00:00:00"
    )

    assert status == "ok"
    first, second = payload(seen)["events"]
    assert (
        first["verb"] == "kpi.updated" and first["by"] == "Editor" and first["object"] == "Revenue"
    )
    assert first["at"].startswith("2031-03-10 12:00") and second["verb"] == "kpi.created"
    assert first["open"] == {"tool": "get_object", "id": str(kpi)}
    assert "jane.doe@example.com" not in first["detail"] and len(first["detail"]) <= 200
    [file_row] = payload(use(roles, fake_llm, "get_activity", object_type="file")[1])["events"]
    assert "open" not in file_row and file_row["by"] == "Owner"


def test_filters_by_actor_name_verb_object_and_time(roles: RoleClients, model, fake_llm):
    kpi = seed(roles)

    def verbs(**args):
        events = payload(use(roles, fake_llm, "get_activity", **args)[1])["events"]
        return [e["verb"] for e in events if e["verb"] != "workspace.created"]

    assert verbs(actor="edit", object_type="kpi") == ["kpi.updated", "kpi.created"]
    assert verbs(actor=str(roles.user("owner").id), object_type="file") == ["file.uploaded"]
    assert verbs(verb="kpi.created") == ["kpi.created"]
    assert verbs(object_id=str(kpi)) == ["kpi.updated"]
    assert verbs(since="2031-03-10T00:00:00", object_type="kpi") == ["kpi.updated"]
    assert verbs(until="2031-03-09T12:00:00", object_type="kpi") == ["kpi.created"]
    nobody = payload(use(roles, fake_llm, "get_activity", actor="zzz")[1])
    assert nobody["events"] == [] and "zzz" in nobody["note"]


def test_pages_of_fifty_with_a_cursor(roles: RoleClients, model, fake_llm):
    for n in range(55):
        record(roles, "editor", "kpi.updated", "kpi", f"K{n}", days=0)

    first = payload(use(roles, fake_llm, "get_activity", verb="kpi.updated")[1])
    assert len(first["events"]) == 50 and first["next_cursor"]
    rest = payload(
        use(roles, fake_llm, "get_activity", verb="kpi.updated", cursor=first["next_cursor"])[1]
    )
    assert len(rest["events"]) == 5 and "next_cursor" not in rest


def test_group_by_counts_per_day_actor_and_object_type(roles: RoleClients, model, fake_llm):
    seed(roles)

    def groups(**args):
        return payload(use(roles, fake_llm, "get_activity", group_by=args.pop("by"), **args)[1])

    by_day = groups(by="day", verb="kpi.updated")
    assert by_day["groups"] == [{"day": "2031-03-10", "count": 1}] and by_day["total"] == 1
    days = groups(by="day", object_type="kpi")["groups"]
    assert days == [{"day": "2031-03-10", "count": 1}, {"day": "2031-03-09", "count": 1}]
    actors = groups(by="actor", object_type="kpi")["groups"]
    assert actors == [{"actor": "Editor", "id": str(roles.user("editor").id), "count": 2}]
    kinds = {g["object_type"]: g["count"] for g in groups(by="object_type")["groups"]}
    assert kinds["kpi"] == 2 and kinds["file"] == 1


def test_a_viewer_reads_it_and_kpi_jobs_are_not_offered_it():
    from dawam.modules.assistant.kpi_suggestions import DW_LOOKUPS, LOOKUPS

    assert "get_activity" not in LOOKUPS | DW_LOOKUPS


def test_a_viewer_can_read_activity(roles: RoleClients, model, fake_llm):
    seed(roles)
    status, seen = use(roles, fake_llm, "get_activity", as_role="viewer", object_type="file")
    assert status == "ok" and len(payload(seen)["events"]) == 1


def test_no_open_hint_for_an_object_that_was_deleted(roles: RoleClients, model, fake_llm):
    record(roles, "editor", "kpi.deleted", "kpi", "Old", object_id=uuid.uuid4())

    [row] = payload(use(roles, fake_llm, "get_activity", verb="kpi.deleted")[1])["events"]

    assert "open" not in row
