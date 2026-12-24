"""M2 工具：fetch_reviews / fetch_social（respx 模拟外部 HTTP，不访问真实网络）。"""

from __future__ import annotations

import httpx
import pytest
import respx

from app.config import Settings
from app.tools.context import ToolContext
from app.tools.fetch_reviews import (
    FetchReviewsInput,
    FetchReviewsTool,
    parse_rating_and_count,
)
from app.tools.fetch_social import FetchSocialInput, FetchSocialTool


@pytest.fixture
def settings() -> Settings:
    return Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        tavily_api_key="tavily-test",
        firecrawl_api_key="firecrawl-test",
        x_bearer_token="",
        cookie_secure=False,
    )


@pytest.fixture
def public_dns(monkeypatch):
    from app.tools import ssrf_guard

    async def _resolve(_host: str) -> list[str]:
        return ["93.184.216.34"]

    monkeypatch.setattr(ssrf_guard, "_resolve_host", _resolve)


@pytest.mark.parametrize(
    ("platform", "url", "product", "expected"),
    [
        ("g2", "https://www.g2.com/products/notion/reviews", "Notion", True),
        ("g2", "https://www.g2.com/products/monday-com/reviews", "Monday.com", True),
        ("g2", "https://www.g2.com/categories/knowledge-management/free", "Notion", False),
        ("g2", "https://learn.g2.com/obsidian-vs-notion", "Obsidian", False),
        ("g2", "https://ai.g2.com/product/superhuman-docs", "Coda", False),
        # 词边界：Coda 不应匹配 Codacy；Notion 不应匹配 Notion Apps
        ("g2", "https://www.g2.com/products/codacy/reviews", "Coda", False),
        ("g2", "https://www.g2.com/products/notionapps/reviews", "Notion", False),
        # 插件/附加产品与对比页应排除
        ("g2", "https://www.g2.com/products/tempo-custom-charts-for-confluence/reviews", "Confluence", False),
        ("g2", "https://www.g2.com/products/obsidian-security/competitors/alternatives", "Obsidian", False),
        ("g2", "https://www.g2.com/products/obsidian/reviews", "Obsidian", True),
        ("capterra", "https://www.capterra.com/p/186596/Notion/reviews", "Notion", True),
        ("capterra", "https://www.capterra.com/p/999999/OtherProduct", "Notion", False),
        ("capterra", "https://www.capterra.com/p/10023357/monday-service/reviews", "Monday.com", True),
        ("trustpilot", "https://ca.trustpilot.com/review/notion.so", "Notion", True),
        ("trustpilot", "https://www.trustpilot.com/categories/software", "Notion", False),
        ("producthunt", "https://www.producthunt.com/products/coda/reviews", "Coda", True),
        ("producthunt", "https://www.producthunt.com/products/other-tool", "Coda", False),
        # 长描述性产品名中的通用词（ultimate 等）不应命中其他产品
        ("capterra", "https://www.capterra.com/p/10017409/Ultimate-Auction-Pro", "Kiehl's Ultimate Strength Hand Salve", False),
        ("g2", "https://www.g2.com/products/ultimate-auction-pro/reviews", "Kiehl's Ultimate Strength Hand Salve", False),
        # 纯中文名且无官网标识：不能因无 ASCII token 就放行任意页面
        ("g2", "https://www.g2.com/products/anything/reviews", "护手霜", False),
    ],
)
def test_url_matches_platform_filters_wrong_pages(
    platform: str, url: str, product: str, expected: bool
) -> None:
    from app.tools.fetch_reviews import url_matches_platform

    assert url_matches_platform(platform, url, product) is expected


def test_trustpilot_url_matches_product_or_website_domain() -> None:
    from app.tools.fetch_reviews import url_matches_platform

    assert url_matches_platform(
        "trustpilot", "https://www.trustpilot.com/review/notion.so", "Notion", "https://www.notion.com"
    ) is True
    assert url_matches_platform(
        "trustpilot",
        "https://www.trustpilot.com/review/atlassian.com",
        "Confluence",
        "https://www.atlassian.com/software/confluence",
    ) is True
    assert url_matches_platform(
        "trustpilot", "https://www.trustpilot.com/review/electropc.uk", "Obsidian", "https://obsidian.md"
    ) is False


