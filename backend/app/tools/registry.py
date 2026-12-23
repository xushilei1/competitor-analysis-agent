"""ToolRegistry 与工具契约（设计文档 §4.2 / §4.6）。

工具的名称、描述、输入/输出 schema 只在 `ToolDef` 定义一次；
对 LLM 的 function calling 导出与（P2）MCP 导出都从 `ToolRegistry.to_tool_schemas()` 生成。
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from app.tools.context import ToolContext

P = TypeVar("P", bound=BaseModel)
R = TypeVar("R", bound=BaseModel)

ToolErrorCode = Literal[
    "SOURCE_UNAVAILABLE",
    "TIMEOUT",
    "RATE_LIMITED",
    "BLOCKED",
    "PARSE_FAILED",
    "INVALID_INPUT",
    "SSRF_BLOCKED",
    "CANCELLED",
]

# 这些错误重试无意义（设计文档 §4.5）
NON_RETRYABLE_ERRORS: frozenset[str] = frozenset({"INVALID_INPUT", "SSRF_BLOCKED"})

_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    platform: str
    fetched_at: datetime
    title: str | None = None
    snippet: str | None = None


class ToolError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: ToolErrorCode
    message: str = ""
    retryable: bool = True

    @classmethod
    def from_code(cls, code: ToolErrorCode, message: str = "") -> "ToolError":
        return cls(code=code, message=message, retryable=code not in NON_RETRYABLE_ERRORS)


class ToolResult(BaseModel, Generic[R]):
    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    ok: bool
    data: R | None = None
    sources: list[SourceRef] = Field(default_factory=list)
    error: ToolError | None = None
    cached: bool = False
    cost_usd: float = 0.0

    @classmethod
    def success(
        cls,
        data: R,
        *,
        sources: list[SourceRef] | None = None,
        cached: bool = False,
        cost_usd: float = 0.0,
    ) -> "ToolResult[R]":
        return cls(ok=True, data=data, sources=sources or [], cached=cached, cost_usd=cost_usd)

    @classmethod
    def failure(
        cls,
        code: ToolErrorCode,
        message: str = "",
        *,
        sources: list[SourceRef] | None = None,
    ) -> "ToolResult[R]":
        return cls(
            ok=False,
            data=None,
            sources=sources or [],
            error=ToolError.from_code(code, message),
        )


class ToolDef(BaseModel, Generic[P, R]):
    """工具定义基类。子类实现 `run`，并声明具体的输入/输出模型。"""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    input_model: type[P]
    output_model: type[R]
    timeout_s: float = Field(default=30.0, gt=0)
    max_retries: int = Field(default=3, ge=0, le=10)
    cache_ttl_s: int | None = Field(default=0, description="0=不缓存；None=永久")
    is_read_only: bool = True
    cost_hint_usd: float = Field(default=0.0, ge=0.0)

    async def run(self, ctx: ToolContext, params: P) -> ToolResult[R]:  # pragma: no cover
        raise NotImplementedError


def tool_input_schema(tool: ToolDef) -> dict[str, Any]:
    """由 input_model 生成扁平 JSON Schema，供模型直接填写参数。

    强制 `additionalProperties: false` 且所有属性必填（设计文档 §4.6）。
    """
    schema = tool.input_model.model_json_schema()
    schema["additionalProperties"] = False
    properties: dict[str, Any] = schema.get("properties", {})
    schema["required"] = sorted(properties.keys())
    return schema


def tool_to_schema(tool: ToolDef) -> dict[str, Any]:
    """单个工具 provider 无关的 function calling 描述。"""
    return {
        "name": tool.name,
        "description": tool.description,
        "input_schema": tool_input_schema(tool),
    }


class ToolRegistry:
    """工具注册表：唯一事实来源 + 导出 provider 无关的 schema。"""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDef] = {}

    def register(self, tool: ToolDef) -> None:
        if not _TOOL_NAME_RE.match(tool.name):
            raise ValueError(f"非法工具名: {tool.name!r}（需匹配 {_TOOL_NAME_RE.pattern}）")
        if tool.name in self._tools:
            raise ValueError(f"工具重复注册: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDef:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"未注册的工具: {name}") from exc

    def all(self) -> list[ToolDef]:
        return list(self._tools.values())

    def __len__(self) -> int:
        return len(self._tools)

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def to_tool_schemas(self) -> list[dict[str, Any]]:
        """provider 无关的 function calling 描述。"""
        return [tool_to_schema(tool) for tool in self._tools.values()]
