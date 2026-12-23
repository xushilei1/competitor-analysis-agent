"""DeepSeek provider 适配器（OpenAI 兼容 Chat Completions，设计文档 §5.1）。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai
from openai import AsyncOpenAI

from app.config import Settings
from app.observability import get_logger

logger = get_logger("app.llm.deepseek")

RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRIES = 2


class LLMError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hit_tokens: int = 0


def _to_openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    for msg in messages:
        role = msg["role"]
        if role == "assistant" and msg.get("tool_calls"):
            converted.append(
                {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": tc["arguments"]},
                        }
                        for tc in msg["tool_calls"]
                    ],
                }
            )
        elif role == "tool":
            converted.append(
                {
                    "role": "tool",
                    "tool_call_id": msg["tool_call_id"],
                    "content": msg.get("content", ""),
                }
            )
        else:
            converted.append({"role": role, "content": msg.get("content") or ""})
    return converted


class DeepSeekProvider:
    """provider 无关的 LLMService 与 DeepSeek（OpenAI 兼容协议）之间的适配层。"""

    def __init__(self, settings: Settings) -> None:
        self._api_key = settings.deepseek_api_key
        self._base_url = settings.deepseek_base_url
        self._client: AsyncOpenAI | None = None
        if self._api_key:
            self._client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                timeout=httpx.Timeout(90.0, connect=10.0),
                max_retries=0,
            )

    @staticmethod
    def format_tools(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": schema["name"],
                    "description": schema["description"],
                    "parameters": schema["input_schema"],
                },
            }
            for schema in schemas
        ]

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        max_tokens: int = 16000,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LLMResponse:
        if self._client is None:
            raise LLMError("LLM_NOT_CONFIGURED", "未配置 DEEPSEEK_API_KEY")

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": _to_openai_messages(messages),
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            if tool_choice:
                kwargs["tool_choice"] = tool_choice
        if response_format:
            kwargs["response_format"] = response_format

        last_error: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = await self._client.chat.completions.create(**kwargs)
            except openai.RateLimitError as exc:
                last_error = exc
                await asyncio.sleep(_retry_delay(None, attempt))
                continue
            except openai.APITimeoutError as exc:
                last_error = exc
                await asyncio.sleep(_retry_delay(None, attempt))
                continue
            except openai.APIConnectionError as exc:
                last_error = exc
                await asyncio.sleep(_retry_delay(None, attempt))
                continue
            except openai.APIStatusError as exc:
                status = exc.status_code
                if status in RETRYABLE_STATUS:
                    last_error = exc
                    await asyncio.sleep(_retry_delay(exc.response.headers.get("retry-after"), attempt))
                    continue
                raise LLMError("LLM_REQUEST_REJECTED", f"模型请求被拒绝（HTTP {status}）") from exc
            except openai.OpenAIError as exc:
                raise LLMError("LLM_FAILED", f"模型调用失败: {type(exc).__name__}") from exc
            else:
                return _parse_response(resp)

        raise LLMError("LLM_UNAVAILABLE", f"模型服务暂时不可用: {type(last_error).__name__}")


def _retry_delay(retry_after: str | None, attempt: int) -> float:
    if retry_after:
        try:
            return min(max(float(retry_after), 0.0), 10.0)
        except ValueError:
            pass
    return min(0.5 * (2**attempt), 8.0)


def _parse_response(resp: Any) -> LLMResponse:
    if not resp.choices:
        raise LLMError("LLM_EMPTY_RESPONSE", "模型未返回任何候选")
    choice = resp.choices[0]
    message = choice.message
    if getattr(message, "refusal", None):
        raise LLMError("LLM_REFUSED", "模型拒绝回答")

    tool_calls: list[ToolCall] = []
    for tc in getattr(message, "tool_calls", None) or []:
        fn = tc.function
        if not fn or not fn.name:
            continue
        tool_calls.append(
            ToolCall(id=tc.id, name=fn.name, arguments=fn.arguments or "{}")
        )

    usage = resp.usage
    input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0) if usage else 0
    output_tokens = int(getattr(usage, "completion_tokens", 0) or 0) if usage else 0
    cache_hit_tokens = 0
    if usage is not None:
        extra = getattr(usage, "model_extra", None) or {}
        cache_hit_tokens = int(
            getattr(usage, "prompt_cache_hit_tokens", None)
            or extra.get("prompt_cache_hit_tokens")
            or 0
        )

    return LLMResponse(
        content=message.content,
        tool_calls=tool_calls,
        finish_reason=getattr(choice, "finish_reason", None),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_hit_tokens=cache_hit_tokens,
    )


def dump_tool_schema(schemas: list[dict[str, Any]]) -> str:
    return json.dumps(schemas, ensure_ascii=False, sort_keys=True)