def test_url_matches_platform_cjk_falls_back_to_website_label() -> None:
    from app.tools.fetch_reviews import url_matches_platform

    assert (
        url_matches_platform(
            "g2", "https://www.g2.com/products/feishu/reviews", "飞书", "https://www.feishu.cn"
        )
        is True
    )
    assert (
        url_matches_platform(
            "g2", "https://www.g2.com/products/other/reviews", "飞书", "https://www.feishu.cn"
        )
        is False
    )


def test_app_matches_product_filters_unrelated_itunes_results() -> None:
    from app.tools.fetch_reviews import app_matches_product

    assert (
        app_matches_product(
            {"trackName": "Health Is in Your Hands"},
            "Kiehl's Ultimate Strength Hand Salve",
            "https://www.kiehls.com/body",
        )
        is False
    )
    assert (
        app_matches_product(
            {"trackName": "Kiehl's"},
            "Kiehl's Ultimate Strength Hand Salve",
            "https://www.kiehls.com/body",
        )
        is True
    )
    assert app_matches_product({"trackName": "Notion – Notes, Tasks, Wikis"}, "Notion") is True
    assert app_matches_product({"trackName": "飞书"}, "飞书") is True
    assert app_matches_product({"trackName": "无关应用"}, "飞书") is False


@respx.mock
async def test_fetch_reviews_app_store_skips_unrelated_app(
    settings: Settings, public_dns
) -> None:
    respx.get("https://itunes.apple.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "trackId": 111,
                        "trackName": "Health Is in Your Hands",
                        "trackViewUrl": "https://apps.apple.com/app/id111",
                        "averageUserRating": 4.9,
                        "userRatingCount": 500,
                    },
                    {
                        "trackId": 999001,
                        "trackName": "Acme Mobile",
                        "trackViewUrl": "https://apps.apple.com/app/id999001",
                        "averageUserRating": 4.7,
                        "userRatingCount": 88,
                    },
                ]
            },
        )
    )
    rss = respx.get(
        "https://itunes.apple.com/rss/customerreviews/id=999001/sortBy=mostRecent/json"
    ).mock(return_value=httpx.Response(200, json={"feed": {"entry": [{"title": {"label": "icon"}}]}}))

    result = await FetchReviewsTool(settings).run(
        ToolContext(),
        FetchReviewsInput(product_name="Acme", website="https://www.acme.com", platforms=["app_store"]),
    )
    assert result.ok and result.data is not None
    collection = result.data.collections[0]
    assert collection.status == "ok"
    assert collection.url == "https://apps.apple.com/app/id999001"
    assert collection.rating == 4.7
    assert rss.call_count == 1


@respx.mock
async def test_fetch_reviews_app_store_all_unrelated_is_no_data(
    settings: Settings, public_dns
) -> None:
    respx.get("https://itunes.apple.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "trackId": 111,
                        "trackName": "Health Is in Your Hands",
                        "trackViewUrl": "https://apps.apple.com/app/id111",
                    }
                ]
            },
        )
    )
    result = await FetchReviewsTool(settings).run(
        ToolContext(),
        FetchReviewsInput(
            product_name="Kiehl's Ultimate Strength Hand Salve",
            website="https://www.kiehls.com/body",
            platforms=["app_store"],
        ),
    )
    assert result.ok and result.data is not None
    assert result.data.collections[0].status == "no_data"
    assert result.data.collections[0].url is None


def test_parse_rating_and_count() -> None:
    assert parse_rating_and_count("Rated 4.5 out of 5 based on 1,234 reviews") == (4.5, 1234)
    assert parse_rating_and_count("4.8/5 · 230 ratings") == (4.8, 230)
    assert parse_rating_and_count("no numbers here") == (None, None)
    assert parse_rating_and_count("9.9 out of 5") == (None, None)


