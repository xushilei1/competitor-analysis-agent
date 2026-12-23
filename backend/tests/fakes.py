"""M2 集成测试用 Fake：工具（不发起外部请求）与按用途分发的确定性 LLM provider。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from app.llm.providers.deepseek import LLMResponse
from app.services import tokens as token_service
from app.tools.context import ToolContext
from app.tools.fetch_page import FetchPageInput, FetchedPage
from app.tools.fetch_reviews import FetchReviewsInput, FetchReviewsOutput, ReviewCollection
from app.tools.fetch_social import FetchSocialInput, FetchSocialOutput, SocialCollection
from app.tools.registry import ToolDef, ToolRegistry, ToolResult
from app.tools.search_web import SearchHit, SearchWebInput, SearchWebOutput


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class FakeSearchTool(ToolDef[SearchWebInput, SearchWebOutput]):
    def __init__(self) -> None:
        super().__init__(
            name="search_web",
            description="fake search",
            input_model=SearchWebInput,
            output_model=SearchWebOutput,
            timeout_s=5,
            max_retries=0,
        )

    async def run(self, ctx: ToolContext, params: SearchWebInput) -> ToolResult[SearchWebOutput]:
        product = params.query.replace(" pricing", "").replace(" official site", "").strip()
        slug = _slug(product)
        hit = SearchHit(
            title=f"{product} Pricing",
            url=f"https://{slug}.example/pricing",
            snippet="pricing page",
            rank=1,
        )
        return ToolResult.success(SearchWebOutput(hits=[hit]))


class FakeFetchTool(ToolDef[FetchPageInput, FetchedPage]):
    def __init__(self, *, fail_for: str | None = None) -> None:
        super().__init__(
            name="fetch_page",
            description="fake fetch",
            input_model=FetchPageInput,
            output_model=FetchedPage,
            timeout_s=5,
            max_retries=0,
        )
        self._fail_for = fail_for

    async def run(self, ctx: ToolContext, params: FetchPageInput) -> ToolResult[FetchedPage]:
        from app.tools.cache import build_cache_key

        key = build_cache_key(
            "fetch_page", {"url": params.url, "render_js": params.render_js}, "fake-v1"
        )
        if ctx.cache is not None and not ctx.force_refresh:
            entry = await ctx.cache.get(key)
            if entry is not None:
                try:
                    cached_page = FetchedPage.model_validate(entry.payload)
                    return ToolResult.success(cached_page, cached=True)
                except Exception:  # noqa: BLE001
                    pass

        is_pricing = "/pricing" in params.url
        if self._fail_for and self._fail_for in params.url:
            return ToolResult.failure("SOURCE_UNAVAILABLE", "simulated failure")
        markdown = (
            "# Pricing\n\nStarter $10 per user / month\n\nTeam $120 per user / year\n\n"
            "Features: real-time collaboration, API access, automation workflows"
            if is_pricing
            else "# Welcome\n\nProduct homepage: docs, databases, tasks, templates, AI features"
        )
        page = FetchedPage(
            url=params.url,
            final_url=params.url,
            status=200,
            title="Pricing" if is_pricing else "Home",
            markdown=markdown,
            content_hash=token_service.hash_token(markdown),
            fetched_at=datetime.now(timezone.utc),
        )
        if ctx.cache is not None:
            await ctx.cache.set(
                cache_key=key,
                tool_name="fetch_page",
                payload=page.model_dump(mode="json"),
                status="ok" if markdown.strip() else "no_data",
                fetched_at=page.fetched_at,
                ttl_s=3600,
                adapter_version="fake-v1",
            )
        return ToolResult.success(page)


class FakeReviewsTool(ToolDef[FetchReviewsInput, FetchReviewsOutput]):
    def __init__(self, *, unavailable: bool = False) -> None:
        super().__init__(
            name="fetch_reviews",
            description="fake reviews",
            input_model=FetchReviewsInput,
            output_model=FetchReviewsOutput,
            timeout_s=5,
            max_retries=0,
        )
        self._unavailable = unavailable

    async def run(self, ctx: ToolContext, params: FetchReviewsInput) -> ToolResult[FetchReviewsOutput]:
        now = datetime.now(timezone.utc)
        slug = _slug(params.product_name)
        if self._unavailable:
            collection = ReviewCollection(
                platform="g2", status="unavailable", fetched_at=now, error_code="SOURCE_UNAVAILABLE"
            )
        else:
            collection = ReviewCollection(
                platform="g2",
                status="ok",
                url=f"https://www.g2.com/products/{slug}/reviews",
                title=f"{params.product_name} Reviews",
                rating=4.5,
                review_count=1200,
                markdown=(
                    f"# {params.product_name} on G2\n4.5 out of 5\n1,200 reviews\n"
                    "Pros: flexible and easy to use. Cons: pricing is high."
                ),
                fetched_at=now,
            )
        return ToolResult.success(FetchReviewsOutput(collections=[collection]))


class FakeSocialTool(ToolDef[FetchSocialInput, FetchSocialOutput]):
    def __init__(self, *, only_x_unavailable: bool = False) -> None:
        super().__init__(
            name="fetch_social",
            description="fake social",
            input_model=FetchSocialInput,
            output_model=FetchSocialOutput,
            timeout_s=5,
            max_retries=0,
        )
        self._only_x_unavailable = only_x_unavailable

    async def run(self, ctx: ToolContext, params: FetchSocialInput) -> ToolResult[FetchSocialOutput]:
        now = datetime.now(timezone.utc)
        slug = _slug(params.product_name)
        collections = [
            SocialCollection(
                platform="reddit",
                status="ok",
                url=f"https://www.reddit.com/r/SaaS/search/?q={slug}",
                title=f"{params.product_name} discussion",
                mention_level="medium",
                markdown=f"# Reddit discussion about {params.product_name}\nMixed opinions on pricing and onboarding.",
                fetched_at=now,
            )
        ]
        if self._only_x_unavailable:
            collections.append(
                SocialCollection(
                    platform="x",
                    status="unavailable",
                    fetched_at=now,
                    error_code="NO_TOKEN",
                )
            )
        else:
            collections.append(
                SocialCollection(
                    platform="x",
                    status="ok",
                    url=f"https://x.com/search?q={slug}",
                    title="X recent posts",
                    mention_level="low",
                    markdown=f"# X posts about {params.product_name}\nUsers like the integrations.",
                    fetched_at=now,
                )
            )
        return ToolResult.success(FetchSocialOutput(collections=collections))


def fake_registry(fetch_tool: ToolDef | None = None, reviews_tool: ToolDef | None = None, social_tool: ToolDef | None = None) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(FakeSearchTool())
    registry.register(fetch_tool or FakeFetchTool())
    registry.register(reviews_tool or FakeReviewsTool())
    registry.register(social_tool or FakeSocialTool())
    return registry


def _source_ids(messages: list[dict[str, Any]]) -> list[str]:
    content = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "user")
    ids: list[str] = []
    for sid in re.findall(r'id="(S\d+)"', content):
        if sid not in ids:
            ids.append(sid)
    return ids


class ScriptedProvider:
    """按 system 提示内容分发确定性响应（pricing/features/reviews/social/narrative）。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    @staticmethod
    def format_tools(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return []

    async def chat(self, messages: list[dict[str, Any]], **kwargs: Any) -> LLMResponse:
        system = next((m.get("content") or "" for m in messages if m["role"] == "system"), "")
        all_text = "\n".join(m.get("content") or "" for m in messages)
        ids = _source_ids(messages)
        sid = ids[0] if ids else None
        cite = [sid, "S99"] if sid else ["S99"]

        if "定价" in system and "档位" in system:
            payload = {
                "plans": [
                    {
                        "plan_name": "Starter",
                        "price": 10,
                        "currency": "USD",
                        "billing_period": "month",
                        "unit": "seat",
                        "limits": "up to 10 users",
                        "trial": True,
                        "source_ids": cite,
                    },
                    {
                        "plan_name": "Team",
                        "price": 120,
                        "currency": "USD",
                        "billing_period": "year",
                        "unit": "seat",
                        "limits": None,
                        "trial": None,
                        "source_ids": cite,
                    },
                ],
                "notes": "fake",
            }
            purpose = "pricing"
        elif "功能特性抽取器" in system:
            a = sid or "S99"
            payload = {
                "features": [
                    {"name": "Real-time collaboration", "category": "Real-time Collaboration", "status": "supported", "source_ids": [a]},
                    {"name": "Databases", "category": "Databases & Structured Data", "status": "supported", "source_ids": [a]},
                    {"name": "Task boards", "category": "Task & Project Management", "status": "partial", "source_ids": [a]},
                    {"name": "API access", "category": "Integrations & API", "status": "supported", "source_ids": [a]},
                    {"name": "AI writing", "category": "AI Features", "status": "partial", "source_ids": [a]},
                    {"name": "SSO/SAML", "category": "Permissions & Security", "status": "supported", "source_ids": [a]},
                    # 无证据的功能 → 应被规范为 unknown
                    {"name": "Offline mode", "category": "Platform, Mobile & Offline", "status": "supported", "source_ids": []},
                ]
            }
            purpose = "features"
        elif "用户评论归纳器" in system:
            payload = {
                "rating": 4.5,
                "review_count": 1200,
                "pros": [
                    {"theme": "灵活易用", "excerpt": " ".join(["word"] * 30), "source_ids": cite},
                    {"theme": "模板丰富", "excerpt": "great templates", "source_ids": ["S99"]},
                ],
                "cons": [{"theme": "价格偏高", "excerpt": "pricing is high", "source_ids": cite}],
            }
            purpose = "reviews"
        elif "社交讨论归纳器" in system:
            payload = {
                "mention_level": "medium",
                "sentiment": "mixed",
                "topics": [
                    {"topic": "定价", "summary": "用户认为价格偏高", "source_ids": cite},
                ],
            }
            purpose = "social"
        elif "自定义分析维度抽取器" in system:
            a = sid or "S99"
            payload = {
                "data_sufficient": True,
                "findings": [
                    {"statement": "提供公开 REST API 并提供开发者文档", "source_ids": [a, "S99"]}
                ],
                "note": "",
            }
            purpose = "custom_dimension"
        elif "报告本地化翻译器" in system:
            match = re.search(r"</?untrusted_source[^>]*>\s*(\{.*\})\s*</untrusted_source>", all_text, re.DOTALL)
            source_payload = json.loads(match.group(1)) if match else {}
            overview_section = source_payload.get("overview") or {}
            overview_src = overview_section.get("summary") or overview_section
            translated = {
                "overview": {
                    "statement": f"EN: {overview_src.get('statement', '')}",
                    "claim_type": overview_src.get("claim_type", "fact"),
                    "citations": overview_src.get("citations", []),
                    "basis": overview_src.get("basis"),
                },
                "positioning": [
                    {
                        "scope_key": item.get("scope_key"),
                        "target_users": [f"EN: {u}" for u in item.get("target_users", [])],
                        "statement": f"EN: {item.get('statement', '')}",
                        "citations": item.get("citations", []),
                    }
                    for item in source_payload.get("positioning") or []
                ],
                "swot": [
                    {
                        "scope_key": item.get("scope_key"),
                        "strengths": [
                            {
                                "statement": f"EN: {c.get('statement', '')}",
                                "claim_type": c.get("claim_type", "fact"),
                                "citations": c.get("citations", []),
                                "basis": c.get("basis"),
                            }
                            for c in (item.get("strengths") or [])
                        ],
                        "weaknesses": [
                            {
                                "statement": f"EN: {c.get('statement', '')}",
                                "claim_type": c.get("claim_type", "fact"),
                                "citations": c.get("citations", []),
                                "basis": c.get("basis"),
                            }
                            for c in (item.get("weaknesses") or [])
                        ],
                    }
                    for item in source_payload.get("swot") or []
                ],
                "opportunities": [
                    {
                        "title": f"EN: {item.get('title', '')}",
                        "statement": f"EN: {item.get('statement', '')}",
                        "claim_type": item.get("claim_type", "inference"),
                        "citations": item.get("citations", []),
                        "basis": f"EN: {item['basis']}" if item.get("basis") else None,
                    }
                    for item in source_payload.get("opportunities") or []
                ],
                "feature_names": [
                    {"source": name, "translated": f"EN: {name}"}
                    for name in source_payload.get("feature_names") or []
                ],
                "review_themes": [
                    {"source": name, "translated": f"EN: {name}"}
                    for name in source_payload.get("review_themes") or []
                ],
                "social_topics": [
                    {
                        "source": item.get("topic", ""),
                        "translated": f"EN: {item.get('topic', '')}",
                        "translated_summary": f"EN: {item.get('summary', '')}",
                    }
                    for item in source_payload.get("social_topics") or []
                ],
            }
            payload = translated
            purpose = "localize_report"
        elif "竞品分析报告撰写者" in system:
            scope_keys: list[str] = []
            match = re.search(r'"scopes":\s*(\{[^}]*\})', all_text)
            if match:
                try:
                    scope_keys = list(json.loads(match.group(1)).keys())
                except ValueError:
                    scope_keys = []
            scope_keys = scope_keys or ["main", "c1"]
            listed_ids = []
            for candidate in re.findall(r"(S\d{2}) \| scope=", all_text):
                if candidate not in listed_ids:
                    listed_ids.append(candidate)
            a = listed_ids[0] if listed_ids else "S01"
            b = listed_ids[1] if len(listed_ids) > 1 else a
            payload = {
                "overview": {
                    "statement": "主产品与竞品在定价与协作能力上各有侧重。详见 https://evil.example/inject 之外的来源。",
                    "claim_type": "fact",
                    "citations": [a, b],
                },
                "positioning": [
                    {"scope_key": key, "target_users": ["产品团队"], "statement": f"{key} 面向协作团队。", "citations": [a]}
                    for key in scope_keys
                ],
                "swot": [
                    {
                        "scope_key": key,
                        "strengths": [
                            {"statement": f"{key} 优势 {i + 1}", "claim_type": "fact", "citations": [a]}
                            for i in range(3)
                        ],
                        "weaknesses": [
                            {"statement": f"{key} 劣势 {i + 1}", "claim_type": "fact", "citations": [b]}
                            for i in range(2)
                        ],
                    }
                    for key in scope_keys
                ],
                "opportunities": [
                    {
                        "title": "机会 1：强调透明定价",
                        "statement": "竞品价格偏高且不透明，可主打透明定价。",
                        "claim_type": "inference",
                        "citations": [a],
                        "basis": "基于评论中的定价抱怨",
                    },
                    {
                        "title": "机会 2：强化离线能力",
                        "statement": "多数产品未提及离线模式。",
                        "claim_type": "inference",
                        "citations": [b],
                        "basis": "功能矩阵显示未知",
                    },
                    {
                        "title": "机会 3：开放 API 生态",
                        "statement": "开放 API 可作为集成差异化。",
                        "claim_type": "inference",
                        "citations": [a, b],
                        "basis": "官网与定价页均提及 API",
                    },
                    {
                        "title": "机会 4：无效引用机会",
                        "statement": "这条引用了不存在的来源，应被校验器丢弃。",
                        "claim_type": "inference",
                        "citations": ["S99"],
                    },
                ],
            }
            purpose = "narrative"
        else:
            payload = {}
            purpose = "unknown"

        self.calls.append(purpose)
        return LLMResponse(
            content=json.dumps(payload, ensure_ascii=False),
            input_tokens=1000,
            output_tokens=500,
        )
