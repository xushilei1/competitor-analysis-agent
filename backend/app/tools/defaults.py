"""默认工具注册：M1 提供 search_web 与 fetch_page。"""

from __future__ import annotations

from app.config import Settings
from app.tools.fetch_page import FetchPageTool
from app.tools.fetch_reviews import FetchReviewsTool
from app.tools.fetch_social import FetchSocialTool
from app.tools.registry import ToolRegistry
from app.tools.search_web import SearchWebTool


def build_default_registry(settings: Settings) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(SearchWebTool(settings))
    registry.register(FetchPageTool(settings))
    registry.register(FetchReviewsTool(settings))
    registry.register(FetchSocialTool(settings))
    return registry
