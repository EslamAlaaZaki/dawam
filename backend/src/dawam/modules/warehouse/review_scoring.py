"""The AI review's score, computed by code from its findings (spec §6.11).

Each finding is filed under one fixed category (``CATEGORIES``) and has a severity. It costs
its category's weight times its severity's factor; within one area only a category's worst
``counted`` findings count, and it loses at most its weight. An area scores 100 minus what
it lost, rounded, never below 0; an area with nothing to review is not scored (left out, not
0). The total is the floor of the scored areas' plain average, graded like the Checks score
but with no error cap. The weights, factors and ``counted`` live in ``SCORING`` alone, with
a version each review stores.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .scoring import grade_of

AREAS = ("kpis", "staging", "core", "mart")
SEVERITIES = ("high", "medium", "low")
OTHER = "Other"


@dataclass(frozen=True)
class ScoringRule:
    version: int
    weights: Mapping[str, float]
    """Each fixed category's weight: the most it can lose in one area."""
    factors: Mapping[str, float]
    """Each severity's share of its category's weight."""
    counted: int
    """How many of a category's findings count in one area: the most costly."""


SCORING = ScoringRule(
    version=3,
    weights={
        "Grain and additivity": 15,
        "KPI formulas": 15,
        "Keys and conformance": 11.25,
        "Coverage": 11.25,
        "History (SCD)": 7.5,
        "Privacy": 7.5,
        "Redundancy": 3.75,
        "Governance": 3.75,
        OTHER: 2.25,
    },
    factors={"high": 0.3, "medium": 0.15, "low": 0.05},
    counted=3,
)
"""How a review is scored. A change of weights, factors or ``counted`` bumps ``version``."""

CATEGORIES = tuple(SCORING.weights)
"""The fixed categories a finding is filed under, ``Other`` last."""


def _points(value: float) -> str:
    return f"{value:g}"


def _area(
    findings: Sequence[Mapping[str, Any]], rule: ScoringRule, unreviewed: Sequence[str]
) -> dict[str, Any]:
    filed: dict[str, list[tuple[float, str]]] = {}
    for finding in findings:
        category = finding.get("category")
        if category not in rule.weights:
            category = OTHER
        severity = str(finding.get("severity"))
        if severity not in rule.factors:
            continue  # costs nothing
        cost = rule.weights.get(category, 0) * rule.factors[severity]
        filed.setdefault(category, []).append((cost, severity))
    worst = {c: sorted(each, key=lambda e: -e[0])[: rule.counted] for c, each in filed.items()}
    capped = {
        c: min(sum(cost for cost, _ in each), rule.weights.get(c, 0)) for c, each in worst.items()
    }
    order = list(rule.weights)
    ranked = sorted(
        (c for c in capped if capped[c] > 0),
        key=lambda c: (-capped[c], order.index(c) if c in order else len(order)),
    )
    parts = []
    for category in ranked:
        severities = [s for _, s in worst[category]]
        tally = ", ".join(f"{severities.count(s)} {s}" for s in SEVERITIES if s in severities)
        if len(filed[category]) > len(worst[category]):
            tally = f"worst {len(worst[category])} of {len(filed[category])}: {tally}"
        parts.append(f"{_points(capped[category])} on {category} ({tally})")
    reason = f"Lost {', '.join(parts)}." if parts else "No findings."
    if unreviewed:
        reason += f" Not reviewed: {', '.join(unreviewed)}."
    score = max(0, math.floor(100 - sum(capped.values()) + 0.5))
    return {"score": score, "reason": reason}


def score_areas(
    findings: Sequence[Mapping[str, Any]],
    scorable: Collection[str],
    *,
    unreviewed: Mapping[str, Sequence[str]] | None = None,
    rule: ScoringRule = SCORING,
) -> dict[str, dict[str, Any]]:
    """``{area: {score, reason}}`` for each area in ``scorable`` (one with something to
    review), in ``AREAS`` order. ``unreviewed``: what each area's failed batches left out,
    named in its reason."""
    return {
        area: _area(
            [f for f in findings if f.get("area") == area],
            rule,
            (unreviewed or {}).get(area, ()),
        )
        for area in AREAS
        if area in scorable
    }


def ai_score(scores: Sequence[int]) -> tuple[int | None, str | None]:
    """The AI score (the floor of the plain average) and its grade; ``(None, None)`` when no
    area was scored."""
    if not scores:
        return None, None
    score = math.floor(sum(scores) / len(scores))
    return score, grade_of(score)
