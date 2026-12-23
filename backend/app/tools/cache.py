"""工具结果缓存（设计文档 §4.4，FR-017）。

Cache key：sha256(tool_name + canonical_json(normalized_params) + adapter_version)。
仅缓存 ok 与 no_data；命中缓存时保留原始 fetched_at。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import SourceCache

CACHEABLE_STATUSES = frozenset({"ok", "no_data"})


def build_cache_key(tool_name: str, params: dict[str, Any], adapter_version: str) -> str:
    canonical = json.dumps(
        params, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str
    )
    raw = f"{tool_name}:{canonical}:{adapter_version}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class CacheEntry:
    payload: dict[str, Any]
    status: str
    fetched_at: datetime


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class SourceCacheStore:
    """基于 `source_cache` 表的缓存读写。"""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def get(self, cache_key: str) -> CacheEntry | None:
        now = datetime.now(timezone.utc)
        async with self._sessionmaker() as session:
            row = await session.get(SourceCache, cache_key)
            if row is None:
                return None
            if _as_utc(row.expires_at) <= now:
                return None
            return CacheEntry(
                payload=row.payload_json, status=row.status, fetched_at=_as_utc(row.fetched_at)
            )

    async def set(
        self,
        *,
        cache_key: str,
        tool_name: str,
        payload: dict[str, Any],
        status: str,
        fetched_at: datetime,
        ttl_s: int,
        adapter_version: str,
    ) -> None:
        if status not in CACHEABLE_STATUSES:
            return
        expires_at = _as_utc(fetched_at) + timedelta(seconds=ttl_s)
        async with self._sessionmaker() as session:
            await session.merge(
                SourceCache(
                    cache_key=cache_key,
                    tool_name=tool_name,
                    payload_json=payload,
                    status=status,
                    fetched_at=fetched_at,
                    expires_at=expires_at,
                    adapter_version=adapter_version,
                )
            )
            await session.commit()
