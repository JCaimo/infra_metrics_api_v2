"""Envelopes de respuesta compartidos."""
from datetime import datetime, timezone
from typing import Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Meta(BaseModel):
    generated_at: datetime = Field(default_factory=_now)


class OffsetPagination(BaseModel):
    page: int
    page_size: int
    total: int
    total_pages: int


class CursorPagination(BaseModel):
    next_cursor: str | None = None
    has_more: bool = False
    page_size: int


class PagedResponse(BaseModel, Generic[T]):
    data: list[T]
    pagination: OffsetPagination
    meta: Meta = Field(default_factory=Meta)


class CursorResponse(BaseModel, Generic[T]):
    data: list[T]
    pagination: CursorPagination
    meta: Meta = Field(default_factory=Meta)


class SingleResponse(BaseModel, Generic[T]):
    data: T
    meta: Meta = Field(default_factory=Meta)
