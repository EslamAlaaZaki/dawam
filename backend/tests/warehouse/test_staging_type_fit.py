"""Can a Staging type hold the source's values (spec §6.11): the family and size rules."""

from __future__ import annotations

import pytest

from dawam.modules.warehouse.staging_type_fit import misfit


def t(kind, length=None, precision=None, scale=None):
    return {"type": kind, "length": length, "precision": precision, "scale": scale}


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (t("integer"), t("integer")),
        (t("smallint"), t("bigint")),
        (t("integer"), t("decimal", precision=12, scale=0)),
        (t("integer"), t("double")),
        (t("decimal", precision=10, scale=2), t("decimal", precision=12, scale=2)),
        (t("decimal", precision=10, scale=2), t("double")),
        (t("string", 50), t("string", 200)),
        (t("string", 50), t("text")),
        (t("string", 50), t("string")),
        (t("integer"), t("string", 20)),
        (t("timestamp"), t("string", 40)),
        (t("text"), t("text")),
        (t("date"), t("timestamp")),
        (t("timestamp"), t("timestamptz")),
        (t("boolean"), t("boolean")),
        (t("uuid"), t("uuid")),
        (t("uuid"), t("text")),
        (t("binary", 16), t("binary", 16)),
        (t("mystery"), t("integer")),
    ],
)
def test_a_type_that_holds_every_source_value_is_fine(source, target):
    assert misfit(source, target) is None


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        (t("timestamp"), t("integer"), "integer can't hold timestamp values from the source."),
        (t("integer"), t("timestamp"), "timestamp can't hold integer values from the source."),
        (t("string", 20), t("integer"), "integer can't hold varchar values"),
        (t("text"), t("date"), "date can't hold text values"),
        (t("date"), t("integer"), "integer can't hold date values"),
        (t("date"), t("time"), "time can't hold date values"),
        (t("uuid"), t("integer"), "integer can't hold uuid values"),
        (t("binary"), t("text"), "text can't hold binary values"),
    ],
)
def test_a_different_family_is_incompatible(source, target, message):
    found = misfit(source, target)
    assert found is not None and found.kind == "incompatible"
    assert message in found.message


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        (
            t("string", 200),
            t("string", 50),
            "varchar(50) is shorter than the source's varchar(200)",
        ),
        (t("text"), t("string", 255), "varchar(255) is shorter than the source's text"),
        (t("string", 10), t("char", 5), "char(5) is shorter than the source's varchar(10)"),
        (t("integer"), t("boolean"), "boolean is narrower than the source's integer"),
        (t("boolean"), t("integer"), "integer is narrower than the source's boolean"),
        (t("bigint"), t("integer"), "integer is narrower than the source's bigint"),
        (t("integer"), t("smallint"), "smallint is narrower than the source's integer"),
        (
            t("decimal", precision=12, scale=2),
            t("decimal", precision=10, scale=2),
            "decimal(10,2) is narrower than the source's decimal(12,2)",
        ),
        (t("decimal", precision=10, scale=4), t("decimal", precision=12, scale=2), "narrower"),
        (t("decimal", precision=10, scale=2), t("integer"), "integer is narrower"),
        (t("double"), t("float"), "narrower"),
        (t("double"), t("decimal", precision=38, scale=10), "narrower"),
        (t("timestamp"), t("date"), "date is narrower than the source's timestamp"),
        (t("timestamptz"), t("timestamp"), "narrower"),
        (t("binary", 32), t("binary", 16), "narrower"),
    ],
)
def test_the_right_family_but_too_small_is_narrower(source, target, message):
    found = misfit(source, target)
    assert found is not None and found.kind == "narrower"
    assert message in found.message