@respx.mock
async def test_fetch_reviews_g2_via_search_and_app_store_via_itunes(
    settings: Settings, public_dns
) -> None:
    tavily = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Acme Reviews | G2",
                        "url": "https://www.g2.com/products/acme/reviews",
                        "content": "Read reviews",
                    }
                ]
            },
        )
    )
    firecrawl = respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "# Acme on G2\n4.5 out of 5\n1,200 reviews\nPros: easy. Cons: pricey.",
                    "metadata": {
                        "title": "Acme Reviews | G2",
                        "sourceURL": "https://www.g2.com/products/acme/reviews",
                        "statusCode": 200,
                    },
                },
            },
        )
    )
    itunes_search = respx.get("https://itunes.apple.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "trackId": 999001,
                        "trackName": "Acme Mobile",
                        "trackViewUrl": "https://apps.apple.com/app/id999001",
                        "averageUserRating": 4.7,
                        "userRatingCount": 88,
                    }
                ]
            },
        )
    )
    itunes_rss = respx.get(
        "https://itunes.apple.com/rss/customerreviews/id=999001/sortBy=mostRecent/json"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "feed": {
                    "entry": [
                        {"title": {"label": "App icon"}},
                        {
                            "im:rating": {"label": "5"},
                            "title": {"label": "Great app"},
                            "content": {"label": "Love the integrations"},
                            "link": {"attributes": {"href": "https://itunes.apple.com/review1"}},
                        },
                    ]
                }
            },
        )
    )

    tool = FetchReviewsTool(settings)
    result = await tool.run(
        ToolContext(),
        FetchReviewsInput(product_name="Acme", platforms=["g2", "app_store"]),
    )

    assert result.ok and result.data is not None
    by_platform = {c.platform: c for c in result.data.collections}

    g2 = by_platform["g2"]
    assert g2.status == "ok"
    assert g2.rating == 4.5 and g2.review_count == 1200
    assert g2.url == "https://www.g2.com/products/acme/reviews"
    assert g2.title == "Acme Reviews | G2"

    app_store = by_platform["app_store"]
    assert app_store.status == "ok"
    assert app_store.rating == 4.7 and app_store.review_count == 88
    assert app_store.url == "https://apps.apple.com/app/id999001"
    assert len(app_store.samples) == 1
    assert app_store.samples[0].rating == 5.0
    assert app_store.samples[0].excerpt == "Love the integrations"

    # G2 走直接产品评论页（不再依赖搜索召回），因此不调用 Tavily；App Store 走 iTunes
    assert tavily.call_count == 0
    assert firecrawl.call_count == 1
    assert itunes_search.call_count == 1
    assert itunes_rss.call_count == 1


@respx.mock
async def test_fetch_reviews_g2_direct_delisted_is_no_data(settings: Settings, public_dns) -> None:
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "Sorry but Coda is no longer valid. Check out other products.",
                    "metadata": {
                        "title": "Web Design Software",
                        "sourceURL": "https://www.g2.com/products/coda/reviews",
                        "statusCode": 200,
                    },
                },
            },
        )
    )
    tavily = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    result = await FetchReviewsTool(settings).run(
        ToolContext(), FetchReviewsInput(product_name="Coda", platforms=["g2"])
    )
    assert result.ok and result.data is not None
    g2 = result.data.collections[0]
    assert g2.platform == "g2"
    assert g2.status == "no_data"
    assert tavily.call_count == 0  # 已明确下架，不再回退搜索误抓其他产品


