"""
Recipe upload orchestration.

The upload path deliberately does as little as possible: validate, store the
blob, write a status row, enqueue. Everything expensive - parsing, metadata
extraction, embedding, indexing - happens in the worker, so the HTTP request
returns in the time of one blob write.

Order matters. The blob is written first, then the row, then the message. If
the process dies between any two steps the result is a recoverable
inconsistency (an orphan blob, or a row stuck in ``pending``) rather than a
queued message pointing at a blob that does not exist.
"""

from __future__ import annotations

import uuid

from config.settings import Settings
from cruds.recipe_document import RecipeDocumentCRUD
from models.recipe_document import IngestionStatus, RecipeDocument
from models.user import User
from observability.logger import logger
from rags.indexer import RecipeIndexer, safe_blob_name
from rags.ingestion_queue import IngestionMessage, QueueBackend
from rags.parsers import (
    IMAGE_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    UnsupportedFileType,
    sniff_extension,
)


class UploadTooLarge(ValueError):
    pass


class RecipeService:
    def __init__(
        self,
        *,
        crud: RecipeDocumentCRUD,
        indexer: RecipeIndexer,
        queue: QueueBackend,
        settings: Settings,
    ) -> None:
        self.crud = crud
        self.indexer = indexer
        self.queue = queue
        self.settings = settings

    async def accept_upload(
        self,
        *,
        user: User,
        filename: str,
        content: bytes,
        content_type: str | None,
        visibility: str = "private",
    ) -> RecipeDocument:
        """Validate, store and queue one file. Returns the status row."""
        if not content:
            raise UnsupportedFileType("File is empty")

        limit = self.settings.ingestion.max_upload_bytes
        if len(content) > limit:
            raise UploadTooLarge(
                f"File is {len(content) / 1_048_576:.1f} MB; the limit is "
                f"{limit / 1_048_576:.0f} MB"
            )

        # Reject an unsupported type now, at the point the user can act on it,
        # rather than letting the worker fail asynchronously.
        extension = sniff_extension(filename, content)

        # Same reasoning, for the one case the generic limit above does not
        # cover. A phone photo is routinely 3-8 MB, and OCR refuses anything
        # over `document_intelligence.max_bytes` - 4 MB on the free tier -
        # so an image between the two limits is accepted here, written to blob,
        # queued, and then guaranteed to fail in the worker. Everything needed
        # to know that is already in hand, so say so now.
        ocr_limit = self.settings.document_intelligence.max_bytes
        if extension in IMAGE_EXTENSIONS and len(content) > ocr_limit:
            raise UploadTooLarge(
                f"This photo is {len(content) / 1_048_576:.1f} MB and text can only be "
                f"read from images up to {ocr_limit / 1_048_576:.0f} MB. Take the photo "
                "again at a lower resolution, or upload the recipe as text."
            )

        safe_name = safe_blob_name(filename)
        blob_path = f"{user.id}/{safe_name}"

        await self.indexer.upload_blob(blob_path, content, content_type)

        # Re-uploading the same filename updates the existing row instead of
        # accumulating duplicates in the user's list.
        document = await self.crud.find_by_blob(blob_path)
        if document is not None and document.user_id == user.id:
            document.filename = filename
            document.content_type = content_type
            document.size_bytes = len(content)
            document.visibility = visibility
            document.status = IngestionStatus.PENDING.value
            document.attempts = 0
            document.error = None
            await self.crud.session.commit()
            await self.crud.session.refresh(document)
        else:
            document = await self.crud.create(
                {
                    "id": str(uuid.uuid4()),
                    "user_id": user.id,
                    "filename": filename,
                    "source_blob": blob_path,
                    "content_type": content_type,
                    "size_bytes": len(content),
                    "visibility": visibility,
                    "status": IngestionStatus.PENDING.value,
                }
            )

        try:
            await self.queue.send(
                IngestionMessage(
                    document_id=document.id,
                    user_id=str(user.id),
                    source_blob=blob_path,
                    filename=filename,
                    visibility=visibility,
                )
            )
        except Exception as exc:
            # The blob and row exist, so this is recoverable - but the user
            # must be told the file will not be indexed until it is requeued.
            logger.exception("Could not enqueue %s", document.id)
            await self.crud.mark_failed(
                document.id, f"Could not queue for indexing: {type(exc).__name__}"
            )
            await self.crud.session.refresh(document)
            return document

        logger.info("Queued %s for ingestion (%d bytes)", blob_path, len(content))
        return document

    async def requeue(self, document: RecipeDocument) -> RecipeDocument:
        """Retry a failed ingestion without re-uploading the file.

        The send is guarded for the same reason ``accept_upload``'s is, and the
        consequence of leaving it unguarded was worse here. The status is set to
        ``pending`` and committed first, so a send that then failed left a row
        that is *not* terminal with no queue message behind it - and
        ``/recipes/{id}/retry`` refuses a non-terminal document with a 409. The
        document was stuck in "Still in progress" for good, with no way back
        through the API short of deleting it and uploading the file again.
        Marking it failed returns it to a terminal state, which is the one that
        can be retried.
        """
        document.status = IngestionStatus.PENDING.value
        document.attempts = 0
        document.error = None
        await self.crud.session.commit()

        try:
            await self.queue.send(
                IngestionMessage(
                    document_id=document.id,
                    user_id=str(document.user_id),
                    source_blob=document.source_blob,
                    filename=document.filename,
                    visibility=document.visibility,
                )
            )
        except Exception as exc:
            logger.exception("Could not requeue %s", document.id)
            await self.crud.mark_failed(
                document.id, f"Could not queue for indexing: {type(exc).__name__}"
            )
            await self.crud.session.refresh(document)
            return document

        await self.crud.session.refresh(document)
        return document

    async def delete(self, document: RecipeDocument) -> int:
        """Remove the chunks, the blob and the row.

        Chunks go first: a row that still exists but whose chunks are gone is
        merely stale, whereas chunks with no row are invisible and
        undeletable through the API.
        """
        removed = await self.indexer.purge_document(
            document.id, document.source_blob, ocr_cache_blob=document.ocr_cache_blob
        )
        await self.crud.delete(document)
        logger.info("Deleted document %s (%d chunks)", document.id, removed)
        return removed

    @staticmethod
    def supported_extensions() -> tuple[str, ...]:
        return SUPPORTED_EXTENSIONS
