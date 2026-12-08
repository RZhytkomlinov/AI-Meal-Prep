"""
Upload tracking.

Ingestion is asynchronous - parsing a PDF, calling the model for metadata and
embedding thirty chunks takes seconds - so the upload request cannot wait for
it. This table is what the client polls, and what makes a failed ingestion
visible instead of a file that silently never appears in search.

The recipe *content* still lives in Blob (the file) and AI Search (the
chunks). This is only the record of the upload: who, what, where, and how it
went.
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from models.user import User


class IngestionStatus(enum.StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"
    # Parsed fine but produced no text worth indexing (an empty file, a scan).
    EMPTY = "empty"


class Visibility(enum.StrEnum):
    PRIVATE = "private"
    PUBLIC = "public"


class RecipeDocument(Base, TimestampMixin):
    __tablename__ = "recipe_document"
    __table_args__ = (
        # The common query is "my uploads, newest first".
        Index("ix_recipe_document_user_id_created_at", "user_id", "created_at"),
        # A worker claims pending rows; this keeps that scan cheap.
        Index("ix_recipe_document_status", "status"),
    )

    # A UUID rather than an autoincrement int: it is also the Search
    # ``document_id``, and chunk ids are derived from it, so it has to be
    # known before the row is flushed.
    id: Mapped[str] = mapped_column(String(36), primary_key=True)

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )

    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # Path within the blob container. Also the idempotency key: re-uploading
    # the same filename replaces the same blob and its chunks.
    source_blob: Mapped[str] = mapped_column(String(512), nullable=False)
    content_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, default=Visibility.PRIVATE.value
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=IngestionStatus.PENDING.value
    )

    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recipe_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Text, not String: a traceback-derived message can be long, and
    # truncating the one field that explains a failure is unhelpful.
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    user: Mapped[User] = relationship(back_populates="recipe_documents")

    @property
    def is_terminal(self) -> bool:
        return self.status in {
            IngestionStatus.INDEXED.value,
            IngestionStatus.FAILED.value,
            IngestionStatus.EMPTY.value,
        }

    def __repr__(self) -> str:
        return f"<RecipeDocument {self.id} {self.filename!r} {self.status}>"
