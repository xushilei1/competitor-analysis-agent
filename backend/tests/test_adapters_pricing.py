"""定价适配器：候选 URL 排序与价格信号识别。"""

from __future__ import annotations

from app.adapters.pricing import PricingAdapter, _candidate_rank, has_price_signals
from app.tools.context import ToolContext
from app.tools.registry import ToolDef, ToolRegistry, ToolResult
from app.tools.search_web import SearchHit, SearchWebInput, SearchWebOutput


class StubSearchTool(ToolDef[SearchWebInput, SearchWebOutput]):
    def __init__(self, hits: list[SearchHit]) -> None:
        super().__init__(
            name="search_web",
            description="stub",
            input_model=SearchWebInput,
            output_model=SearchWebOutput,
            timeout_s=5,
            max_retries=0,
        )
        self._hits = hits

    async def run(self, ctx: ToolContext, params: SearchWebInput) -> ToolResult[SearchWebOutput]:
        return ToolResult.success(SearchWebOutput(hits=self._hits))


async def test_candidate_urls_prefers_direct_pricing_and_filters_noise() -> None:
    hits = [
        SearchHit(url="https://help.coda.io/hc/en-us/articles/1-Billing-and-pricing-basics"),
        SearchHit(url="https://blog.coda.io/posts/pricing-update"),
        SearchHit(url="https://coda.io/pricing"),
        SearchHit(url="https://other.example/pricing"),
    ]
    registry = ToolRegistry()
    registry.register(StubSearchTool(hits))
    adapter = PricingAdapter(registry)

    urls = await adapter._candidate_urls(ToolContext(), "Coda", "coda.io")

    assert urls[0] == "https://coda.io/pricing"  # 直连优先
    assert "https://other.example/pricing" not in urls  # 站点限定搜索只保留同域
    # 帮助/博客类路径排在最后
    assert urls.index("https://help.coda.io/hc/en-us/articles/1-Billing-and-pricing-basics") > urls.index(
        "https://coda.io/pricing"
    )
    assert set(urls[-2:]) == {
        "https://help.coda.io/hc/en-us/articles/1-Billing-and-pricing-basics",
        "https://blog.coda.io/posts/pricing-update",
    }


def test_candidate_rank_penalizes_noise_segments() -> None:
    good = "https://coda.io/pricing"
    help_article = "https://help.coda.io/hc/en-us/articles/1-pricing"
    blog = "https://coda.io/blog/pricing"
    assert _candidate_rank(good, "coda.io") < _candidate_rank(help_article, "coda.io")
    assert _candidate_rank(help_article, "coda.io")[0] == 1  # noise 标记
    assert _candidate_rank(blog, "coda.io")[0] == 1


async def test_candidate_urls_prefers_product_subpath_pricing() -> None:
    hits = [
        SearchHit(url="https://www.atlassian.com/es/licensing/confluence"),
        SearchHit(url="https://www.atlassian.com/licensing/confluence"),
    ]
    registry = ToolRegistry()
    registry.register(StubSearchTool(hits))
    adapter = PricingAdapter(registry)

    urls = await adapter._candidate_urls(
        ToolContext(),
        "Confluence",
        "atlassian.com",
        "https://www.atlassian.com/software/confluence",
    )

    assert urls[0] == "https://www.atlassian.com/software/confluence/pricing"
    assert urls[1] == "https://atlassian.com/pricing"
    # 本地化/许可页（噪声）排在最后
    assert set(urls[2:]) == {
        "https://www.atlassian.com/es/licensing/confluence",
        "https://www.atlassian.com/licensing/confluence",
    }


def test_candidate_rank_penalizes_locale_paths() -> None:
    from app.adapters.pricing import _candidate_rank

    english = "https://www.atlassian.com/licensing/confluence"
    spanish = "https://www.atlassian.com/es/licensing/confluence"
    assert _candidate_rank(english, "atlassian.com")[0] == 1  # licensing 噪声
    assert _candidate_rank(spanish, "atlassian.com")[0] == 1


def test_has_price_signals() -> None:
    assert has_price_signals("Plus $10 per user / month")
    assert has_price_signals("Contact sales for pricing")
    assert has_price_signals("€12 billed annually")
    assert not has_price_signals("Welcome to our product homepage")
