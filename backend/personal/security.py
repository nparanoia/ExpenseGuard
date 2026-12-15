"""个人端口令、独立域令牌和个人保存的绑定码加密。"""

from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet

from backend.shared.security import (
    decode_token as _decode_token,
    encode_token as _encode_token,
    hash_password,
    verify_password,
)

PERSONAL_ISSUER = "expenseguard-personal"
PERSONAL_AUDIENCE = "personal-api"


def encode_token(user_id: str, secret: str, minutes: int = 15) -> str:
    return _encode_token(
        user_id,
        secret,
        issuer=PERSONAL_ISSUER,
        audience=PERSONAL_AUDIENCE,
        minutes=minutes,
    )


def decode_token(token: str, secret: str) -> str | None:
    return _decode_token(
        token,
        secret,
        issuer=PERSONAL_ISSUER,
        audience=PERSONAL_AUDIENCE,
    )


def _fernet(secret: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt_code(code: str, secret: str) -> str:
    return _fernet(secret).encrypt(code.encode()).decode()


def decrypt_code(stored: str, secret: str) -> str:
    return _fernet(secret).decrypt(stored.encode()).decode()


__all__ = [
    "PERSONAL_AUDIENCE",
    "PERSONAL_ISSUER",
    "decode_token",
    "decrypt_code",
    "encode_token",
    "encrypt_code",
    "hash_password",
    "verify_password",
]
