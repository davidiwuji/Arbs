# db/base.py
from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase, MappedColumn


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""
    pass
