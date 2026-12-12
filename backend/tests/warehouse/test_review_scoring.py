"""The AI review's score, computed by code from its findings (spec §6.11): each finding costs
its category's weight times its severity's factor, only the worst three of a category count
in one area, a category loses at most its weight there, an area scores 100 minus what it
lost (never below 0), and the total is the floor of the scored areas' average."""

from __future__ import annotations

from dawam.modules.warehouse.review_scoring import (
    CATEGORIES,
    SCORING,
    ScoringRule,
    ai_score,
    score_areas,
)


def f(category: str, severity: str = "high", area: str = "core") -> dict:
    return {"category": category, "severity": severity, "area": area}


def test_the_weights_and_factors_live_in_one_constant():
    assert SCORING.version == 3
    assert SCORING.counted == 3
    assert SCORING.weights == {
        "Grain and additivity": 15,
        "KPI formulas": 15,
        "Keys and conformance": 11.25,
        "Coverage": 11.25,
        "History (SCD)": 7.5,
        "Privacy": 7.5,
        "Redundancy": 3.75,
        "Governance": 3.75,
        "Other": 2.25,
    }
    assert SCORING.factors == {"high": 0.3, "medium": 0.15, "low": 0.05}
    assert tuple(SCORING.weights) == CATEGORIES


def test_a_finding_costs_its_weight_times_its_factor_and_the_reason_says_so():
    areas = score_areas(
        [f("Grain and additivity"), f("KPI formulas", "medium"), f("Coverage", "low")],
        {"core"},
    )

    # 100 - 4.5 - 2.25 - 0.5625 = 92.6875
    assert areas == {
        "core": {
            "score": 93,
            "reason": "Lost 4.5 on Grain and additivity (1 high), 2.25 on KPI formulas "
            "(1 medium), 0.5625 on Coverage (1 low).",
        }
    }


def test_only_the_worst_three_findings_of_a_category_count_in_one_area():
    worst = [f("Grain and additivity", "medium"), *[f("Grain and additivity", "low")] * 5]

    # 2.25 + 0.75 + 0.75; the other three lows don't count
    assert score_areas(worst, {"core"})["core"] == {
        "score": 96,  # 96.25
        "reason": "Lost 3.75 on Grain and additivity (worst 3 of 6: 1 medium, 2 low).",
    }
    # six lows: 2.25, not 4.5
    assert score_areas([f("Grain and additivity", "low")] * 6, {"core"})["core"]["score"] == 98


def test_one_high_finding_costs_30_percent_of_its_category_and_a_category_its_weight_at_most():
    findings = [f("Privacy"), f("Privacy"), f("Privacy", "medium"), f("Privacy", area="mart")]
    areas = score_areas(findings, {"core", "mart"})

    assert areas["core"] == {"score": 94, "reason": "Lost 5.625 on Privacy (2 high, 1 medium)."}
    assert areas["mart"]["score"] == 98  # 97.75, rounded half up
    steep = ScoringRule(
        version=9, weights={"Privacy": 7.5}, factors={"high": 1.0, "medium": 0.5}, counted=3
    )
    capped = score_areas(findings, {"core"}, rule=steep)["core"]
    assert capped == {"score": 93, "reason": "Lost 7.5 on Privacy (2 high, 1 medium)."}


def test_an_area_never_scores_below_0():
    many = [f(c) for c in CATEGORIES] * 3

    assert score_areas(many, {"core"})["core"]["score"] == 30  # 100 - 69.525, the most it loses
    heavy = ScoringRule(version=9, weights={"Other": 150}, factors={"high": 1.0}, counted=3)
    assert score_areas([f("Other")], {"core"}, rule=heavy)["core"]["score"] == 0


def test_an_area_with_nothing_to_review_is_not_scored_and_a_clean_one_scores_100():
    areas = score_areas([f("Coverage", area="staging")], {"core"})

    assert areas == {"core": {"score": 100, "reason": "No findings."}}


def test_an_unknown_category_costs_like_other():
    areas = score_areas([f("Made up")], {"core"})

    assert areas["core"]["reason"] == "Lost 0.675 on Other (1 high)."


def test_a_batch_not_reviewed_is_named_in_the_area_reason():
    areas = score_areas(
        [f("Coverage", "medium")],
        {"core", "kpis"},
        unreviewed={"core": ["core.fact_loan", "core.dim_branch"]},
    )

    assert areas["core"]["reason"] == (
        "Lost 1.6875 on Coverage (1 medium). Not reviewed: core.fact_loan, core.dim_branch."
    )
    assert areas["kpis"]["reason"] == "No findings."


def test_the_total_is_the_floor_of_the_scored_areas_average_with_the_usual_grades():
    assert ai_score([89, 90]) == (89, "B")
    assert ai_score([90, 90, 91]) == (90, "A")
    assert ai_score([70]) == (70, "C")
    assert ai_score([60, 59]) == (59, "F")
    assert ai_score([]) == (None, None)
