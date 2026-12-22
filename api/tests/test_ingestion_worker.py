"""
The worker's failure classification, which is the substance of this pipeline.

A message can fail for two reasons that must never be treated alike:

* **The file is the problem** - unsupported type, a photo of nothing legible, a
  scan with more pages than the OCR tier will read. Retrying is pointless. The
  message is completed, the row is marked failed with a sentence the user can
  read, and the queue moves on.
* **We are the problem** - the embedding endpoint throttled, Search was briefly
  away, the OCR call timed out. Retrying is exactly right, so the message is
  abandoned and comes back.

Getting that wrong is expensive in both directions: a permanent failure
retried three times burns three OCR calls for a result that cannot change, and
a transient failure treated as permanent silently loses an upload.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from config.llm import ModelFactory
from cruds.recipe_document import RecipeDocumentCRUD
from models.recipe_document import IngestionStatus, RecipeDocument
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.ingestion_queue import IngestionMessage, ReceivedMessage
from rags.ingestion_worker import IngestionWorker
from rags.ocr import DocumentOcr
from rags.parsers import PARSERS, ParsedDocument
from tests.fakes import (
    FakeAnalyzeResult,
    FakeContainerClient,
    FakeDocumentIntelligenceClient,
    FakeEmbeddings,
    FakeOcrPage,
    FakeQueue,
    FakeSearchClient,
)

pytestmark = pytest.mark.asyncio

PHOTO = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64

OCR_LINES = [
    "Spaghetti Carbonara",
    "Ingredients",
    "400g spaghetti",
    "4 egg yolks",
    "Method",
    "Boil the pasta and combine off the heat.",
]


class OneSessionDatabase:
    """A ``Database`` stand-in that hands out the test's own SQLite session.

    The worker opens its session with ``async with self.database.session()``,
    which would close the session on exit; the test needs it afterwards to read
    the row back, so this yields without closing.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @asynccontextmanager
    async def session(self) -> AsyncGenerator[AsyncSession, None]:
        yield self._session


class RecordingQueue(FakeQueue):
    """Records which of complete/abandon the worker chose, which is the whole
    difference between a permanent and a transient failure."""

    def __init__(self) -> None:
        super().__init__()
        self.completed: list[Any] = []
        self.abandoned: list[Any] = []

    async def complete(self, received: Any) -> None:
        self.completed.append(received)

    async def abandon(self, received: Any) -> None:
        self.abandoned.append(received)


@pytest.fixture
def queue() -> RecordingQueue:
    return RecordingQueue()


@pytest.fixture
def search() -> FakeSearchClient:
    return FakeSearchClient()


@pytest.fixture
def container() -> FakeContainerClient:
    return FakeContainerClient()


@pytest.fixture
def ocr_client() -> FakeDocumentIntelligenceClient:
    return FakeDocumentIntelligenceClient(FakeAnalyzeResult([FakeOcrPage(OCR_LINES)]))


@pytest.fixture
async def user(user_service):
    return await user_service.get_or_create_user_from_sso({"sub": "uploader"})


@pytest.fixture(autouse=True)
def _no_extraction(monkeypatch, settings):
    monkeypatch.setattr(settings.ingestion, "extract_metadata", False)


class FakeClients:
    """The two accessors the worker actually uses off ``AzureClients``.

    A stand-in rather than a real one with fields swapped: ``AzureClients`` is
    a slotted dataclass whose ``require_*`` methods are read-only, and the
    worker only ever asks it for a search client and a blob container.
    """

    def __init__(self, search: Any, container: Any) -> None:
        self._search = search
        self._container = container

    def require_search(self) -> Any:
        return self._search

    def require_blob_container(self) -> Any:
        return self._container


