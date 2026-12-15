"""企业端口令、独立域令牌和绑定码哈希。"""

from __future__ import annotations

from backend.shared.security import (
    decode_token as _decode_token,
    encode_token as _encode_token,
    hash_binding,
    hash_password,
    verify_password,
)

ENTERPRISE_ISSUER = "expenseguard-enterprise"
ENTERPRISE_AUDIENCE = "enterprise-api"


def encode_token(user_id: str, secret: str, minutes: int = 15) -> str:
    return _encode_token(
        user_id,
        secret,
        issuer=ENTERPRISE_ISSUER,
        audience=ENTERPRISE_AUDIENCE,
        minutes=minutes,
    )


def decode_token(token: str, secret: str) -> str | None:
    return _decode_token(
        token,
        secret,
        issuer=ENTERPRISE_ISSUER,
        audience=ENTERPRISE_AUDIENCE,
    )


__all__ = [
    "ENTERPRISE_AUDIENCE",
    "ENTERPRISE_ISSUER",
    "decode_token",
    "encode_token",
    "hash_binding",
    "hash_password",
    "verify_password",
]
