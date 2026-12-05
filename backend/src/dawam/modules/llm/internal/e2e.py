"""The provider behind the browser end-to-end suite (``DAWAM_FAKE_LLM=true``).

A running stack cannot be scripted from a test, so this fake answers by rule instead: asked
to generate the Core Layer (a generation job) it reads the inputs, then models a customer
dimension and a sales fact over whichever staging tables end in ``_customers`` and
``_orders``. Everything else gets the ``FakeAdapter`` defaults. It never touches the
network and is for tests only.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from typing import Any

from ..gateway import ChatEvent, Message, ReasoningSettings, ToolCall, ToolSpec
from .fake import FakeAdapter, Reply

TOOL = "generate_dw_schema"
FIND_TOOLS = "find_tools"


def _answers(messages: Sequence[Message], name: str) -> bool:
    """Whether the last message is the result of a call to ``name``."""
    call_id = messages[-1].tool_call_id
    return any(
        call.id == call_id and call.name == name
        for m in messages
        if m.role == "assistant"
        for call in m.tool_calls or ()
    )


def _staging_names(content: str | None) -> dict[str, str]:
    """``{"customers": "stg_shop_sales_customers", ...}`` from the generator's inputs."""
    try:
        # The agent quotes a tool result as `<data source="...">` + JSON + `</data>`.
        text = content or ""
        staging = json.loads(text[text.index("{") : text.rindex("}") + 1])["staging"]
        names = [str(table["name"]) for table in staging]
    except (ValueError, KeyError, TypeError):
        return {}
    return {
        suffix: name
        for name in names
        for suffix in ("customers", "orders")
        if name.endswith(suffix)
    }


def core_model(customers: str, orders: str) -> list[dict[str, Any]]:
    return [
        {
            "layer": "core",
            "name": "dim_customer",
            "kind": "dimension",
            "scd_type": 2,
            "is_conformed": True,
            "description": "One row per customer version.",
            "columns": [
                {
                    "name": "customer_no",
                    "data_type": {"type": "string", "length": 20},
                    "role": "nk",
                },
                {
                    "name": "name",
                    "data_type": {"type": "string", "length": 200},
                    "role": "attribute",
                },
                {
                    "name": "city",
                    "data_type": {"type": "string", "length": 100},
                    "role": "attribute",
                },
            ],
        },
        {
            "layer": "core",
            "name": "fact_sales",
            "kind": "fact",
            "grain": "One row per order.",
            "fact_type": "transactional",
            "columns": [
                {
                    "name": "customer_key",
                    "data_type": {"type": "bigint"},
                    "role": "fk",
                    "references": "dim_customer",
                    "lookup": {
                        "nk_inputs": [f"{customers}.customer_no"],
                        "as_of_input": f"{orders}.order_date",
                    },
                },
                {
                    "name": "order_date_key",
                    "data_type": {"type": "integer"},
                    "role": "fk",
                    "references": "date",
                    "role_name": "order_date",
                },
                {
                    "name": "order_no",
                    "data_type": {"type": "string", "length": 20},
                    "role": "degenerate_dimension",
                },
                {
                    "name": "amount",
                    "data_type": {"type": "decimal", "precision": 18, "scale": 2},
                    "role": "measure",
                    "additivity": "additive",
                },
            ],
        },
    ]


def adds(tables: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """The tables as the generator's ``add_table`` actions."""
    return [
        {
            "action": "add_table",
            "target": f"{t['layer']}.{t['name']}",
            "table": {k: v for k, v in t.items() if k not in ("layer", "name", "is_conformed")},
        }
        for t in tables
    ]


class E2eAdapter(FakeAdapter):
    def __init__(self) -> None:
        # A realistic window: the real tool schemas count against the prompt budget.
        super().__init__(context_window=32_768)

    def chat(
        self,
        model: str,
        messages: Sequence[Message],
        tools: Sequence[ToolSpec],
        stream: bool,
        json_schema: dict[str, Any] | None,
        reasoning: ReasoningSettings | None = None,
    ) -> Iterator[ChatEvent]:
        reply = self._reply(messages, tools)
        if reply is not None:
            self.script(reply)
        return super().chat(model, messages, tools, stream, json_schema, reasoning)

    @staticmethod
    def _reply(messages: Sequence[Message], tools: Sequence[ToolSpec]) -> Reply | None:
        if not messages:
            return None
        names = {t.name for t in tools}
        last = messages[-1]
        found = last.role == "tool" and _answers(messages, FIND_TOOLS)
        if TOOL not in names:
            # With tool search on, the generator is hidden behind ``find_tools``: ask for it
            # by name, as a real model would.
            asked = last.role == "user" and "generate" in (last.content or "").lower()
            if asked and FIND_TOOLS in names and not found:
                return Reply(tool_calls=(ToolCall("find", FIND_TOOLS, {"query": TOOL}),))
            return None
        if found:  # the generator is loaded now: answer the member's message
            last = next(m for m in reversed(messages) if m.role == "user")
        if last.role == "user":
            text = (last.content or "").lower()
            if "without `actions`" in text:  # the job: read the inputs first
                return Reply(tool_calls=(ToolCall("read", TOOL, {}),))
            if "generate" in text:  # the chat: hand over to the job
                return Reply(tool_calls=(ToolCall("start", TOOL, {}),))
            return None
        if last.role == "tool":
            names = _staging_names(last.content)
            if len(names) == 2:
                tables = core_model(names["customers"], names["orders"])
                return Reply(tool_calls=(ToolCall("write", TOOL, {"actions": adds(tables)}),))
            return Reply(text="Done.")
        return None