@respx.mock
async def test_fetch_reviews_g2_falls_back_to_search_when_direct_unavailable(
    settings: Settings, public_dns
) -> None:
    firecrawl = respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        side_effect=[
            httpx.Response(200, json={"success": True, "data": {"markdown": "", "metadata": {"statusCode": 404}}}),
            httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "markdown": "# Acme Pro on G2" + chr(10) + "4.4 out of 5" + chr(10) + "300 reviews",
                        "metadata": {
                            "title": "Acme Pro Reviews | G2",
                            "sourceURL": "https://www.g2.com/products/acme-pro/reviews",
                            "statusCode": 200,
                        },
                    },
                },
            ),
        ]
    )
    tavily = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Acme Pro Reviews | G2",
                        "url": "https://www.g2.com/products/acme-pro/reviews",
                        "content": "Read reviews",
                    }
                ]
            },
        )
    )
    result = await FetchReviewsTool(settings).run(
        ToolContext(), FetchReviewsInput(product_name="Acme", platforms=["g2"])
    )
    assert result.ok and result.data is not None
    g2 = result.data.collections[0]
    assert g2.status == "ok"
    assert g2.rating == 4.4 and g2.review_count == 300
    assert g2.url == "https://www.g2.com/products/acme-pro/reviews"
    assert firecrawl.call_count == 2
    assert tavily.call_count >= 1


@respx.mock
async def test_fetch_reviews_marks_blocked_platform_unavailable(
    settings: Settings, public_dns
) -> None:
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"title": "Trustpilot", "url": "https://www.trustpilot.com/review/acme.example", "content": ""}
                ]
            },
        )
    )
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(403, json={"error": "blocked"})
    )
    tool = FetchReviewsTool(settings)
    # 避免测试内重试等待
    import app.tools._http as http_mod

    original_backoff = http_mod._backoff
    http_mod._backoff = lambda attempt, retry_after=None: 0.0  # type: ignore[assignment]
    try:
        result = await tool.run(
            ToolContext(),
            FetchReviewsInput(product_name="Acme", platforms=["trustpilot"]),
        )
    finally:
        http_mod._backoff = original_backoff

    assert result.ok and result.data is not None
    collection = result.data.collections[0]
    assert collection.platform == "trustpilot"
    assert collection.status == "unavailable"
    assert collection.error_code == "BLOCKED"


@respx.mock
async def test_fetch_reviews_no_results_is_no_data(settings: Settings, public_dns) -> None:
    # G2 直连产品页返回空内容 → 回退搜索也无结果 → no_data
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={"success": True, "data": {"markdown": "", "metadata": {"statusCode": 404}}},
        )
    )
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    result = await FetchReviewsTool(settings).run(
        ToolContext(), FetchReviewsInput(product_name="NoSuchProduct", platforms=["g2"])
    )
    assert result.ok and result.data is not None
    assert result.data.collections[0].status == "no_data"


@respx.mock
async def test_fetch_social_reddit_ok_and_x_unavailable_without_token(
    settings: Settings, public_dns
) -> None:
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {
                        "title": "Acme review thread",
                        "url": "https://www.reddit.com/r/SaaS/comments/abc/acme_review/",
                        "content": "Mixed thoughts on pricing",
                    }
                ]
            },
        )
    )
    respx.post("https://api.firecrawl.dev/v2/scrape").mock(
        return_value=httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "markdown": "# Acme review thread\nUsers say pricing is high but onboarding is smooth.",
                    "metadata": {"sourceURL": "https://www.reddit.com/r/SaaS/comments/abc/acme_review/", "statusCode": 200},
                },
            },
        )
    )

    result = await FetchSocialTool(settings).run(
        ToolContext(), FetchSocialInput(product_name="Acme")
    )

    assert result.ok and result.data is not None
    by_platform = {c.platform: c for c in result.data.collections}
    reddit = by_platform["reddit"]
    assert reddit.status == "ok"
    assert reddit.mention_level == "low"  # 1 条命中
    assert len(reddit.threads) == 1
    assert "onboarding is smooth" in reddit.markdown

    x = by_platform["x"]
    assert x.status == "unavailable"
    assert x.error_code == "NO_TOKEN"  # 未配置 X_BEARER_TOKEN，不发起请求
    assert x.mention_level == "unknown"


