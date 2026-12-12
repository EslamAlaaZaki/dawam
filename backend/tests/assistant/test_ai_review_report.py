"""The AI review report: the latest review as Markdown, XLSX or PDF, with its dismissed findings."""

from __future__ import annotations

import io

from openpyxl import load_workbook

from tests.assistant.test_ai_review import (
    CLEAN,
    REASON,
    dismiss,
    dw,
    filed,
    finding,
    model,
    run,
    submitted,
    warehouse,
)
from tests.roles import RoleClients

__all__ = ["model", "warehouse"]


def report_url(roles: RoleClients) -> str:
    return f"{dw(roles)}/evaluations/report"


def two_findings(roles: RoleClients, fake_llm) -> dict:
    fake_llm.script(
        submitted(
            finding(title="Low one", severity="low"),
            finding(title="Wrong one", severity="high"),
        ),
        CLEAN,
        CLEAN,
        CLEAN,
        filed("Ambiguous grain", "Grain and additivity"),
    )
    assert run(roles).status_code == 202
    listed = roles.client("viewer").get(f"{dw(roles)}/evaluations").json()
    return listed["items"][0]


def test_a_member_downloads_the_latest_review_as_markdown(
    roles: RoleClients, model, warehouse, fake_llm
):
    review = two_findings(roles, fake_llm)

    response = roles.client("viewer").get(report_url(roles))

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/markdown")
    assert 'filename="ai-review.md"' in response.headers["content-disposition"]
    text = response.text
    for heading in ("# AI review report", "## Area scores", "## Findings", "## Dismissed"):
        assert heading in text
    assert f"- Run by: {roles.user('editor').display_name}" in text
    assert f"- AI score: {review['score']} (grade {review['grade']})" in text
    assert text.index("HIGH: Wrong one") < text.index("LOW: Low one")
    assert "No dismissed findings." in text


def test_dismissed_findings_leave_the_findings_and_close_the_report(
    roles: RoleClients, model, warehouse, fake_llm
):
    review = two_findings(roles, fake_llm)
    wrong = next(f for f in review["findings"] if f["title"] == "Wrong one")
    other = next(f for f in review["findings"] if f["title"] == "Low one")
    assert dismiss(roles, review, wrong["id"], reason=REASON).status_code == 200
    assert dismiss(roles, review, other["id"]).status_code == 200

    text = roles.client("viewer").get(report_url(roles)).text

    findings, dismissed = text.split("## Dismissed")
    assert "Wrong one" not in findings and "No findings." in findings
    assert "Wrong one" in dismissed and f"- Reason: {REASON}" in dismissed
    assert f"- Dismissed by: {roles.user('editor').display_name}" in dismissed
    assert "- Reason: No reason given." in dismissed
    assert "Dismissed at: " in dismissed


def test_the_xlsx_report_has_scores_findings_and_dismissed_sheets(
    roles: RoleClients, model, warehouse, fake_llm
):
    review = two_findings(roles, fake_llm)
    wrong = next(f for f in review["findings"] if f["title"] == "Wrong one")
    dismiss(roles, review, wrong["id"], reason=REASON)

    response = roles.client("viewer").get(report_url(roles), params={"format": "xlsx"})

    assert response.status_code == 200, response.text
    assert 'filename="ai-review.xlsx"' in response.headers["content-disposition"]
    book = load_workbook(io.BytesIO(response.content), read_only=True)
    assert book.sheetnames == ["Scores", "Findings", "Dismissed"]
    rows = {s.title: list(s.iter_rows(values_only=True)) for s in book.worksheets}
    assert rows["Scores"][1][0] == "Overall"
    assert [r[3] for r in rows["Findings"][1:]] == ["Low one"]
    [dismissed] = rows["Dismissed"][1:]
    assert dismissed[3] == "Wrong one"
    assert dismissed[-3:] == (roles.user("editor").display_name, dismissed[-2], REASON)


def test_the_pdf_report_is_the_markdown_report_rendered_by_the_shared_renderer(
    roles: RoleClients, model, warehouse, fake_llm, monkeypatch
):
    seen: list[tuple[str, str]] = []

    def fake_render(text, file_name, workspace_name, today):
        seen.append((text, file_name))
        return b"%PDF-fake"

    monkeypatch.setattr("dawam.modules.files.service.render_markdown_pdf", fake_render)
    two_findings(roles, fake_llm)

    response = roles.client("viewer").get(report_url(roles), params={"format": "pdf"})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/pdf"
    assert 'filename="ai-review.pdf"' in response.headers["content-disposition"]
    assert response.content == b"%PDF-fake"
    [(text, file_name)] = seen
    assert text.startswith("# AI review report") and file_name == "ai-review.md"


def test_no_review_yet_answers_404(roles: RoleClients, model, warehouse):
    response = roles.client("viewer").get(report_url(roles))

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_the_report_needs_a_data_warehouse(roles: RoleClients):
    assert roles.client("viewer").get(report_url(roles)).status_code == 404
