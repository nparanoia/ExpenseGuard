"""数据库连接池与会话工厂（默认 SQLite WAL，按连接串自动启用 PostgreSQL / MySQL 8.0 连接池）。"""

from __future__ import annotations

import os
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


def make_engine(database_url: str):
    connect_args: dict[str, object] = {}
    kwargs: dict[str, object] = {}
    is_sqlite = database_url.startswith("sqlite")
    is_memory = ":memory:" in database_url

    if is_sqlite:
        raw = database_url.removeprefix("sqlite:///")
        if raw and not is_memory:
            Path(raw).parent.mkdir(parents=True, exist_ok=True)
        connect_args["check_same_thread"] = False
        connect_args["timeout"] = 15
    elif database_url.startswith(("postgresql", "mysql")):
        kwargs["pool_pre_ping"] = True
        kwargs["pool_size"] = int(os.environ.get("DB_POOL_SIZE", "10"))
        kwargs["max_overflow"] = int(os.environ.get("DB_MAX_OVERFLOW", "20"))
        kwargs["pool_recycle"] = 1800

    engine = create_engine(database_url, connect_args=connect_args, **kwargs)

    if is_sqlite and not is_memory:
        @event.listens_for(engine, "connect")
        def _configure_sqlite_pragmas(dbapi_conn, _connection_record) -> None:
            cursor = dbapi_conn.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
                cursor.execute("PRAGMA busy_timeout=15000")
            finally:
                cursor.close()

    return engine


def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)