@respx.mock
async def test_fetch_social_reddit_oauth_api(public_dns) -> None:
    oauth_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        reddit_client_id="cid",
        reddit_client_secret="csecret",
        cookie_secure=False,
    )
    token_route = respx.post("https://www.reddit.com/api/v1/access_token").mock(
        return_value=httpx.Response(200, json={"access_token": "reddit-token", "token_type": "bearer"})
    )
    search_route = respx.get("https://oauth.reddit.com/search").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": {
                    "children": [
                        {
                            "data": {
                                "title": "Notion pricing is getting expensive",
                                "selftext": "Anyone else feel the Plus plan went up?",
                                "permalink": "/r/Notion/comments/abc/notion_pricing/",
                                "score": 120,
                                "num_comments": 45,
                                "subreddit": "Notion",
                                "created_utc": 1700000000,
                            }
                        },
                        {
                            "data": {
                                "title": "Best Notion templates for PMs",
                                "selftext": "",
                                "permalink": "/r/Notion/comments/def/templates/",
                                "score": 30,
                                "num_comments": 8,
                                "subreddit": "Notion",
                                "created_utc": 1700003600,
                            }
                        },
                    ]
                }
            },
        )
    )

    result = await FetchSocialTool(oauth_settings).run(
        ToolContext(), FetchSocialInput(product_name="Notion", platforms=["reddit"])
    )

    assert result.ok and result.data is not None
    reddit = result.data.collections[0]
    assert reddit.status == "ok"
    assert reddit.mention_level == "medium"  # 2 条帖子
    assert len(reddit.threads) == 2
    assert reddit.threads[0].url == "https://www.reddit.com/r/Notion/comments/abc/notion_pricing/"
    assert reddit.threads[0].score == 120.0
    assert "Notion pricing is getting expensive" in reddit.markdown
    assert token_route.called and search_route.called
    assert search_route.calls[0].request.headers["authorization"] == "Bearer reddit-token"
    assert search_route.calls[0].request.url.params["q"] == "Notion"


@respx.mock
async def test_fetch_social_reddit_oauth_failure_falls_back(public_dns) -> None:
    oauth_settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        reddit_client_id="cid",
        reddit_client_secret="csecret",
        tavily_api_key="tavily-test",
        firecrawl_api_key="firecrawl-test",
        cookie_secure=False,
    )
    respx.post("https://www.reddit.com/api/v1/access_token").mock(
        return_value=httpx.Response(401, json={"error": "invalid_client"})
    )
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    result = await FetchSocialTool(oauth_settings).run(
        ToolContext(), FetchSocialInput(product_name="Notion", platforms=["reddit"])
    )
    assert result.ok and result.data is not None
    reddit = result.data.collections[0]
    assert reddit.platform == "reddit"
    assert reddit.status == "no_data"  # OAuth 失败后回退到搜索，无结果


@respx.mock
async def test_fetch_social_x_with_token(public_dns) -> None:
    with_token = Settings(
        _env_file=None,  # type: ignore[call-arg]
        ip_hash_salt="test-salt",
        x_bearer_token="x-test-token",
        cookie_secure=False,
    )
    route = respx.get("https://api.x.com/2/tweets/search/recent").mock(
        return_value=httpx.Response(
            200,
            json={
                "data": [
                    {"id": "12345", "text": "Acme is great for docs", "public_metrics": {"like_count": 7}},
                    {"id": "12346", "text": "Acme pricing is high", "public_metrics": {"like_count": 2}},
                ]
            },
        )
    )
    result = await FetchSocialTool(with_token).run(
        ToolContext(), FetchSocialInput(product_name="Acme", platforms=["x"])
    )
    assert result.ok and result.data is not None
    x = result.data.collections[0]
    assert x.status == "ok"
    assert x.mention_level == "medium"  # 2 条
    assert len(x.threads) == 2
    assert x.threads[0].url == "https://x.com/i/web/status/12345"
    assert route.calls[0].request.headers["authorization"] == "Bearer x-test-token"
