"""产品识别与竞品发现（同步编排，设计文档 §6.2 / §5.2）。"""

from __future__ import annotations

import re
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
    ProductQueryTranslation,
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
TRANSLATE_MAX_TOKENS = 512
MAX_QUERY_ALIASES = 5
# 与 API 请求模型（ProductInput / CompetitorInput）的长度上限保持一致
MAX_NAME_LEN = 80
MAX_CATEGORY_LEN = 100
MAX_ONE_LINER_LEN = 300
MAX_URL_LEN = 2048

# 中文输入（含中英混合）在检索英文官网前先转换为英文产品名
_CJK_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_URL_RE = re.compile(r"https?://", re.IGNORECASE)


@dataclass
class ResolveResult:
    candidates: list[ProductCandidate]
    needs_disambiguation: bool
    translated_query: str | None = None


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


def _needs_translation(query: str) -> bool:
    """包含中文且不含 URL 的输入需要先转换为英文产品名。"""
    return bool(_CJK_RE.search(query)) and not _URL_RE.search(query)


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
        raw = query.strip()
        translated_query: str | None = None
        aliases: list[str] = []
        if _needs_translation(raw):
            translated_query, aliases = await self._translate_query(raw, ctx)

        result = await self._run_resolve(
            self._build_resolve_message(raw, translated_query, aliases), ctx
        )
        if not result.candidates and translated_query:
            # 英文名未识别到时用原始输入再试一次，避免翻译偏差导致原本可识别的中文名失败
            logger.info("resolve_retry_original_query")
            result = await self._run_resolve(
                self._build_resolve_message(raw, None, []), ctx
            )

        candidates = [
            ProductCandidate(
                name=c.name.strip()[:MAX_NAME_LEN],
                website_url=c.website_url.strip(),
                category=c.category.strip()[:MAX_CATEGORY_LEN],
                one_liner=c.one_liner.strip()[:MAX_ONE_LINER_LEN],
                confidence=c.confidence,
            )
            for c in result.candidates
            if c.name.strip()
            and _is_http_url(c.website_url)
            and len(c.website_url.strip()) <= MAX_URL_LEN
        ][:5]

        if not candidates:
            logger.info(
                "resolve_empty",
                query=raw,
                translated_query=translated_query,
                aliases=aliases,
            )
            message = "未能识别该产品，请检查名称拼写或补充官网 URL"
            if translated_query:
                message = (
                    f"未能识别该产品（已将「{raw}」转换为英文「{translated_query}」），"
                    "请检查名称拼写或补充官网 URL"
                )
            raise AppError(
                ErrorCode.PRODUCT_NOT_IDENTIFIED,
                message,
                status_code=422,
            )

        needs_disambiguation = len(candidates) > 1 or candidates[0].confidence < CONFIDENCE_THRESHOLD
        return ResolveResult(
            candidates=candidates,
            needs_disambiguation=needs_disambiguation,
            translated_query=translated_query,
        )

    async def _translate_query(self, query: str, ctx: ToolContext) -> tuple[str | None, list[str]]:
        """把中文产品名转换为英文（及常见别名）；失败时返回 None 走原输入。"""
        try:
            result = await self._llm.structured(
                ProductQueryTranslation,
                load_prompt("translate_product_query"),
                query,
                purpose="translate_product_query",
                max_tokens=TRANSLATE_MAX_TOKENS,
                budget=ctx.budget,
            )
        except LLMError as exc:
            logger.warning("translate_query_failed", code=exc.code)
            return None, []

        english = result.english_name.strip()[:80]
        aliases: list[str] = []
        for alias in result.aliases:
            cleaned = alias.strip()[:80]
            if (
                cleaned
                and cleaned.lower() != english.lower()
                and cleaned not in aliases
            ):
                aliases.append(cleaned)
            if len(aliases) >= MAX_QUERY_ALIASES:
                break
        if not english:
            if not aliases:
                return None, []
            english = aliases.pop(0)
        if english.lower() == query.lower():
            return None, []
        logger.info("translate_query_done", query=query, english=english, aliases=aliases)
        return english, aliases

    @staticmethod
    def _build_resolve_message(
        query: str, translated_query: str | None, aliases: list[str]
    ) -> list[dict[str, str]]:
        content = f"请识别以下输入对应的软件产品：{query}"
        if translated_query:
            content += f"\n英文名称：{translated_query}"
            if aliases:
                content += f"（其他常见名称：{'、'.join(aliases)}）"
            content += "\n请优先使用英文名称检索官网。"
        return [{"role": "user", "content": content}]

    async def _run_resolve(
        self, messages: list[dict[str, str]], ctx: ToolContext
    ) -> ProductCandidateList:
        try:
            return await self._llm.tool_loop(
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
            candidate_name = candidate.name.strip()[:MAX_NAME_LEN]
            host = _host(url)
            if (
                not candidate_name
                or not _is_http_url(url)
                or len(url) > MAX_URL_LEN
                or not host
            ):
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
