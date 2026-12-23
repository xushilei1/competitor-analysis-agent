"""令牌生成、哈希与校验（设计文档 §8.1）。

服务端只保存 SHA-256 哈希与 8 位前缀；完整令牌只在生成时返回一次。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

# 令牌熵（字节）：设计文档 §8.1 / NFR-S4
ANON_SESSION_BYTES = 32  # 256 bit
JOB_TOKEN_BYTES = 24  # 192 bit
ACCESS_TOKEN_BYTES = 24  # 192 bit
MANAGE_TOKEN_BYTES = 32  # 256 bit

TOKEN_PREFIX_LEN = 8


def _generate(nbytes: int) -> str:
    return secrets.token_urlsafe(nbytes)


def generate_anon_session_token() -> str:
    return _generate(ANON_SESSION_BYTES)


def generate_job_token() -> str:
    return _generate(JOB_TOKEN_BYTES)


def generate_access_token() -> str:
    return _generate(ACCESS_TOKEN_BYTES)


def generate_manage_token() -> str:
    return _generate(MANAGE_TOKEN_BYTES)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_prefix(token: str) -> str:
    return token[:TOKEN_PREFIX_LEN]


def verify_token(token: str, expected_hash: str) -> bool:
    """常量时间比较，避免时序侧信道。"""
    if not token or not expected_hash:
        return False
    return hmac.compare_digest(hash_token(token), expected_hash)
