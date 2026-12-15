"""Refresh Token 签发、轮换、重放检测与吊销逻辑（无库连接）。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.shared.security import hash_refresh_token, new_refresh_token


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def issue_refresh_token(db: Session, model, user_id: str, *, days: int = 7) -> str:
    raw = new_refresh_token()
    now = _utcnow()
    db.add(
        model(
            id=str(uuid.uuid4()),
            user_id=user_id,
            token_hash=hash_refresh_token(raw),
            expires_at=(now + timedelta(days=days)).isoformat(),
            revoked=False,
            created_at=now.isoformat(),
        )
    )
    return raw


def rotate_refresh_token(db: Session, model, raw_token: str, *, days: int = 7) -> tuple[str, str] | None:
    token = (raw_token or "").strip()
    if not token:
        return None
    hashed = hash_refresh_token(token)
    row = db.scalars(select(model).where(model.token_hash == hashed)).first()
    if row is None:
        return None
    if row.revoked:
        # 命中已轮换或已登出吊销的令牌，视为重放，吊销该用户名下所有有效刷新令牌
        active_rows = db.scalars(
            select(model).where(model.user_id == row.user_id, model.revoked.is_(False))
        ).all()
        for active in active_rows:
            active.revoked = True
        return None
    if _parse(row.expires_at) <= _utcnow():
        row.revoked = True
        return None
    row.revoked = True
    new_raw = issue_refresh_token(db, model, row.user_id, days=days)
    return row.user_id, new_raw


def revoke_refresh_token(db: Session, model, raw_token: str) -> bool:
    token = (raw_token or "").strip()
    if not token:
        return False
    hashed = hash_refresh_token(token)
    row = db.scalars(select(model).where(model.token_hash == hashed)).first()
    if row is None:
        return False
    row.revoked = True
    return True
