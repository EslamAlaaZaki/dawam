"""The PII inventory's service dependency and format parameter (story 140). The export route
is in the files module, which renders Markdown as a PDF."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends, Query, Request

from dawam.modules.auth import AuthService
from dawam.modules.workspaces import WorkspaceService

from .pii_inventory import PiiInventoryService
from .service import LineageService

InventoryFormatParam = Annotated[
    Literal["xlsx", "md"],
    Query(description="`xlsx` (three sheets) or `md` (Markdown tables)."),
]


def pii_inventory_service(request: Request) -> PiiInventoryService:
    state = request.app.state
    clock = state.services.clock
    workspaces = WorkspaceService(state.engine, clock=clock)
    return PiiInventoryService(
        state.engine,
        LineageService(state.engine, workspaces=workspaces),
        auth=AuthService(state.engine, state.settings, clock=clock),
        clock=clock,
    )


PiiInventoryServiceDep = Annotated[PiiInventoryService, Depends(pii_inventory_service)]
