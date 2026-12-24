"""产品识别与竞品发现服务（FR-001 / FR-002 服务逻辑）。"""

from __future__ import annotations

import json

import pytest

from app.config import Settings
from app.errors import AppError, ErrorCode
from app.llm.client import LLMService
from app.llm.providers.deepseek import LLMResponse
from app.services.products import ProductService
from app.tools.defaults import build_default_registry

from tests.test_llm_service import FakeProvider


@pytest.fixture
def settings() -> Settings:
    return Settings(_env_file=None, ip_hash_salt="test-salt", cookie_secure=False)  # type: ignore[call-arg]


def _service(settings: Settings, payload: dict) -> ProductService:
    provider = FakeProvider([LLMResponse(content=json.dumps(payload))])
    llm = LLMService(settings, provider)  # type: ignore[arg-type]
    return ProductService(settings, llm, build_default_registry(settings))


def _service_with(
    settings: Settings, responses: list[LLMResponse | Exception]
) -> tuple[ProductService, FakeProvider]:
    provider = FakeProvider(responses)
    llm = LLMService(settings, provider)  # type: ignore[arg-type]
    return ProductService(settings, llm, build_default_registry(settings)), provider


async def test_resolve_single_confident_candidate(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {
                    "name": "Notion",
                    "website_url": "https://www.notion.so",
                    "category": "协作工作区",
                    "one_liner": "All-in-one workspace",
                    "confidence": 0.95,
                }
            ]
        },
    )
    result = await service.resolve("Notion")
    assert result.needs_disambiguation is False
    assert len(result.candidates) == 1
    assert result.candidates[0].website_url == "https://www.notion.so"


async def test_resolve_multiple_candidates_needs_disambiguation(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {"name": "Mercury", "website_url": "https://mercury.com", "confidence": 0.9},
                {"name": "Mercury", "website_url": "https://mercury.io", "confidence": 0.8},
            ]
        },
    )
    result = await service.resolve("Mercury")
    assert result.needs_disambiguation is True
    assert len(result.candidates) == 2


async def test_resolve_low_confidence_needs_disambiguation(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {"name": "Obscure", "website_url": "https://obscure.example", "confidence": 0.5}
            ]
        },
    )
    result = await service.resolve("Obscure")
    assert result.needs_disambiguation is True


async def test_resolve_empty_raises_product_not_identified(settings: Settings) -> None:
    service = _service(settings, {"candidates": []})
    with pytest.raises(AppError) as exc_info:
        await service.resolve("asdkjhaskjdhasd")
    assert exc_info.value.code == ErrorCode.PRODUCT_NOT_IDENTIFIED
    assert exc_info.value.status_code == 422


async def test_resolve_filters_invalid_urls(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {"name": "Bad", "website_url": "javascript:alert(1)", "confidence": 0.9},
                {"name": "Good", "website_url": "https://good.example", "confidence": 0.9},
            ]
        },
    )
    result = await service.resolve("Good")
    assert [c.name for c in result.candidates] == ["Good"]


async def test_discover_filters_main_product_and_duplicates(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {"name": "Notion", "website_url": "https://www.notion.so/pricing", "reason": "self"},
                {"name": "Coda", "website_url": "https://coda.io", "reason": "同类文档协作"},
                {"name": "Coda dup", "website_url": "https://www.coda.io/home", "reason": "dup"},
                {"name": "Bad", "website_url": "not-a-url", "reason": "bad"},
                {"name": "ClickUp", "website_url": "https://clickup.com", "reason": "同类工作区"},
            ]
        },
    )
    candidates = await service.discover(
        {"name": "Notion", "website_url": "https://www.notion.so", "category": "协作"}
    )
    assert [c.name for c in candidates] == ["Coda", "ClickUp"]


async def test_resolve_translates_chinese_query_to_english(settings: Settings) -> None:
    feishu = {
        "candidates": [
            {
                "name": "Feishu",
                "website_url": "https://www.feishu.cn",
                "category": "协作办公",
                "one_liner": "一站式协作平台",
                "confidence": 0.95,
            }
        ]
    }
    service, provider = _service_with(
        settings,
        [
            LLMResponse(
                content=json.dumps({"english_name": "Feishu", "aliases": ["Lark"]})
            ),
            LLMResponse(content=json.dumps(feishu)),
        ],
    )
    result = await service.resolve("飞书")
    assert result.translated_query == "Feishu"
    assert [c.name for c in result.candidates] == ["Feishu"]
    assert len(provider.calls) == 2
    # 翻译调用使用独立 purpose 的提示词；识别调用同时带上中英文名称与别名
    assert "产品名称翻译助手" in provider.calls[0]["messages"][0]["content"]
    resolve_user = provider.calls[1]["messages"][1]["content"]
    assert "飞书" in resolve_user
    assert "Feishu" in resolve_user
    assert "Lark" in resolve_user


