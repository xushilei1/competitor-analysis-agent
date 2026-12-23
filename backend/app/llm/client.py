"""LLMService：所有模型调用的唯一入口（设计文档 §5.1 / §5.2）。

- `structured`：JSON 输出 + Pydantic 校验（失败重试 1 次）；
- `tool_loop`：有界 agent 步骤（resolve_product / discover_competitors），
  工具由代码执行并回填，工具结果同样按不可信数据包裹。
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.llm.injection import UNTRUSTED_RULES, wrap_untrusted
from app.llm.prompts import PROMPT_VERSION
from app.llm.providers.deepseek import DeepSeekProvider, LLMError, LLMResponse, ToolCall
from app.observability import get_logger
from app.services.cost import estimate_llm_cost
from app.tools.context import BudgetState, ToolContext
from app.tools.registry import ToolDef, tool_to_schema

logger = get_logger("app.llm")

T = TypeVar("T", bound=BaseModel)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)


def extract_json_object(content: str) -> dict[str, Any]:
    """从模型输出中提取 JSON 对象（容忍代码块包裹与前后少量文字）。"""
    text = (content or "").strip()
    fence = _JSON_FENCE_RE.match(text)
    if fence:
        text = fence.group(1).strip()
    try:
        value = json.loads(text)
    except ValueError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise LLMError("LLM_OUTPUT_INVALID", "模型输出不含 JSON 对象") from None
        try:
            value = json.loads(text[start : end + 1])
        except ValueError as exc:
            raise LLMError("LLM_OUTPUT_INVALID", "模型输出不是合法 JSON") from exc
    if not isinstance(value, dict):
        raise LLMError("LLM_OUTPUT_INVALID", "模型输出不是 JSON 对象")
    return value


class LLMService:
    def __init__(self, settings: Settings, provider: DeepSeekProvider | None = None) -> None:
        self._settings = settings
        self._provider = provider or DeepSeekProvider(settings)

    # ------------------------------------------------------------------ structured
    async def structured(
        self,
        schema: type[T],
        system: str,
        content: str,
        *,
        purpose: str,
        model: str | None = None,
        max_tokens: int = 16000,
        budget: BudgetState | None = None,
    ) -> T:
        model = model or self._settings.llm_model_default
        schema_json = json.dumps(schema.model_json_schema(), ensure_ascii=False)
        system_full = (
            f"{system}\n\n{UNTRUSTED_RULES}\n\n"
            f"输出必须是一个 JSON 对象，且符合以下 JSON Schema（不要输出 Markdown 代码块或额外文字）：\n"
            f"{schema_json}"
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_full},
            {"role": "user", "content": content},
        ]

        last_error: Exception | None = None
        for attempt in range(2):
            resp = await self._chat(
                messages,
                model=model,
                max_tokens=max_tokens,
                response_format={"type": "json_object"},
                purpose=purpose,
                budget=budget,
            )
            try:
                data = extract_json_object(resp.content or "")
                return schema.model_validate(data)
            except (LLMError, ValidationError) as exc:
                last_error = exc
                if attempt == 0:
                    messages.append({"role": "assistant", "content": resp.content or ""})
                    messages.append(
                        {
                            "role": "user",
                            "content": "上一次输出不是符合要求的 JSON，请严格按 JSON Schema 重新输出一个 JSON 对象。",
                        }
                    )
                    continue
        raise LLMError("LLM_OUTPUT_INVALID", f"结构化输出校验失败: {type(last_error).__name__}")

    # ------------------------------------------------------------------ tool_loop
    async def tool_loop(
        self,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[ToolDef],
        *,
        output_model: type[T],
        purpose: str,
        max_tool_calls: int,
        ctx: ToolContext,
        model: str | None = None,
        max_tokens: int = 16000,
    ) -> T:
        model = model or self._settings.llm_model_default
        tool_map: dict[str, ToolDef] = {tool.name: tool for tool in tools}
        schemas = [tool_to_schema(tool) for tool in tools]
        formatted_tools = self.format_tools(schemas)
        schema_json = json.dumps(output_model.model_json_schema(), ensure_ascii=False)

        convo: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    f"{system}\n\n{UNTRUSTED_RULES}\n\n"
                    f"最终回答只输出符合以下 JSON Schema 的 JSON 对象：\n{schema_json}"
                ),
            },
            *messages,
        ]

        calls_made = 0
        while True:
            tools_available = calls_made < max_tool_calls
            resp = await self._chat(
                convo,
                model=model,
                max_tokens=max_tokens,
                tools=formatted_tools if tools_available else None,
                tool_choice="auto" if tools_available else None,
                purpose=purpose,
                budget=ctx.budget,
            )
            if resp.tool_calls and tools_available:
                convo.append(
                    {
                        "role": "assistant",
                        "content": resp.content or "",
                        "tool_calls": [
                            {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                            for tc in resp.tool_calls
                        ],
                    }
                )
                for tc in resp.tool_calls:
                    if calls_made >= max_tool_calls or ctx.stop_reason() is not None:
                        convo.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "name": tc.name,
                                "content": _wrap_tool_payload(
                                    {"ok": False, "error": {"code": "CANCELLED", "message": "工具调用预算已用尽"}},
                                    tc.name,
                                ),
                            }
                        )
                        continue
                    calls_made += 1
                    result_payload = await self._execute_tool(tool_map, tc, ctx)
                    convo.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "content": _wrap_tool_payload(result_payload, tc.name),
                        }
                    )
                if calls_made >= max_tool_calls:
                    # 预算耗尽后强制模型基于已有信息给出最终 JSON
                    convo.append(
                        {
                            "role": "user",
                            "content": "工具调用已达上限，请基于已获得的信息立即输出最终 JSON 答案。",
                        }
                    )
                continue

            # 最终答案
            data = extract_json_object(resp.content or "")
            return output_model.model_validate(data)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def format_tools(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """将 provider 无关 schema 交给当前 provider 格式化（子类/替换 provider 时覆盖）。"""
        return DeepSeekProvider.format_tools(schemas)

    async def _chat(
        self,
        messages: list[dict[str, Any]],
        *,
        purpose: str,
        budget: BudgetState | None = None,
        **kwargs: Any,
    ) -> LLMResponse:
        started = time.perf_counter()
        resp = await self._provider.chat(messages, **kwargs)
        cost_usd = estimate_llm_cost(self._settings, resp.input_tokens, resp.output_tokens)
        if budget is not None:
            budget.add(cost_usd)
        logger.info(
            "llm_call",
            purpose=purpose,
            prompt_version=PROMPT_VERSION,
            model=kwargs.get("model"),
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            cache_hit_tokens=resp.cache_hit_tokens,
            latency_ms=int((time.perf_counter() - started) * 1000),
            cost_usd=cost_usd,
            finish_reason=resp.finish_reason,
        )
        return resp

    async def _execute_tool(
        self, tool_map: dict[str, ToolDef], call: ToolCall, ctx: ToolContext
    ) -> dict[str, Any]:
        tool = tool_map.get(call.name)
        if tool is None:
            return {"ok": False, "error": {"code": "INVALID_INPUT", "message": f"未知工具: {call.name}"}}
        try:
            raw_args = json.loads(call.arguments or "{}")
            params = tool.input_model.model_validate(raw_args)
        except (ValueError, ValidationError):
            return {"ok": False, "error": {"code": "INVALID_INPUT", "message": "工具参数不符合 schema"}}
        try:
            result = await asyncio.wait_for(tool.run(ctx, params), timeout=tool.timeout_s)
        except asyncio.TimeoutError:
            return {"ok": False, "error": {"code": "TIMEOUT", "message": "工具执行超时"}}
        except Exception as exc:  # noqa: BLE001 — 工具异常转为可预期失败
            logger.warning("tool_execution_error", tool=call.name, exc_type=type(exc).__name__)
            return {"ok": False, "error": {"code": "SOURCE_UNAVAILABLE", "message": "工具执行失败"}}
        if result.cost_usd:
            ctx.budget.add(result.cost_usd)
        return result.model_dump(mode="json")


def _wrap_tool_payload(payload: dict[str, Any], tool_name: str) -> str:
    return wrap_untrusted(
        json.dumps(payload, ensure_ascii=False, default=str),
        source_id=f"tool:{tool_name}",
        url=f"tool://{tool_name}",
        fetched_at=datetime.now(timezone.utc).isoformat(),
    )
