"""
The ingestion worker loop: parse, chunk, tag, embed and index queued uploads.

The process entry point is ``rags.worker``. The class lives here so that
``external_services`` can import it for the in-process mode without importing
the entry point, which imports ``external_services`` back.
"""

from __future__ import annotations

import asyncio
import contextlib

from config.clients import AzureClients
from config.database import Database
from config.settings import Settings
from cruds.recipe_document import RecipeDocumentCRUD
from observability.logger import get_logger
from observability.request_metadata import UNSET, reset_request_metadata, set_request_metadata
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.indexer import EmptyDocument, RecipeIndexer, UnsafeDocument
from rags.ingestion_queue import (
    IngestionMessage,
    QueueBackend,
    ReceivedMessage,
)
from rags.ocr import DocumentOcr, OcrNotPossible, OcrUnavailable
from rags.parsers import ParseError, UnsupportedFileType
from safety import ContentSafety

logger = get_logger("app.worker")

# Errors that mean "this file cannot be indexed, ever". No retry.
#
# ``OcrNotPossible`` is a ValueError and so already covered, but it is named
# here anyway: a 30-page scan on the free tier is the most likely permanent
# failure this pipeline will ever see, and reading the tuple should say so.
# ``OcrUnavailable`` is a RuntimeError - the deployment is short a resource
# rather than the file being wrong - but retrying it three times would not
# conjure the resource, so it is permanent too, and the message says which of
# the two it is.
# ``UnsafeDocument`` is likewise a ValueError and likewise named: the same
# bytes will be refused by moderation every time, so a retry only spends
# another record of the monthly allowance to reach the same answer.
# ``SafetyUnavailable`` is deliberately absent - it is a RuntimeError, so it
# lands in the transient branch and the message comes back, which is the right
# answer for a background job: nothing is indexed and no user is blocked.
PERMANENT_ERRORS = (
    UnsupportedFileType,
    ParseError,
    EmptyDocument,
    OcrNotPossible,
    OcrUnavailable,
    UnsafeDocument,
    ValueError,
)


class IngestionWorker:
    def __init__(
        self,
        *,
        queue: QueueBackend,
        clients: AzureClients,
        database: Database,
        settings: Settings,
        embedder: Embedder,
        extractor: MetadataExtractor,
        ocr: DocumentOcr | None = None,
        safety: ContentSafety | None = None,
    ) -> None:
        self.queue = queue
        self.clients = clients
        self.database = database
        self.settings = settings
        self.embedder = embedder
        self.extractor = extractor
        # None where Document Intelligence is unconfigured. The worker still
        # runs; an image upload fails its own row with a message naming the
        # missing endpoint.
        self.ocr = ocr
        self.safety = safety
        # Built on first use: ``require_search`` raises if Search is not
        # configured, which should fail a message, not the worker's startup.
        self._indexer: RecipeIndexer | None = None
        self._stop = asyncio.Event()

    def request_stop(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        logger.info("Ingestion worker started")
        while not self._stop.is_set():
            try:
                messages = await self.queue.receive(max_messages=4)
            except Exception:
                logger.exception("Could not read the queue; backing off")
                await self._sleep(5.0)
                continue

            if not messages:
                await self._sleep(self.settings.ingestion.poll_interval_seconds)
                continue

            for received in messages:
                if self._stop.is_set():
                    # Put it back rather than half-processing during shutdown.
                    await self.queue.abandon(received)
                    continue
                await self._handle(received)

        logger.info("Ingestion worker stopped")

    def _get_indexer(self) -> RecipeIndexer:
        if self._indexer is None:
            self._indexer = RecipeIndexer(
                self.clients.require_search(),
                self.clients.require_blob_container(),
                self.settings,
                self.embedder,
                self.extractor,
                ocr=self.ocr,
                safety=self.safety,
            )
        return self._indexer

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake immediately on shutdown."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _handle(self, received: ReceivedMessage) -> None:
        message = received.body
        # Ingestion is the one path with no HTTP request to inherit an id from,
        # so the document id becomes the correlation key: every line for one
        # upload, across however many retries, shares it.
        tokens = set_request_metadata(
            request_id=f"ingest-{message.document_id}",
            user_id=str(message.user_id or UNSET),
        )
        try:
            await self._ingest(received, message)
        finally:
            reset_request_metadata(tokens)

    async def _ingest(self, received: ReceivedMessage, message: IngestionMessage) -> None:
        logger.info("Ingesting %s (attempt %d)", message.source_blob, received.dequeue_count)

        async with self.database.session() as session:
            crud = RecipeDocumentCRUD(session)
            document = await crud.get_by_id(message.document_id)
            if document is None:
                # The row was deleted while queued; nothing to do.
                logger.warning("No row for document %s; dropping", message.document_id)
                await self.queue.complete(received)
                return

            if document.status == "indexed" and received.dequeue_count > 1:
                # A duplicate delivery of work that already succeeded.
                logger.info("Document %s already indexed; dropping", document.id)
                await self.queue.complete(received)
                return

            if received.dequeue_count > self.settings.ingestion.max_attempts:
                logger.error(
                    "Giving up on %s after %d attempts", document.id, received.dequeue_count
                )
                await crud.mark_failed(
                    document.id,
                    f"Ingestion failed after {received.dequeue_count} attempts. "
                    "The last error is in the worker logs.",
                )
                await self.queue.complete(received)
                return

            await crud.mark_processing(document.id)

            # Bound out so the callback below closes over a plain string
            # rather than over an ORM object whose session this block owns.
            document_id = document.id
            indexer = self._get_indexer()

            try:
                result = await indexer.index_document(
                    document_id=document.id,
                    user_id=str(document.user_id),
                    display_name=None,
                    filename=document.filename,
                    source_blob=document.source_blob,
                    visibility=document.visibility,
                    on_ocr_start=lambda: crud.mark_reading(document_id),
                    on_ocr_done=lambda result: crud.record_ocr(
                        document_id,
                        pages=result.page_count,
                        confidence=result.mean_confidence,
                        cache_blob=result.cache_blob,
                    ),
                )
            except EmptyDocument as exc:
                await crud.mark_empty(document.id, str(exc))
                await self.queue.complete(received)
                return
            except PERMANENT_ERRORS as exc:
                logger.warning("Permanent failure for %s: %s", document.id, exc)
                await crud.mark_failed(document.id, f"{type(exc).__name__}: {exc}")
                await self.queue.complete(received)
                return
            except Exception as exc:
                # Transient: let it come back.
                logger.exception("Transient failure for %s; will retry", document.id)
                await crud.mark_failed(document.id, f"{type(exc).__name__}: {exc}")
                await self.queue.abandon(received)
                return

            await crud.mark_indexed(
                document.id,
                chunk_count=result.chunk_count,
                recipe_count=result.recipe_count,
                title=result.title,
                ocr_pages=result.ocr_pages,
                ocr_confidence=result.ocr_confidence,
                ocr_cache_blob=result.ocr_cache_blob,
            )
            # The three OCR columns are written twice on the happy path - once
            # by `record_ocr` as soon as the text arrived, once here - with the
            # same values. That is deliberate: the early write is what survives
            # a failure between the two, and `IndexResult` carries the facts
            # anyway, so re-stating them costs nothing and keeps `mark_indexed`
            # a complete description of a finished document.

        await self.queue.complete(received)
        logger.info("Ingested %s: %d chunk(s)", message.document_id, result.chunk_count)


async def enqueue(queue: QueueBackend, message: IngestionMessage) -> None:
    await queue.send(message)
