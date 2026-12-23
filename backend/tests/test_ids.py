"""UUIDv7 生成器。"""

from __future__ import annotations

import uuid

from app.utils.ids import uuid7


def test_uuid7_format_and_version_bits() -> None:
    value = uuid7()
    parsed = uuid.UUID(value)
    assert str(parsed) == value
    assert parsed.version == 7
    assert parsed.variant == uuid.RFC_4122


def test_uuid7_is_time_ordered_and_unique() -> None:
    values = [uuid7() for _ in range(2000)]
    assert len(set(values)) == len(values)
    parsed = [uuid.UUID(v) for v in values]
    # 同一进程内严格递增
    assert parsed == sorted(parsed)
