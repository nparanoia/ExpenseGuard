"""给已经存在的库补上新增字段与复合索引（兼容 SQLite / PostgreSQL / MySQL 8.0+）。"""

from __future__ import annotations

import re
from contextlib import contextmanager

from sqlalchemy import inspect, text

_INDEX_STMT_RE = re.compile(
    r"^\s*CREATE\s+(UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z0-9_]+)\s+ON\s+([A-Za-z0-9_]+)\s*(\(.+)$",
    re.IGNORECASE | re.DOTALL,
)
_TEXT_DEFAULT_RE = re.compile(r"\s+DEFAULT\s+('[^']*'|\"[^\"]*\"|\S+)", re.IGNORECASE)
_ADVISORY_LOCK_KEY = 78945612


@contextmanager
def schema_advisory_lock(engine):
    """多副本并发启动时用数据库咨询锁串行化 DDL/建表/Seed，避免 Postgres pg_type 竞态冲突。"""
    dialect_name = engine.dialect.name if engine.dialect is not None else "sqlite"
    if dialect_name == "postgresql":
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
            try:
                yield
            finally:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _ADVISORY_LOCK_KEY})
        return
    if dialect_name == "mysql":
        with engine.connect() as conn:
            conn.execute(text("SELECT GET_LOCK('expenseguard_schema', 30)"))
            try:
                yield
            finally:
                conn.execute(text("SELECT RELEASE_LOCK('expenseguard_schema')"))
        return
    yield


def safe_create_all(engine, metadata) -> None:
    """带数据库级分布式咨询锁的幂等 create_all。"""
    with schema_advisory_lock(engine):
        metadata.create_all(engine)


def _normalize_column_ddl(dialect_name: str, ddl: str) -> str:
    """MySQL 不允许 TEXT 列声明 DEFAULT 字面量，自动剥离以便平滑迁移。"""
    clean = ddl.strip()
    if dialect_name == "mysql" and clean.upper().startswith("TEXT"):
        clean = _TEXT_DEFAULT_RE.sub("", clean)
    return clean


def ensure_columns(engine, specs: list[tuple[str, str, str]]) -> None:
    inspector = inspect(engine)
    dialect_name = engine.dialect.name if engine.dialect is not None else "sqlite"
    with engine.begin() as conn:
        for table, column, ddl in specs:
            if not inspector.has_table(table):
                continue
            names = {item["name"] for item in inspector.get_columns(table)}
            if column not in names:
                safe_ddl = _normalize_column_ddl(dialect_name, ddl)
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {safe_ddl}"))


def ensure_indexes(engine, statements: list[str]) -> None:
    """幂等创建复合索引：通过 SQLAlchemy Inspector 探测跳过已存在索引，兼容 MySQL / PostgreSQL / SQLite。"""
    if not statements:
        return
    inspector = inspect(engine)
    existing_by_table: dict[str, set[str]] = {}
    with engine.begin() as conn:
        for stmt in statements:
            match = _INDEX_STMT_RE.match(stmt)
            if not match:
                conn.execute(text(stmt))
                continue
            unique_kw, idx_name, table_name, cols_clause = match.groups()
            if not inspector.has_table(table_name):
                continue
            existing = existing_by_table.get(table_name)
            if existing is None:
                existing = {str(idx.get("name") or "") for idx in inspector.get_indexes(table_name)}
                existing_by_table[table_name] = existing
            if idx_name in existing:
                continue
            unique_prefix = "UNIQUE " if unique_kw else ""
            conn.execute(text(f"CREATE {unique_prefix}INDEX {idx_name} ON {table_name} {cols_clause.strip()}"))
            existing.add(idx_name)
