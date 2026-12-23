"""产品识别与竞品发现（同步编排，设计文档 §6.2 / §5.2）。"""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app.config import Settings
from app.errors import AppError, ErrorCode
from app.llm.client import LLMService
from app.llm.prompts import load_prompt
from app.llm.providers.deepseek import LLMError
from app.llm.schemas import (
    CompetitorCandidate,
    CompetitorCandidateList,
    ProductCandidate,
    ProductCandidateList,
)
from app.observability import get_logger
from app.tools.context import BudgetState, ToolContext
from app.tools.registry import ToolDef, ToolRegistry

logger = get_logger("app.services.products")

RESOLVE_TIMEOUT_S = 20.0
DISCOVER_TIMEOUT_S = 25.0
RESOLVE_MAX_TOOL_CALLS = 6
DISCOVER_MAX_TOOL_CALLS = 8
CONFIDENCE_THRESHOLD = 0.7
MAX_COMPETITOR_CANDIDATES = 5


@dataclass
class ResolveResult:
    candidates: list[ProductCandidate]
    needs_disambiguation: bool


def _host(url: str | None) -> str:
    if not url:
        return ""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _is_http_url(url: str | None) -> bool:
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


class ProductService:
    def __init__(
        self,
        settings: Settings,
        llm: LLMService,
        registry: ToolRegistry,
        cache=None,
    ) -> None:
        self._settings = settings
        self._llm = llm
        self._registry = registry
        self._cache = cache

    def _tools(self) -> list[ToolDef]:
        return [self._registry.get("search_web"), self._registry.get("fetch_page")]

    def _ctx(self, timeout_s: float) -> ToolContext:
        return ToolContext(
            deadline=time.time() + timeout_s,
            budget=BudgetState(limit_usd=self._settings.max_job_cost_usd),
            cache=self._cache,
        )

    async def resolve(self, query: str) -> ResolveResult:
        ctx = self._ctx(RESOLVE_TIMEOUT_S)
        messages = [{"role": "user", "content": f"请识别以下输入对应的软件产品：{query.strip()}"}]
        try:
            result = await self._llm.tool_loop(
                load_prompt("resolve_product"),
                messages,
                self._tools(),
                output_model=ProductCandidateList,
                purpose="resolve_product",
                max_tool_calls=RESOLVE_MAX_TOOL_CALLS,
                ctx=ctx,
            )
        except LLMError as exc:
            logger.warning("resolve_failed", code=exc.code)
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "产品识别服务暂时不可用，请稍后重试",
                status_code=503,
            ) from exc

        candidates = [
            ProductCandidate(
                name=c.name.strip(),
                website_url=c.website_url.strip(),
                category=c.category.strip(),
                one_liner=c.one_liner.strip(),
                confidence=c.confidence,
            )
            for c in result.candidates
            if c.name.strip() and _is_http_url(c.website_url)
        ][:5]

        if not candidates:
            raise AppError(
                ErrorCode.PRODUCT_NOT_IDENTIFIED,
                "未能识别该产品，请检查名称拼写或补充官网 URL",
                status_code=422,
            )

        needs_disambiguation = len(candidates) > 1 or candidates[0].confidence < CONFIDENCE_THRESHOLD
        return ResolveResult(candidates=candidates, needs_disambiguation=needs_disambiguation)

    async def discover(self, product: dict) -> list[CompetitorCandidate]:
        ctx = self._ctx(DISCOVER_TIMEOUT_S)
        name = str(product.get("name", ""))
        website_url = product.get("website_url")
        description = (
            f"主产品：{name}\n官网：{website_url or '未知'}\n"
            f"类别：{product.get('category') or '未知'}\n"
            f"一句话描述：{product.get('one_liner') or '未知'}\n"
            "请推荐 3–5 个直接竞品。"
        )
        messages = [{"role": "user", "content": description}]
        try:
            result = await self._llm.tool_loop(
                load_prompt("discover_competitors"),
                messages,
                self._tools(),
                output_model=CompetitorCandidateList,
                purpose="discover_competitors",
                max_tool_calls=DISCOVER_MAX_TOOL_CALLS,
                ctx=ctx,
            )
        except LLMError as exc:
            logger.warning("discover_failed", code=exc.code)
            raise AppError(
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "竞品发现服务暂时不可用，请稍后重试",
                status_code=503,
            ) from exc

        main_host = _host(website_url)
        seen_hosts: set[str] = set()
        seen_names: set[str] = set()
        cleaned: list[CompetitorCandidate] = []
        for candidate in result.candidates:
            url = candidate.website_url.strip()
            candidate_name = candidate.name.strip()
            host = _host(url)
            if not candidate_name or not _is_http_url(url) or not host:
                continue
            if main_host and (host == main_host or host.endswith("." + main_host)):
                continue  # 排除主产品自身
            normalized_name = candidate_name.lower()
            if host in seen_hosts or normalized_name in seen_names:
                continue
            seen_hosts.add(host)
            seen_names.add(normalized_name)
            cleaned.append(
                CompetitorCandidate(
                    name=candidate_name, website_url=url, reason=candidate.reason.strip()
                )
            )
            if len(cleaned) >= MAX_COMPETITOR_CANDIDATES:
                break
        return cleaned
