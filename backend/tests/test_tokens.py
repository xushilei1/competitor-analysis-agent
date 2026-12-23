"""令牌服务：熵、哈希、前缀、常量时间校验。"""

from __future__ import annotations

import hashlib

import pytest

from app.services import tokens


@pytest.mark.parametrize(
    ("generator", "min_chars"),
    [
        (tokens.generate_anon_session_token, 43),  # 32 bytes -> 43 chars
        (tokens.generate_job_token, 32),  # 24 bytes -> 32 chars
        (tokens.generate_access_token, 32),
        (tokens.generate_manage_token, 43),
    ],
)
def test_generators_have_expected_length_and_uniqueness(generator, min_chars: int) -> None:
    values = {generator() for _ in range(200)}
    assert len(values) == 200
    assert all(len(v) >= min_chars for v in values)


def test_hash_token_is_sha256_hex() -> None:
    token = "some-token-value"
    digest = tokens.hash_token(token)
    assert digest == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert len(digest) == 64


def test_token_prefix_is_first_8_chars() -> None:
    token = tokens.generate_job_token()
    assert tokens.token_prefix(token) == token[:8]
    assert len(tokens.token_prefix(token)) == tokens.TOKEN_PREFIX_LEN


def test_verify_token_accepts_only_matching_token() -> None:
    token = tokens.generate_access_token()
    expected = tokens.hash_token(token)

    assert tokens.verify_token(token, expected) is True
    assert tokens.verify_token(token + "x", expected) is False
    assert tokens.verify_token("", expected) is False
    assert tokens.verify_token(token, "") is False
    assert tokens.verify_token(token, "not-a-hash") is False


def test_anon_session_token_is_not_accepted_as_hash() -> None:
    token = tokens.generate_anon_session_token()
    assert tokens.verify_token(token, token) is False
