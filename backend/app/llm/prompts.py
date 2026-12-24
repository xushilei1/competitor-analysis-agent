"""提示词加载与版本号（设计文档 §5.3）。每次修改提示词内容须更新 PROMPT_VERSION。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PROMPT_VERSION = "v5"

_DIR = Path(__file__).resolve().parent
_PROMPTS_DIR = _DIR / "prompts"


@lru_cache(maxsize=None)
def load_prompt(name: str) -> str:
    path = _PROMPTS_DIR / f"{name}.md"
    if not path.is_file():
        raise FileNotFoundError(f"提示词不存在: {name}")
    return path.read_text(encoding="utf-8").strip()


@lru_cache(maxsize=1)
def load_feature_categories() -> tuple[str, ...]:
    """固定功能类目表（配置文件维护，设计文档 §5.2 / §6.4）。"""
    data = json.loads((_DIR / "feature_categories.json").read_text(encoding="utf-8"))
    return tuple(str(item) for item in data["categories"])
