"""Disabled checks, end to end (spec §6.11, story 119): an owner switches checks off with a
reason and they leave the score."""

from __future__ import annotations

import pytest

from dawam.modules.audit import AuditService
from tests.roles import RoleClients
from tests.warehouse.test_column_mappings import base
from tests.warehouse.test_score_api import (
    fact,
    failed,
    score,
)
from tests.warehouse.test_score_api import warehouse as warehouse  # a fixture

NO_DIMENSION = "fact_has_dimension_fk"
"""An error on a fact that links to no dimension."""


def code_of(response) -> str:
    return response.json()["error"]["code"]


def score_url(roles: RoleClients) -> str:
    return f"{base(roles)}/score"


def disable(roles: RoleClients, code: str, reason="Accepted for this model", role="owner"):
    return roles.client(role).put(
        f"{score_url(roles)}/disabled-checks/{code}", json={"reason": reason}
    )


# -- disabled checks -----------------------------------------------------------------------


def test_an_owner_disables_a_check_with_a_reason_and_it_leaves_the_score(warehouse: RoleClients):
    fact(warehouse)
    before = score(warehouse)
    assert failed(before, NO_DIMENSION) and before["disabled_checks"] == []

    response = disable(warehouse, NO_DIMENSION, "Dimensions come in the next release")

    assert response.status_code == 200, response.text
    after = score(warehouse)
    assert failed(after, NO_DIMENSION) == []  # excluded from the formula and the failures
    assert after["score"] > before["score"] and not after["capped"]
    [listed] = after["disabled_checks"]
    assert (listed["check_code"], listed["severity"]) == (NO_DIMENSION, "error")
    assert listed["reason"] == "Dimensions come in the next release"
    assert listed["title"]
    entries = AuditService(warehouse.app.state.engine).list(
        warehouse.workspace_id, entity_type="score_check", entity_id=NO_DIMENSION
    )
    assert [e.entity_id for e in entries] == [NO_DIMENSION]


def test_enabling_a_check_again_restores_the_failure(warehouse: RoleClients):
    fact(warehouse)
    disable(warehouse, NO_DIMENSION)

    response = warehouse.client("owner").delete(
        f"{score_url(warehouse)}/disabled-checks/{NO_DIMENSION}"
    )

    assert response.status_code == 200, response.text
    assert response.json()["items"] == []
    result = score(warehouse)
    assert failed(result, NO_DIMENSION) and result["disabled_checks"] == []
    missing = warehouse.client("owner").delete(
        f"{score_url(warehouse)}/disabled-checks/{NO_DIMENSION}"
    )
    assert missing.status_code == 404 and code_of(missing) == "not_disabled"


@pytest.mark.parametrize("role", ["editor", "viewer"])
def test_only_owners_disable_checks(warehouse: RoleClients, role: str):
    assert disable(warehouse, NO_DIMENSION, role=role).status_code == 403
    assert (
        warehouse.client(role)
        .delete(f"{score_url(warehouse)}/disabled-checks/{NO_DIMENSION}")
        .status_code
        == 403
    )
    listing = warehouse.client(role).get(f"{score_url(warehouse)}/disabled-checks")
    assert listing.status_code == 200 and listing.json()["items"] == []


def test_a_disabled_check_needs_a_known_code_and_a_reason(warehouse: RoleClients):
    unknown = disable(warehouse, "no_such_check")
    assert unknown.status_code == 404 and code_of(unknown) == "unknown_check"
    blank = disable(warehouse, NO_DIMENSION, "   ")
    assert blank.status_code == 422 and code_of(blank) == "reason_required"
    assert score(warehouse)["disabled_checks"] == []
