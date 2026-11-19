"""Declarative base and shared SQLAlchemy helpers."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from sqlalchemy import MetaData
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def enum_type(enum_cls: type[StrEnum], name: str) -> postgresql.ENUM:
    """Bind a Python enum to an existing native PostgreSQL enum type.

    Types are created once by the initial Alembic migration; table metadata
    references them with ``create_type=False`` so autogenerate never attempts a
    second ``CREATE TYPE``.
    """
    return postgresql.ENUM(
        enum_cls,
        name=name,
        create_type=False,
        values_callable=lambda cls: [member.value for member in cls],
    )


def jsonb_object() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=Any)  # type: ignore[arg-type]


ENUM_TYPES: dict[str, type[StrEnum]] = {}
