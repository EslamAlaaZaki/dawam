"""The latest AI review as a report in Markdown or XLSX: the AI score and each area's reason,
the findings by area (high severity first) and, at the end, the dismissed findings with who
dismissed them, when and why. Only what the AI review page shows, never row values."""

from __future__ import annotations

import io
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.worksheet.worksheet import Worksheet

if TYPE_CHECKING:
    from .ai_review_api import AiReview, AiReviewFinding

MARKDOWN_MIME = "text/markdown; charset=utf-8"
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

AREA_LABELS = {"kpis": "KPIs", "staging": "Staging", "core": "Core", "mart": "Mart"}
NO_REASON = "No reason given."
UNKNOWN_PERSON = "Unknown"

SCORES_SHEET = "Scores"
FINDINGS_SHEET = "Findings"
DISMISSED_SHEET = "Dismissed"
SCORES_HEADER = ["area", "score", "reason"]
FINDINGS_HEADER = ["area", "severity", "category", "title", "table", "detail", "suggestion"]
DISMISSED_HEADER = [*FINDINGS_HEADER, "dismissed_by", "dismissed_at", "reason"]


@dataclass(frozen=True)
class AiReviewReportFile:
    name: str
    mime: str
    data: bytes


def _text(value: str) -> str:
    """One line of text: no line breaks, no pipes (a Markdown table cell)."""
    return re.sub(r"\s+", " ", value).replace("|", "\\|").strip()


def _who(finding: AiReviewFinding) -> str:
    dismissed = finding.dismissed
    return dismissed.by.display_name if dismissed and dismissed.by else UNKNOWN_PERSON


def _reason(finding: AiReviewFinding) -> str:
    return (finding.dismissed.reason if finding.dismissed else None) or NO_REASON


def _score(review: AiReview) -> str:
    if review.score is None:
        return "not scored"
    return f"{review.score} (grade {review.grade})"


def _by_area(findings: list[AiReviewFinding]) -> dict[str, list[AiReviewFinding]]:
    """The findings per area in the page's order; each area keeps the review's order, which
    is high severity first."""
    return {
        area: found for area in AREA_LABELS if (found := [f for f in findings if f.area == area])
    }


def _location(finding: AiReviewFinding) -> str:
    return finding.table or ""


def markdown(review: AiReview) -> str:
    kept = [f for f in review.findings if f.dismissed is None]
    dropped = [f for f in review.findings if f.dismissed is not None]
    ran_by = review.created_by.display_name if review.created_by else UNKNOWN_PERSON
    lines = [
        "# AI review report",
        "",
        f"- Date: {review.created_at.isoformat()}",
        f"- Run by: {_text(ran_by)}",
        f"- Read: {review.tables_read} tables and {review.kpis_read} KPIs"
        + (" (part of a larger Data Warehouse)" if review.truncated else ""),
        f"- AI score: {_score(review)}",
        "",
        "## Area scores",
        "",
    ]
    if review.area_scores:
        lines += ["| Area | Score | Reason |", "| --- | --- | --- |"]
        lines += [
            f"| {AREA_LABELS[area]} | {s.score} | {_text(s.reason)} |"
            for area, s in review.area_scores.items()
        ]
    else:
        lines.append("No area was scored.")
    lines += ["", "## Findings", ""]
    if not kept:
        lines += ["No findings.", ""]
    for area, found in _by_area(kept).items():
        lines += [f"### {AREA_LABELS[area]}", ""]
        for f in found:
            lines += [f"#### {f.severity.upper()}: {_text(f.title)}", ""]
            lines += [f"- Category: {_text(f.category)}"]
            if f.table:
                lines += [f"- Table or KPI: `{_text(f.table)}`"]
            lines += [f"- Detail: {_text(f.detail)}", f"- Suggestion: {_text(f.suggestion)}", ""]
    lines += ["## Dismissed", ""]
    if not dropped:
        lines += ["No dismissed findings.", ""]
    for f in dropped:
        assert f.dismissed is not None
        lines += [
            f"### {AREA_LABELS[f.area]}: {f.severity.upper()}: {_text(f.title)}",
            "",
            f"- Category: {_text(f.category)}",
        ]
        if f.table:
            lines += [f"- Table or KPI: `{_text(f.table)}`"]
        lines += [
            f"- Detail: {_text(f.detail)}",
            f"- Suggestion: {_text(f.suggestion)}",
            f"- Dismissed by: {_text(_who(f))}",
            f"- Dismissed at: {f.dismissed.at.isoformat()}",
            f"- Reason: {_text(_reason(f))}",
            "",
        ]
    return "\n".join(lines).rstrip() + "\n"


def _append(sheet: Worksheet, values: list[object]) -> None:
    """Append a row with every text cell stored as a string, so a title starting with
    ``=``, ``+``, ``-`` or ``@`` never becomes a formula."""
    sheet.append(values)
    for cell in sheet[sheet.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"


def xlsx(review: AiReview) -> bytes:
    kept = [f for f in review.findings if f.dismissed is None]
    dropped = [f for f in review.findings if f.dismissed is not None]
    workbook = Workbook()
    scores = workbook.active
    assert scores is not None
    scores.title = SCORES_SHEET

    def row(f: AiReviewFinding) -> list[object]:
        return [
            AREA_LABELS[f.area],
            f.severity,
            f.category,
            f.title,
            _location(f),
            f.detail,
            f.suggestion,
        ]

    sheets: list[tuple[Worksheet, list[str], list[list[object]]]] = [
        (
            scores,
            SCORES_HEADER,
            [["Overall", review.score, f"Grade {review.grade}" if review.grade else "Not scored"]]
            + [[AREA_LABELS[a], s.score, s.reason] for a, s in review.area_scores.items()],
        ),
        (
            workbook.create_sheet(FINDINGS_SHEET),
            FINDINGS_HEADER,
            [row(f) for found in _by_area(kept).values() for f in found],
        ),
        (
            workbook.create_sheet(DISMISSED_SHEET),
            DISMISSED_HEADER,
            [
                [
                    *row(f),
                    _who(f),
                    f.dismissed.at.isoformat() if f.dismissed else "",
                    _reason(f),
                ]
                for f in dropped
            ],
        ),
    ]
    for sheet, header, rows in sheets:
        sheet.append(header)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        sheet.freeze_panes = "A2"
        for values in rows:
            _append(sheet, values)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
