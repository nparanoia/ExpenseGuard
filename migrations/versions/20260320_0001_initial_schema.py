"""Initial ExpenseGuard enterprise baseline schema (SQLite / PostgreSQL / MySQL 8.0).

Revision ID: 20260320_0001
Revises:
Create Date: 2026-03-20 00:00:00
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

from backend.enterprise.models import Base

revision: str = "20260320_0001"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