def _worker(settings, queue, search, container, session, ocr=None) -> IngestionWorker:
    return IngestionWorker(
        queue=queue,
        clients=FakeClients(search, container),
        database=OneSessionDatabase(session),
        settings=settings,
        embedder=Embedder(settings, client=FakeEmbeddings(settings.llm.embedding_dimensions)),
        extractor=MetadataExtractor(settings, ModelFactory(settings)),
        ocr=ocr,
    )


async def _row(session: AsyncSession, user, *, filename: str, content: bytes, container):
    blob_path = f"{user.id}/{filename}"
    container.blobs[blob_path] = content
    crud = RecipeDocumentCRUD(session)
    return await crud.create(
        {
            "id": "doc-1",
            "user_id": user.id,
            "filename": filename,
            "source_blob": blob_path,
            "content_type": None,
            "size_bytes": len(content),
            "visibility": "private",
            "status": IngestionStatus.PENDING.value,
        }
    )


def _received(document: RecipeDocument, *, dequeue_count: int = 1) -> ReceivedMessage:
    return ReceivedMessage(
        body=IngestionMessage(
            document_id=document.id,
            user_id=str(document.user_id),
            source_blob=document.source_blob,
            filename=document.filename,
            visibility=document.visibility,
        ),
        receipt=object(),
        dequeue_count=dequeue_count,
    )


# --- the happy path, with and without pixels --------------------------------


async def test_a_text_upload_is_indexed_and_the_message_completed(
    settings, queue, search, container, session, user
):
    document = await _row(
        session,
        user,
        filename="carbonara.md",
        content=b"# Carbonara\n\n## Ingredients\n- 400g spaghetti\n- 4 eggs\n",
        container=container,
    )
    worker = _worker(settings, queue, search, container, session)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.INDEXED.value
    assert document.ocr_pages == 0
    assert len(queue.completed) == 1


async def test_a_photo_passes_through_ocr_and_lands_indexed(
    settings, queue, search, container, session, user, ocr_client
):
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.INDEXED.value
    assert document.title == "Spaghetti Carbonara"
    assert document.ocr_pages == 1
    assert document.ocr_confidence == pytest.approx(0.95)
    assert len(queue.completed) == 1


async def test_the_row_passes_through_the_ocr_status(
    settings, queue, search, container, session, user, ocr_client
):
    """Not cosmetic. Reading a photo takes tens of seconds, and a client
    polling a row stuck on `processing` cannot tell a slow read from a hang."""
    seen: list[str] = []
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)

    original = DocumentOcr.read

    async def record_then_read(self, content: bytes, **kwargs):
        row = await RecipeDocumentCRUD(session).get_by_id("doc-1")
        assert row is not None
        seen.append(row.status)
        return await original(self, content, **kwargs)

    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(DocumentOcr, "read", record_then_read)
        await worker._handle(_received(document))

    assert seen == [IngestionStatus.OCR.value]


async def test_a_retry_of_a_photo_does_not_re_bill_the_pages(
    settings, queue, search, container, session, user, ocr_client
):
    """The worker abandons a message on a transient failure and it comes back.
    Without the blob cache, every retry would read the same photo again."""
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    document.status = IngestionStatus.PENDING.value
    await session.commit()
    await worker._handle(_received(document, dequeue_count=2))

    assert len(ocr_client.calls) == 1


# --- failure classification -------------------------------------------------


async def test_a_photo_with_no_ocr_configured_fails_permanently(
    settings, queue, search, container, session, user
):
    """ "Needs OCR, and this deployment has none" cannot be fixed by retrying,
    so the message is completed rather than abandoned - and the row says which
    of the two problems it was."""
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    worker = _worker(settings, queue, search, container, session, ocr=None)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.FAILED.value
    assert "not configured" in (document.error or "")
    assert len(queue.completed) == 1
    assert queue.abandoned == []


