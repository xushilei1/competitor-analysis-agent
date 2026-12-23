"""ToolRegistry 骨架与工具契约。"""

from __future__ import annotations

import time

import pytest
from pydantic import BaseModel, ConfigDict

from app.tools import (
    BudgetState,
    ToolContext,
    ToolDef,
    ToolRegistry,
    ToolResult,
)


class EchoInput(BaseModel):
    text: str
    limit: int = 5


class EchoOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    result: str


class EchoTool(ToolDef[EchoInput, EchoOutput]):
    async def run(self, ctx: ToolContext, params: EchoInput) -> ToolResult[EchoOutput]:
        return ToolResult.success(EchoOutput(result=params.text.upper()))


def _echo_tool(name: str = "echo") -> EchoTool:
    return EchoTool(
        name=name,
        description="Echo text back",
        input_model=EchoInput,
        output_model=EchoOutput,
        timeout_s=5,
    )


def test_register_and_lookup() -> None:
    registry = ToolRegistry()
    tool = _echo_tool()
    registry.register(tool)

    assert len(registry) == 1
    assert "echo" in registry
    assert registry.get("echo") is tool
    assert registry.all() == [tool]


def test_register_rejects_duplicate_and_invalid_names() -> None:
    registry = ToolRegistry()
    registry.register(_echo_tool())
    with pytest.raises(ValueError, match="重复注册"):
        registry.register(_echo_tool())

    with pytest.raises(ValueError, match="非法工具名"):
        registry.register(_echo_tool(name="Bad-Name"))
    with pytest.raises(ValueError, match="非法工具名"):
        registry.register(_echo_tool(name="9leading_digit"))


def test_get_unknown_tool_raises() -> None:
    with pytest.raises(KeyError):
        ToolRegistry().get("nope")


def test_to_tool_schemas_exports_strict_input_schema() -> None:
    registry = ToolRegistry()
    registry.register(_echo_tool())

    schemas = registry.to_tool_schemas()

    assert len(schemas) == 1
    schema = schemas[0]
    assert schema["name"] == "echo"
    assert schema["description"] == "Echo text back"
    input_schema = schema["input_schema"]
    assert input_schema["additionalProperties"] is False
    # 所有字段必填（含带默认值的字段），由模型显式填写
    assert input_schema["required"] == ["limit", "text"]
    assert set(input_schema["properties"]) == {"text", "limit"}


async def test_tool_run_returns_tool_result() -> None:
    tool = _echo_tool()
    ctx = ToolContext(job_id="job-1")
    result = await tool.run(ctx, EchoInput(text="hi"))

    assert result.ok is True
    assert result.data is not None
    assert result.data.result == "HI"
    assert result.error is None
    assert result.cached is False


def test_tool_result_failure_and_retryability() -> None:
    timeout = ToolResult.failure("TIMEOUT", "slow")
    assert timeout.ok is False
    assert timeout.data is None
    assert timeout.error is not None
    assert timeout.error.code == "TIMEOUT"
    assert timeout.error.retryable is True

    invalid = ToolResult.failure("INVALID_INPUT", "bad")
    assert invalid.error is not None and invalid.error.retryable is False
    ssrf = ToolResult.failure("SSRF_BLOCKED", "blocked")
    assert ssrf.error is not None and ssrf.error.retryable is False


def test_tool_context_cancel_and_deadline() -> None:
    ctx = ToolContext(job_id="job-1")
    assert ctx.stop_reason() is None
    assert ctx.is_cancelled() is False
    assert ctx.is_expired() is False

    ctx.cancel_event.set()
    assert ctx.stop_reason() == "CANCELLED"

    expired = ToolContext(job_id="job-1", deadline=time.time() - 1)
    assert expired.is_expired() is True
    assert expired.stop_reason() == "TIMEOUT"


def test_budget_state_accumulates_and_ratios() -> None:
    budget = BudgetState(limit_usd=2.0)
    assert budget.ratio == 0.0
    budget.add(1.0)
    budget.add(0.5)
    assert budget.spent_usd == 1.5
    assert budget.ratio == 0.75
    assert BudgetState(limit_usd=0).ratio == 0.0
