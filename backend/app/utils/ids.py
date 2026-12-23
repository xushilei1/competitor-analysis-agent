"""UUIDv7 生成（RFC 9562）：时间有序，用作各表主键。"""

from __future__ import annotations

import secrets
import time
import uuid

_last_ms = -1
_last_rand_a = 0


def uuid7() -> str:
    """返回 UUIDv7 的字符串形式（小写、带连字符）。

    同一毫秒内通过递增 rand_a 保证严格有序（12 bit，溢出则借用下一毫秒）。
    """
    global _last_ms, _last_rand_a

    ms = time.time_ns() // 1_000_000
    if ms <= _last_ms:
        ms = _last_ms
        _last_rand_a += 1
        if _last_rand_a > 0xFFF:
            ms += 1
            _last_ms = ms
            _last_rand_a = 0
    else:
        _last_ms = ms
        _last_rand_a = secrets.randbits(12)

    rand_a = _last_rand_a
    rand_b = secrets.randbits(62)

    value = (ms & 0xFFFFFFFFFFFF) << 80
    value |= 0x7 << 76  # version 7
    value |= rand_a << 64
    value |= 0x2 << 62  # variant 10
    value |= rand_b

    return str(uuid.UUID(int=value))