async def test_resolve_skips_translation_for_english_query(settings: Settings) -> None:
    service, provider = _service_with(
        settings,
        [
            LLMResponse(
                content=json.dumps(
                    {
                        "candidates": [
                            {"name": "Notion", "website_url": "https://www.notion.so", "confidence": 0.95}
                        ]
                    }
                )
            )
        ],
    )
    result = await service.resolve("Notion")
    assert result.translated_query is None
    assert len(provider.calls) == 1


async def test_resolve_skips_translation_for_chinese_with_url(settings: Settings) -> None:
    service, provider = _service_with(
        settings,
        [
            LLMResponse(
                content=json.dumps(
                    {
                        "candidates": [
                            {"name": "Feishu", "website_url": "https://www.feishu.cn", "confidence": 0.95}
                        ]
                    }
                )
            )
        ],
    )
    result = await service.resolve("飞书 https://www.feishu.cn")
    assert result.translated_query is None
    assert len(provider.calls) == 1


async def test_resolve_chinese_retries_original_query_when_english_not_identified(
    settings: Settings,
) -> None:
    feishu = {
        "candidates": [
            {"name": "Feishu", "website_url": "https://www.feishu.cn", "confidence": 0.9}
        ]
    }
    service, provider = _service_with(
        settings,
        [
            LLMResponse(content=json.dumps({"english_name": "Feishu", "aliases": []})),
            LLMResponse(content=json.dumps({"candidates": []})),
            LLMResponse(content=json.dumps(feishu)),
        ],
    )
    result = await service.resolve("飞书")
    assert [c.name for c in result.candidates] == ["Feishu"]
    assert len(provider.calls) == 3
    assert "英文名称" not in provider.calls[2]["messages"][1]["content"]


async def test_resolve_translation_failure_falls_back_to_original_query(
    settings: Settings,
) -> None:
    from app.llm.providers.deepseek import LLMError

    feishu = {
        "candidates": [
            {"name": "Feishu", "website_url": "https://www.feishu.cn", "confidence": 0.9}
        ]
    }
    service, provider = _service_with(
        settings,
        [
            LLMError("LLM_TIMEOUT", "timeout"),
            LLMResponse(content=json.dumps(feishu)),
        ],
    )
    result = await service.resolve("飞书")
    assert result.translated_query is None
    assert [c.name for c in result.candidates] == ["Feishu"]
    assert len(provider.calls) == 2


async def test_resolve_truncates_overlong_candidate_fields(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {
                    "name": "N" * 120,
                    "website_url": "https://long.example",
                    "category": "C" * 150,
                    "one_liner": "O" * 400,
                    "confidence": 0.9,
                }
            ]
        },
    )
    result = await service.resolve("LongProduct")
    candidate = result.candidates[0]
    assert len(candidate.name) == 80
    assert len(candidate.category) == 100
    assert len(candidate.one_liner) == 300


async def test_discover_truncates_overlong_competitor_name(settings: Settings) -> None:
    service = _service(
        settings,
        {
            "candidates": [
                {
                    "name": "C" * 120,
                    "website_url": "https://competitor.example",
                    "reason": "同类",
                }
            ]
        },
    )
    candidates = await service.discover({"name": "LongProduct", "website_url": "https://long.example"})
    assert len(candidates[0].name) == 80


async def test_resolve_maps_provider_error_to_upstream_unavailable(settings: Settings) -> None:
    from app.llm.providers.deepseek import LLMError

    provider = FakeProvider([LLMError("LLM_NOT_CONFIGURED", "no key")])
    llm = LLMService(settings, provider)  # type: ignore[arg-type]
    service = ProductService(settings, llm, build_default_registry(settings))
    with pytest.raises(AppError) as exc_info:
        await service.resolve("Notion")
    assert exc_info.value.code == ErrorCode.UPSTREAM_UNAVAILABLE
    assert exc_info.value.status_code == 503
