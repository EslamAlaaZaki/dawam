"""Can a Staging type hold the source's values (spec §6.11, ``types_hold_source``)?

Pure: two neutral types (the form ``dw_columns.data_type`` stores) in, the way the Staging
type falls short out. ``incompatible`` is a different family (the load would fail);
``narrower`` is the right family but too small (the load could truncate or overflow).
The frontend mirrors these rules (``stagingTypeFit.ts``): change them together.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

_INTEGER_RANK = {"smallint": 1, "integer": 2, "bigint": 3}
_INTEGER_DIGITS = {"smallint": 5, "integer": 10, "bigint": 19}
_APPROX = ("float", "double")
_NUMBER = (*_INTEGER_RANK, "decimal", *_APPROX)
_TEXT = ("char", "string", "text")
_DATE_TIME = ("date", "time", "timestamp", "timestamptz")
_LABELS = {"string": "varchar", "double": "double precision", "float": "real"}

Shortfall = Literal["incompatible", "narrower"]


@dataclass(frozen=True)
class Misfit:
    kind: Shortfall
    message: str
    """``"integer can't hold timestamp values from the source."`` and the like."""


def type_label(t: Mapping[str, Any]) -> str:
    kind = str(t.get("type", "?"))
    name = _LABELS.get(kind, kind)
    if t.get("length") and kind in ("char", "string", "binary"):
        return f"{name}({t['length']})"
    if kind == "decimal" and t.get("precision") is not None:
        return f"{name}({t['precision']},{t.get('scale') or 0})"
    return name


def _decimal_shape(t: Mapping[str, Any]) -> tuple[int, int] | None:
    """(digits before the point, digits after) of an integer or decimal type."""
    kind = t.get("type")
    if kind in _INTEGER_DIGITS:
        return _INTEGER_DIGITS[str(kind)], 0
    if kind == "decimal" and t.get("precision") is not None:
        scale = int(t.get("scale") or 0)
        return int(t["precision"]) - scale, scale
    return None


def _fits_number(source: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    s_kind, t_kind = source.get("type"), target.get("type")
    if t_kind in _APPROX:
        return s_kind != "double" or t_kind == "double"
    if s_kind in _APPROX:
        return False
    s, t = _decimal_shape(source), _decimal_shape(target)
    if s is None or t is None:
        return True  # a decimal with no precision: nothing to compare
    if s_kind in _INTEGER_RANK and t_kind in _INTEGER_RANK:
        return _INTEGER_RANK[str(t_kind)] >= _INTEGER_RANK[str(s_kind)]
    return t[0] >= s[0] and t[1] >= s[1]


def _fits_text(source: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    t_kind = target.get("type")
    if t_kind == "text":
        return True
    if source.get("type") not in (*_TEXT, "json"):
        return True  # numbers, dates and the like fit any text of a usable length
    t_len = target.get("length")
    if source.get("type") == "text" or source.get("type") == "json" or not source.get("length"):
        return not t_len and t_kind != "char"
    if not t_len:
        return True
    return int(t_len) >= int(source["length"])


def _fits_time(source: Mapping[str, Any], target: Mapping[str, Any]) -> bool:
    s, t = source.get("type"), target.get("type")
    if s == t:
        return True
    return (s, t) in {("date", "timestamp"), ("date", "timestamptz"), ("timestamp", "timestamptz")}


def misfit(source: Mapping[str, Any], target: Mapping[str, Any]) -> Misfit | None:
    """How ``target`` falls short of holding every ``source`` value; None when it holds them
    (or a type is one the rules do not know)."""
    s, t = source.get("type"), target.get("type")
    if not s or not t:
        return None
    s_label, t_label = type_label(source), type_label(target)
    incompatible = Misfit(
        "incompatible",
        f"{type_label({'type': t})} can't hold {type_label({'type': s})} values from the source.",
    )
    if t in _TEXT:
        if s == "binary":
            return incompatible
        return None if _fits_text(source, target) else _narrower(t_label, s_label)
    if s in _TEXT:
        return incompatible
    if (s == "boolean" and t in _INTEGER_RANK) or (s in _INTEGER_RANK and t == "boolean"):
        return _narrower(t_label, s_label)
    if s in _NUMBER:
        if t not in _NUMBER:
            return incompatible
        return None if _fits_number(source, target) else _narrower(t_label, s_label)
    if s in _DATE_TIME:
        if t not in _DATE_TIME:
            return incompatible
        if _fits_time(source, target):
            return None
        both_dated = {s, t} <= {"date", "timestamp", "timestamptz"}
        return _narrower(t_label, s_label) if both_dated else incompatible
    if s == "binary" and t == "binary":
        s_len, t_len = source.get("length"), target.get("length")
        if t_len and (not s_len or int(t_len) < int(s_len)):
            return _narrower(t_label, s_label)
        return None
    if s == t:
        return None
    if s in ("boolean", "uuid", "json", "binary"):
        return incompatible
    return None


def _narrower(target: str, source: str) -> Misfit:
    if target.startswith(("varchar", "char")) and source.startswith(
        ("varchar", "char", "text", "json")
    ):
        return Misfit("narrower", f"{target} is shorter than the source's {source}.")
    return Misfit("narrower", f"{target} is narrower than the source's {source}.")
