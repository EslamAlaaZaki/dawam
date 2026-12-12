"""The score report's service dependency and format parameter (story 124). The download route
is in the files module, which renders Markdown as a PDF."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends, Query, Request

from .score_api import score_service
from .score_export import ScoreExportService

ScoreReportFormatQuery = Annotated[
    Literal["md", "xlsx"],
    Query(description="`md` (Markdown) or `xlsx` (Summary, Layers, Tables, Failed checks)."),
]


def score_export_service(request: Request) -> ScoreExportService:
    return ScoreExportService(score_service(request))


ScoreExportServiceDep = Annotated[ScoreExportService, Depends(score_export_service)]
