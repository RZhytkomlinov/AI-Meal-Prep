from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cruds.base import CRUDBase
from models.recipe_document import IngestionStatus, RecipeDocument


class RecipeDocumentCRUD(CRUDBase[RecipeDocument]):
    def __init__(self, session: AsyncSession) -> None:
        super().__init__(RecipeDocument, session)

    async def get_for_user(self, document_id: str, user_id: int) -> RecipeDocument | None:
        """Always scoped by user.

        Fetching by id alone and checking ownership afterwards is how one
        endpoint ends up leaking another user's document; the ownership check
        belongs in the query.
        """
        result = await self.session.execute(
            select(RecipeDocument).where(
                RecipeDocument.id == document_id, RecipeDocument.user_id == user_id
            )
        )
        return result.scalars().first()

    async def get_by_id(self, document_id: str) -> RecipeDocument | None:
        """Unscoped lookup, for the worker - which acts on behalf of no user."""
        return await self.session.get(RecipeDocument, document_id)

    async def list_for_user(
        self, user_id: int, *, skip: int = 0, limit: int = 50, status: str | None = None
    ) -> list[RecipeDocument]:
        stmt = select(RecipeDocument).where(RecipeDocument.user_id == user_id)
        if status:
            stmt = stmt.where(RecipeDocument.status == status)
        stmt = stmt.order_by(RecipeDocument.created_at.desc()).offset(skip).limit(limit)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def find_by_blob(self, source_blob: str) -> RecipeDocument | None:
        """Re-uploading the same filename should update one row, not add
        another - otherwise a user's list fills with duplicates."""
        result = await self.session.execute(
            select(RecipeDocument).where(RecipeDocument.source_blob == source_blob).limit(1)
        )
        return result.scalars().first()

    async def mark_processing(self, document_id: str) -> None:
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            .values(
                status=IngestionStatus.PROCESSING.value,
                attempts=RecipeDocument.attempts + 1,
                error=None,
            )
        )
        await self.session.commit()

    async def mark_reading(self, document_id: str) -> None:
        """OCR is about to run. Its own status because it is the one stage that
        routinely takes tens of seconds, and a client polling the row can say
        so rather than leaving a spinner to imply something has hung."""
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            .values(status=IngestionStatus.OCR.value)
        )
        await self.session.commit()

    async def record_ocr(
        self,
        document_id: str,
        *,
        pages: int,
        confidence: float | None,
        cache_blob: str | None,
    ) -> None:
        """What OCR read, written the moment it is known.

        Separate from ``mark_indexed`` because the two have different
        lifetimes: embedding can throttle and the index can reject a batch,
        and a document that is read and then fails to index still has a
        transcription sitting in blob. ``cache_blob`` is the only record of
        where - the cache is keyed on the file's content hash, which cannot be
        recomputed once the bytes are gone - so it has to survive the failure,
        or deleting the document later leaves the recipe's text behind.
        """
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            .values(ocr_pages=pages, ocr_confidence=confidence, ocr_cache_blob=cache_blob)
        )
        await self.session.commit()

    async def mark_indexed(
        self,
        document_id: str,
        *,
        chunk_count: int,
        recipe_count: int,
        title: str | None,
        ocr_pages: int,
        ocr_confidence: float | None,
        ocr_cache_blob: str | None,
    ) -> None:
        """Mark a document indexed, OCR facts included.

        The three OCR arguments are **required**, and used to default to
        ``0``/``None``/``None``. They are written unconditionally, so a caller
        that omitted them did not leave the columns alone - it overwrote
        whatever ``record_ocr`` had already written, including
        ``ocr_cache_blob``. That column is the only record of where the
        transcription lives: the cache is keyed on the file's content hash,
        which cannot be recomputed once the bytes are gone, so erasing it
        strands the recipe's full text in blob storage with nothing left to
        connect it to a deletion request - the exact failure ``record_ocr``
        exists to prevent. The one caller passes all three; required arguments
        are what stop the next one from not passing them.
        """
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            .values(
                status=IngestionStatus.INDEXED.value,
                chunk_count=chunk_count,
                recipe_count=recipe_count,
                title=title,
                ocr_pages=ocr_pages,
                ocr_confidence=ocr_confidence,
                ocr_cache_blob=ocr_cache_blob,
                error=None,
                indexed_at=datetime.now(UTC).replace(tzinfo=None),
            )
        )
        await self.session.commit()

    async def mark_failed(self, document_id: str, error: str) -> None:
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            # Truncated generously: this is the only record of why it failed.
            .values(status=IngestionStatus.FAILED.value, error=error[:4000])
        )
        await self.session.commit()

    async def mark_empty(self, document_id: str, reason: str) -> None:
        await self.session.execute(
            update(RecipeDocument)
            .where(RecipeDocument.id == document_id)
            .values(status=IngestionStatus.EMPTY.value, error=reason[:4000], chunk_count=0)
        )
        await self.session.commit()
