"""连续 5 次密码错误后锁定 15 分钟。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

LIMIT = 5
LOCK_MINUTES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def locked_message(row) -> str | None:
    if row is None or not row.locked_until:
        return None
    if _parse(row.locked_until) > _now():
        return "登录失败次数过多，账号已锁定 15 分钟"
    row.failed_count = 0
    row.locked_until = None
    return None


def ensure_guard(db, model, email: str):
    row = db.get(model, email)
    if row is None:
        row = model(email=email, failed_count=0, locked_until=None)
        db.add(row)
    return row


def record_failure(row) -> None:
    row.failed_count += 1
    if row.failed_count >= LIMIT:
        row.locked_until = (_now() + timedelta(minutes=LOCK_MINUTES)).isoformat()


def record_success(row) -> None:
    row.failed_count = 0
    row.locked_until = None
