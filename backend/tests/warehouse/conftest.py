"""Data Warehouse tests that have the assistant call a tool: the fake provider reports a window big
enough for the real tool set, as in tests/assistant/conftest.py."""

from __future__ import annotations

import pytest

from dawam.app import Services
from dawam.modules.llm import FakeAdapter


@pytest.fixture
def fake_llm(services: Services) -> FakeAdapter:
    fake = FakeAdapter(context_window=32_768)
    services.llm_adapters = lambda kind, config: fake
    return fake
