"""IP 处理：只保存不可逆的 HMAC-SHA256 哈希（设计文档 §7 / §8.2）。"""

from __future__ import annotations

import hmac
from hashlib import sha256


def hash_ip(ip: str, salt: str) -> str:
    return hmac.new(salt.encode("utf-8"), ip.encode("utf-8"), sha256).hexdigest()
