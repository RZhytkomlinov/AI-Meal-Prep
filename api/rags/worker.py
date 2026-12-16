"""
The ingestion worker.

Runs either as its own process (``python -m rags.worker``, which is what a
Container Apps job does) or as a background task inside the API when
``INGEST_USE_IN_PROCESS_QUEUE`` is on for local development.

Failure handling is the substance here. A message can fail for two very
different reasons and they must not be treated alike:

* **The file is the problem** - unsupported type, a scanned PDF with no text,
  an empty document. Retrying is pointless. The message is completed, the row
  is marked failed with a reason the user can read, and the queue moves on.
* **We are the problem** - the embedding endpoint throttled, Search was
  briefly unavailable, the process was killed. Retrying is exactly right, so
  the message is abandoned and reappears. After ``INGEST_MAX_ATTEMPTS``
  dequeues it is given up on, so one bad message cannot spin forever.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

from config.clients import AzureClients
from config.database import Database
from config.logger import get_logger
from config.settings import Settings, get_settings
from cruds.recipe_document import RecipeDocumentCRUD
from rags.embeddings import Embedder, build_embedder
from rags.extraction import MetadataExtractor, build_metadata_extractor
from rags.indexer import EmptyDocument, RecipeIndexer
from rags.ingestion_queue import (
    IngestionMessage,
    QueueBackend,
    ReceivedMessage,
    create_queue_backend,
)
from rags.parsers import ParseError, UnsupportedFileType

logger = get_logger("app.worker")

# Errors that mean "this file cannot be indexed, ever". No retry.
PERMANENT_ERRORS = (UnsupportedFileType, ParseError, EmptyDocument, ValueError)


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
    ) -> None:
        self.queue = queue
        self.clients = clients
        self.database = database
        self.settings = settings
        self.embedder = embedder
        self.extractor = extractor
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

    async def _sleep(self, seconds: float) -> None:
        """Sleep, but wake immediately on shutdown."""
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)

    async def _handle(self, received: ReceivedMessage) -> None:
        message = received.body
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

            indexer = RecipeIndexer(
                self.clients.require_search(),
                self.clients.require_blob_container(),
                self.settings,
                embedder=self.embedder,
                extractor=self.extractor,
            )

            try:
                result = await indexer.index_document(
                    document_id=document.id,
                    user_id=str(document.user_id),
                    display_name=None,
                    filename=document.filename,
                    source_blob=document.source_blob,
                    visibility=document.visibility,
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
            )

        await self.queue.complete(received)
        logger.info("Ingested %s: %d chunk(s)", message.document_id, result.chunk_count)


async def enqueue(queue: QueueBackend, message: IngestionMessage) -> None:
    await queue.send(message)


async def main() -> None:
    """Standalone entry point: ``python -m rags.worker``."""
    settings = get_settings()
    if not settings.sql.configured:
        raise SystemExit("Azure SQL is not configured; the worker needs it for status rows")

    clients = await AzureClients.create(settings)
    database = Database(settings.sql)
    queue = await create_queue_backend(settings)
    worker = IngestionWorker(
        queue=queue,
        clients=clients,
        database=database,
        settings=settings,
        embedder=build_embedder(settings),
        extractor=build_metadata_extractor(settings),
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            # Not available on Windows; Ctrl-C still raises KeyboardInterrupt.
            loop.add_signal_handler(sig, worker.request_stop)

    try:
        await worker.run()
    finally:
        await queue.aclose()
        await worker.embedder.aclose()
        await worker.extractor.aclose()
        await clients.aclose()
        await database.dispose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
