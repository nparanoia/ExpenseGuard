"""企业库连接（复用 shared.db）。本地默认 SQLite，连接串可以换成 Postgres。"""

from __future__ import annotations

from backend.shared.db import make_engine, session_factory

__all__ = ["make_engine", "session_factory"]
