"""The Audit page (spec §6.10, story 127): owners only, design changes and jobs started or
cancelled, newest first, filterable by kind, person and date, with names kept as they were."""

from __future__ import annotations

from datetime import timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from dawam.modules.audit import record_audit
from tests.roles import RoleClients


def audit_path(roles: RoleClients, suffix: str = "") -> str:
    return f"/api/v1/workspaces/{roles.workspace_id}/audit{suffix}"


def trail(roles: RoleClients, **params) -> dict:
    response = roles.client("owner").get(audit_path(roles), params=params)
    assert response.status_code == 200, response.text
    return response.json()


def actors(roles: RoleClients) -> list[dict]:
    response = roles.client("owner").get(audit_path(roles, "/actors"))
    assert response.status_code == 200, response.text
    return response.json()


def write(roles: RoleClients, app, clock, **fields) -> None:
    """Records one entry a minute after the last, as the owner unless told otherwise."""
    clock.advance(timedelta(minutes=1))
    fields.setdefault("actor_id", roles.user("owner").id)
    fields.setdefault("action", "edit")
    fields.setdefault("entity_type", "kpi")
    fields.setdefault("object_name", fields.get("entity_id", "x"))
    fields.setdefault("old", None)
    fields.setdefault("new", {"name": "x"})
    with Session(app.state.engine) as db, db.begin():
        record_audit(db, workspace_id=roles.workspace_id, at=clock(), **fields)


def ids(page: dict) -> list[str]:
    return [i["entity_id"] for i in page["items"]]


def iso(moment) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def test_the_page_is_newest_first_with_who_how_what_and_the_change(roles, app, clock):
    roles.client("editor")  # a member
    write(roles, app, clock, entity_id="k1", action="add", new={"unit": "%"})
    write(
        roles,
        app,
        clock,
        entity_type="dw_column",
        entity_id="c1",
        object_name="core.dim_customer.email",
        old={"data_type": "varchar(120)"},
        new={"data_type": "varchar(255)"},
        via="propagation",
        actor_id=roles.user("editor").id,
    )

    page = trail(roles)

    newest, oldest = page["items"]
    assert newest["action"] == "edit" and newest["entity_type"] == "dw_column"
    assert newest["object_name"] == "core.dim_customer.email"
    assert newest["old"] == {"data_type": "varchar(120)"}
    assert newest["new"] == {"data_type": "varchar(255)"}
    assert newest["via"] == "propagation"
    assert newest["actor_id"] == str(roles.user("editor").id)
    assert (newest["actor_name"], newest["actor_former"]) == ("Editor", False)
    assert (oldest["action"], oldest["old"]) == ("add", None)
    assert page["next_cursor"] is None


def test_only_owners_read_it(roles):
    for role in ("editor", "viewer", "non_member"):
        client = roles.client(role)
        assert client.get(audit_path(roles)).status_code == 404, role
        assert client.get(audit_path(roles, "/actors")).status_code == 404, role
    assert actors(roles) == []


def test_entries_without_a_kind_of_change_are_kept_but_not_listed(roles, app, clock):
    """Entries written before the page existed, and settings or AI calls, have no action."""
    write(roles, app, clock, entity_id="old", action=None, actor_id=roles.user("viewer").id)
    write(roles, app, clock, entity_id="k1")

    assert ids(trail(roles)) == ["k1"]
    assert [a["name"] for a in actors(roles)] == ["Owner"]


def test_the_filters_combine_and_page(roles, app, clock):
    editor_id = roles.user("editor").id
    editor = str(editor_id)
    write(roles, app, clock, entity_id="k1", action="add")
    write(roles, app, clock, entity_id="j1", action="start", actor_id=None, via="system")
    clock.advance(timedelta(seconds=30))
    cutoff = clock()
    write(roles, app, clock, entity_id="k2", action="add", actor_id=editor_id)
    write(roles, app, clock, entity_id="k3", action="edit", actor_id=editor_id)
    write(roles, app, clock, entity_id="k4", action="add", actor_id=editor_id)

    assert ids(trail(roles, action="add")) == ["k4", "k2", "k1"]
    assert ids(trail(roles, actor=editor)) == ["k4", "k3", "k2"]
    assert ids(trail(roles, actor="system")) == ["j1"]
    assert ids(trail(roles, since=iso(cutoff))) == ["k4", "k3", "k2"]
    assert ids(trail(roles, until=iso(cutoff))) == ["j1", "k1"]
    narrowed = {"action": "add", "actor": editor, "since": iso(cutoff)}
    first = trail(roles, **narrowed, limit=1)
    second = trail(roles, **narrowed, limit=1, cursor=first["next_cursor"])
    assert ids(first) + ids(second) == ["k4", "k2"]
    assert second["next_cursor"] is None


def test_it_refuses_unknown_kinds_actors_and_cursors(roles):
    owner = roles.client("owner")
    assert owner.get(audit_path(roles), params={"action": "magic"}).status_code == 422
    assert owner.get(audit_path(roles), params={"actor": "nobody"}).status_code == 422
    assert owner.get(audit_path(roles), params={"cursor": "garbage"}).status_code == 422


def test_names_stay_after_the_member_leaves_and_the_object_goes(roles, app, clock):
    roles.client("editor")  # a member, until removed below
    editor = roles.user("editor")
    write(roles, app, clock, entity_id="k1", object_name="Net revenue", actor_id=editor.id)
    write(roles, app, clock, entity_id="j1", action="start", actor_id=None, via="system")
    removed = roles.client("owner").delete(
        f"/api/v1/workspaces/{roles.workspace_id}/members/{editor.id}"
    )
    assert removed.is_success, removed.text

    by_id = {i["entity_id"]: i for i in trail(roles)["items"]}
    assert by_id["k1"]["object_name"] == "Net revenue"
    assert (by_id["k1"]["actor_name"], by_id["k1"]["actor_former"]) == ("Editor", True)
    assert (by_id["j1"]["actor_name"], by_id["j1"]["actor_former"]) == (None, False)
    assert actors(roles) == [
        {"actor_id": str(editor.id), "name": "Editor", "former": True},
        {"actor_id": None, "name": "System", "former": False},
    ]


def test_connection_entries_never_show_secrets_and_there_is_no_restore(roles, app, clock):
    write(
        roles,
        app,
        clock,
        entity_type="connection",
        entity_id="c1",
        old={"host": "old.db", "password": "hunter2", "port": 5432},
        new={"host": "new.db", "secret_encrypted": "ciphertext", "port": 5433},
    )

    item = trail(roles)["items"][0]
    assert item["old"] == {"host": "old.db", "port": 5432}
    assert item["new"] == {"host": "new.db", "port": 5433}
    restore = roles.client("owner").post(f"{audit_path(roles)}/{item['id']}/restore")
    assert restore.status_code in (404, 405)


def test_deleting_the_workspace_deletes_its_entries(roles, app, clock):
    write(roles, app, clock, entity_id="k1")
    response = roles.client("owner").request(
        "DELETE",
        f"/api/v1/workspaces/{roles.workspace_id}",
        json={"name": roles.workspace["name"]},
    )
    assert response.status_code == 204, response.text

    with app.state.engine.connect() as conn:
        left = conn.scalar(
            sa.text("SELECT count(*) FROM audit_entries WHERE workspace_id = :w"),
            {"w": roles.workspace_id},
        )
    assert left == 0


def test_an_unknown_kind_of_change_is_a_programming_error(roles, app, clock):
    with pytest.raises(ValueError, match="unknown audit action"):
        write(roles, app, clock, entity_id="k1", action="restore")