async def test_a_scan_too_long_for_the_tier_fails_permanently(
    settings, queue, search, container, session, user, ocr_client, monkeypatch
):
    """F0 returns the first two pages of any request. Retrying a 30-page scan
    three times spends three calls to learn the same thing."""
    monkeypatch.setitem(PARSERS, ".pdf", lambda _content: ParsedDocument(text="", page_count=30))
    document = await _row(
        session, user, filename="cookbook.pdf", content=b"%PDF-1.7 scan", container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.FAILED.value
    assert "30 pages" in (document.error or "")
    assert ocr_client.calls == []
    assert len(queue.completed) == 1


async def test_a_photo_of_nothing_legible_is_empty_not_failed(
    settings, queue, search, container, session, user, ocr_client
):
    """`empty` rather than `failed`: the pipeline worked, the photograph did
    not, and the two deserve different messages."""
    ocr_client.result = FakeAnalyzeResult([FakeOcrPage([])])
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.EMPTY.value
    assert "focus" in (document.error or "")
    assert len(queue.completed) == 1


async def test_a_service_outage_is_retried_rather_than_recorded_as_the_users_fault(
    settings, queue, search, container, session, user, ocr_client
):
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr_client.error = RuntimeError("Document Intelligence is having a moment")
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))

    assert len(queue.abandoned) == 1
    assert queue.completed == []


async def test_a_message_past_the_attempt_limit_is_given_up_on(
    settings, queue, search, container, session, user
):
    document = await _row(
        session,
        user,
        filename="carbonara.md",
        content=b"# Carbonara\n- 4 eggs\n",
        container=container,
    )
    worker = _worker(settings, queue, search, container, session)

    await worker._handle(_received(document, dequeue_count=settings.ingestion.max_attempts + 1))
    await session.refresh(document)

    assert document.status == IngestionStatus.FAILED.value
    assert len(queue.completed) == 1


async def test_the_row_records_where_the_transcription_was_cached(
    settings, queue, search, container, session, user, ocr_client
):
    """So that deleting the document can delete the recipe's text too."""
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.ocr_cache_blob is not None
    assert document.ocr_cache_blob in container.blobs


async def test_a_scan_too_long_for_the_tier_never_reaches_the_ocr_status(
    settings, queue, search, container, session, user, ocr_client, monkeypatch
):
    """Refused before the row is announced as "reading your photo", so a client
    polling at the wrong moment never reports progress on a document that was
    turned away before anything was read."""
    monkeypatch.setitem(PARSERS, ".pdf", lambda _content: ParsedDocument(text="", page_count=30))
    document = await _row(
        session, user, filename="cookbook.pdf", content=b"%PDF-1.7 scan", container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    seen: list[str] = []
    original = RecipeDocumentCRUD.mark_reading

    async def record(self, document_id: str) -> None:
        seen.append(document_id)
        await original(self, document_id)

    monkeypatch.setattr(RecipeDocumentCRUD, "mark_reading", record)
    await worker._handle(_received(document))
    await session.refresh(document)

    assert seen == []
    assert document.status == IngestionStatus.FAILED.value


async def test_a_document_that_ocrs_then_fails_still_records_its_cache_path(
    settings, queue, search, container, session, user, ocr_client, monkeypatch
):
    """The hole the first fix left. Embedding can throttle and the index can
    reject a batch, and either leaves the transcription on disk - so a path
    recorded only on success means a document that read fine and failed later
    is deleted with the recipe's full text left behind, and no way to find it
    once the content hash has gone with the bytes."""

    async def reject(*_args, **_kwargs):
        raise RuntimeError("the index is having a moment")

    monkeypatch.setattr(search, "upload_documents", reject)
    document = await _row(
        session, user, filename="IMG_4013.jpg", content=PHOTO, container=container
    )
    ocr = DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)
    worker = _worker(settings, queue, search, container, session, ocr=ocr)

    await worker._handle(_received(document))
    await session.refresh(document)

    assert document.status == IngestionStatus.FAILED.value
    assert document.ocr_cache_blob is not None
    assert document.ocr_cache_blob in container.blobs
    assert document.ocr_pages == 1
