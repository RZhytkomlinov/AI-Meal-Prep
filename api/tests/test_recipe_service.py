"""
Upload acceptance and deletion.

What matters here is the ordering and the failure modes: the blob is written
before the row, the row before the message, and a queue failure leaves a
visible record rather than a file that silently never gets indexed.
"""

from __future__ import annotations

import inspect

import pytest

from config.llm import ModelFactory
from cruds.recipe_document import RecipeDocumentCRUD
from models.recipe_document import IngestionStatus, RecipeDocument
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.indexer import RecipeIndexer
from rags.parsers import ParseError, UnsupportedFileType
from services.recipe_service import RecipeService, UploadTooLarge
from tests.fakes import FakeContainerClient, FakeQueue, FakeSearchClient

RECIPE = b"# Carbonara\n\n## Ingredients\n- 400g spaghetti\n- 4 egg yolks\n"


@pytest.fixture
async def user(user_service):
    return await user_service.get_or_create_user_from_sso({"sub": "uploader"})


@pytest.fixture
def container() -> FakeContainerClient:
    return FakeContainerClient()


@pytest.fixture
def queue() -> FakeQueue:
    return FakeQueue()


@pytest.fixture
def service(session, container, queue, settings) -> RecipeService:
    return RecipeService(
        crud=RecipeDocumentCRUD(session),
        indexer=RecipeIndexer(
            FakeSearchClient(),
            container,
            settings,
            Embedder(settings),
            MetadataExtractor(settings, ModelFactory(settings)),
        ),
        queue=queue,
        settings=settings,
    )


async def test_upload_stores_the_blob_and_queues_the_work(service, user, container, queue):
    document = await service.accept_upload(
        user=user,
        filename="carbonara.md",
        content=RECIPE,
        content_type="text/markdown",
    )

    assert document.status == IngestionStatus.PENDING.value
    assert document.source_blob == f"{user.id}/carbonara.md"
    assert container.blobs[document.source_blob] == RECIPE
    assert len(queue.sent) == 1
    assert queue.sent[0].document_id == document.id


async def test_upload_does_not_index_inline(service, user):
    """The request must return before parsing and embedding, not after."""
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    assert document.chunk_count == 0
    assert document.indexed_at is None


async def test_blob_path_is_scoped_to_the_user(service, user):
    document = await service.accept_upload(
        user=user, filename="x.md", content=RECIPE, content_type=None
    )
    assert document.source_blob.startswith(f"{user.id}/")


async def test_path_traversal_cannot_escape_the_user_prefix(service, user):
    document = await service.accept_upload(
        user=user, filename="../../etc/passwd.md", content=RECIPE, content_type=None
    )
    assert document.source_blob == f"{user.id}/passwd.md"


async def test_reupload_updates_the_same_row(service, user, queue):
    """Otherwise a user's list fills with duplicates of the same file."""
    first = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    second = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE + b"- pepper\n", content_type=None
    )

    assert first.id == second.id
    assert second.status == IngestionStatus.PENDING.value
    assert len(queue.sent) == 2


async def test_reupload_resets_a_previous_failure(service, user, session):
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    await RecipeDocumentCRUD(session).mark_failed(document.id, "boom")

    again = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    assert again.status == IngestionStatus.PENDING.value
    assert again.error is None
    assert again.attempts == 0


async def test_oversized_upload_is_rejected(service, user, settings, monkeypatch):
    monkeypatch.setattr(settings.ingestion, "max_upload_bytes", 10)
    with pytest.raises(UploadTooLarge):
        await service.accept_upload(
            user=user, filename="big.md", content=b"x" * 100, content_type=None
        )


async def test_unsupported_type_is_rejected_before_storing(service, user, container):
    """Rejected at the point the user can act on it, rather than failing
    asynchronously in the worker."""
    with pytest.raises(UnsupportedFileType):
        await service.accept_upload(
            user=user, filename="budget.xlsx", content=b"\x00\x01binary", content_type=None
        )
    assert container.blobs == {}


async def test_a_photo_is_accepted_and_queued(service, user, container, queue):
    """The upload path does not care that this one will need OCR - that is the
    worker's business. What matters here is that a phone photo is no longer
    refused at the door, which is where this feature used to end."""
    document = await service.accept_upload(
        user=user,
        filename="IMG_4013.jpg",
        content=b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64,
        content_type="image/jpeg",
    )

    assert document.status == "pending"
    assert container.blobs
    assert len(queue.sent) == 1


async def test_a_file_named_as_a_photo_that_is_not_one_is_refused(service, user, container):
    """Storing it would spend a page of the free monthly allowance on a file
    that holds no picture."""
    with pytest.raises(ParseError, match="not an image"):
        await service.accept_upload(
            user=user,
            filename="recipe.png",
            content=b"plain text, no PNG header",
            content_type=None,
        )
    assert container.blobs == {}


async def test_empty_upload_is_rejected(service, user):
    with pytest.raises(UnsupportedFileType):
        await service.accept_upload(user=user, filename="empty.md", content=b"", content_type=None)


async def test_a_queue_failure_is_recorded_not_swallowed(session, user, container, settings):
    """The blob and row exist, so this is recoverable - but the user must be
    told the file will not be indexed until it is requeued."""
    service = RecipeService(
        crud=RecipeDocumentCRUD(session),
        indexer=RecipeIndexer(
            FakeSearchClient(),
            container,
            settings,
            Embedder(settings),
            MetadataExtractor(settings, ModelFactory(settings)),
        ),
        queue=FakeQueue(fail_on_send=True),
        settings=settings,
    )

    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    assert document.status == IngestionStatus.FAILED.value
    assert "queue" in (document.error or "").lower()


async def test_requeue_resets_status_and_sends_again(service, user, queue, session):
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    await RecipeDocumentCRUD(session).mark_failed(document.id, "transient")
    await session.refresh(document)

    requeued = await service.requeue(document)
    assert requeued.status == IngestionStatus.PENDING.value
    assert requeued.error is None
    assert len(queue.sent) == 2


async def test_delete_removes_chunks_blob_and_row(session, user, container, settings, queue):
    crud = RecipeDocumentCRUD(session)
    search = FakeSearchClient(documents=[{"id": "d_0", "document_id": "d"}])
    service = RecipeService(
        crud=crud,
        indexer=RecipeIndexer(
            search,
            container,
            settings,
            Embedder(settings),
            MetadataExtractor(settings, ModelFactory(settings)),
        ),
        queue=queue,
        settings=settings,
    )

    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    blob_path = document.source_blob

    removed = await service.delete(document)
    assert removed == 1
    assert blob_path not in container.blobs
    assert await crud.get_for_user(document.id, user.id) is None


# --- ownership scoping -----------------------------------------------------


async def test_documents_are_only_visible_to_their_owner(session, user, user_service, service):
    """Fetching by id alone and checking ownership afterwards is how an
    endpoint leaks another user's document."""
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    other = await user_service.get_or_create_user_from_sso({"sub": "someone-else"})

    crud = RecipeDocumentCRUD(session)
    assert await crud.get_for_user(document.id, user.id) is not None
    assert await crud.get_for_user(document.id, other.id) is None


async def test_list_is_scoped_and_filterable(session, user, user_service, service):
    await service.accept_upload(user=user, filename="a.md", content=RECIPE, content_type=None)
    await service.accept_upload(user=user, filename="b.md", content=RECIPE, content_type=None)
    other = await user_service.get_or_create_user_from_sso({"sub": "other"})

    crud = RecipeDocumentCRUD(session)
    assert len(await crud.list_for_user(user.id)) == 2
    assert await crud.list_for_user(other.id) == []
    assert len(await crud.list_for_user(user.id, status="pending")) == 2
    assert await crud.list_for_user(user.id, status="indexed") == []


async def test_a_photo_over_the_ocr_limit_is_refused_at_upload(
    service, user, container, settings, monkeypatch
):
    """A phone photo is routinely 3-8 MB and OCR refuses anything over 4 MB on
    the free tier, so an image between the generic 10 MB upload cap and that
    one used to be accepted, stored, queued, and then guaranteed to fail in the
    worker - the asynchronous failure the check above it exists to avoid.
    Everything needed to know that is in hand at upload time."""
    monkeypatch.setattr(settings.document_intelligence, "max_bytes", 1024)

    with pytest.raises(UploadTooLarge, match="read from images"):
        await service.accept_upload(
            user=user,
            filename="IMG_4013.jpg",
            content=b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 4096,
            content_type="image/jpeg",
        )

    assert container.blobs == {}


async def test_a_text_file_is_not_held_to_the_ocr_limit(service, user, settings, monkeypatch):
    """The OCR cap applies to what OCR reads. A 2 KB markdown file never
    reaches the service, so holding it to a 1 KB limit would refuse an upload
    that costs nothing."""
    monkeypatch.setattr(settings.document_intelligence, "max_bytes", 1024)

    document = await service.accept_upload(
        user=user,
        filename="big.md",
        content=b"# Carbonara\n" + b"- 4 eggs\n" * 200,
        content_type=None,
    )

    assert document.status == "pending"


async def test_deleting_a_document_deletes_its_ocr_transcription(service, user, container, session):
    """The cache holds the recipe's full text and is keyed on the file's
    content hash, which cannot be recomputed once the bytes are gone. Without
    the path recorded on the row, the transcription would outlive the blob, the
    chunks and the row it belonged to."""
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=b"# Carbonara\n- 4 eggs\n", content_type=None
    )
    document.ocr_cache_blob = "ocr-cache/deadbeef.json"
    container.blobs["ocr-cache/deadbeef.json"] = b'{"text": "400g spaghetti"}'
    await session.commit()

    await service.delete(document)

    assert "ocr-cache/deadbeef.json" not in container.blobs
    assert "ocr-cache/deadbeef.json" in container.deleted


async def test_deleting_a_document_that_never_went_through_ocr_is_fine(service, user, container):
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=b"# Carbonara\n- 4 eggs\n", content_type=None
    )

    assert await service.delete(document) >= 0
    assert document.ocr_cache_blob is None


# --- what "retryable" means --------------------------------------------------
#
# `POST /recipes/{id}/retry` guards on `is_terminal` rather than on a list of
# statuses, so that a status added later is covered without anyone having to
# remember. It used to name `processing` alone, which the new `ocr` status then
# walked straight past.


@pytest.mark.parametrize(
    "status",
    [IngestionStatus.PENDING, IngestionStatus.PROCESSING, IngestionStatus.OCR],
)
def test_an_in_flight_document_is_not_terminal(status):
    """Each of these already has a queue message behind it, so re-queueing adds
    a second: the document is chunked, embedded and uploaded twice and the two
    workers' status writes race. `ocr` is the one a user reaches for, because
    reading a photo genuinely takes twenty seconds and looks stuck."""
    document = RecipeDocument(status=status.value)

    assert document.is_terminal is False


@pytest.mark.parametrize(
    "status",
    [IngestionStatus.INDEXED, IngestionStatus.FAILED, IngestionStatus.EMPTY],
)
def test_a_finished_document_is_terminal(status):
    document = RecipeDocument(status=status.value)

    assert document.is_terminal is True


def test_every_status_is_either_in_flight_or_terminal():
    """A new status that nobody classified would silently become retryable
    while a worker holds it."""
    for status in IngestionStatus:
        assert RecipeDocument(status=status.value).is_terminal in (True, False)


async def test_a_requeue_whose_send_fails_can_still_be_retried(service, user, queue, session):
    """A failed send used to strand the document in ``pending``, permanently.

    ``requeue`` commits ``pending`` before sending, so a send that then raised
    left a row that is not terminal with no queue message behind it - and
    ``/recipes/{id}/retry`` answers 409 for anything non-terminal. The document
    read "Still in progress" for ever, and no sequence of API calls could get it
    back; the file had to be deleted and uploaded again.
    """
    document = await service.accept_upload(
        user=user, filename="carbonara.md", content=RECIPE, content_type=None
    )
    await RecipeDocumentCRUD(session).mark_failed(document.id, "transient")
    await session.refresh(document)

    queue.fail_on_send = True
    requeued = await service.requeue(document)

    # Terminal, so the route's `is_terminal` guard lets the user try again.
    assert requeued.status == IngestionStatus.FAILED.value
    assert requeued.is_terminal
    assert "queue" in (requeued.error or "").lower()


def test_mark_indexed_cannot_be_called_without_the_ocr_record():
    """The three OCR arguments used to default to 0/None/None.

    They are written unconditionally, so a caller that omitted them did not
    leave the columns alone - it overwrote what ``record_ocr`` had already put
    there, ``ocr_cache_blob`` included. That column is the only record of where
    the transcription lives, because the cache key is the file's content hash
    and the bytes are gone by deletion time. Required arguments are what stop
    the next caller from erasing it.
    """
    parameters = inspect.signature(RecipeDocumentCRUD.mark_indexed).parameters

    for name in ("ocr_pages", "ocr_confidence", "ocr_cache_blob"):
        assert parameters[name].default is inspect.Parameter.empty, name


async def test_indexing_writes_the_ocr_columns_rather_than_leaving_them(service, user, session):
    """Why the arguments have to be required: ``mark_indexed`` *overwrites*.

    Passing back what ``record_ocr`` wrote would prove nothing - the assertion
    would hold whether the method wrote the column, ignored its arguments or
    never touched the row. So this passes a **different** pointer and asserts
    the argument wins. That is the behaviour that makes an omitted argument
    destructive, and the reason the defaults are gone: a caller leaving them out
    does not leave the columns alone, it erases them.
    """
    crud = RecipeDocumentCRUD(session)
    document = await service.accept_upload(
        user=user, filename="scanned.md", content=RECIPE, content_type=None
    )
    await crud.record_ocr(document.id, pages=1, confidence=0.99, cache_blob="ocr-cache/first.json")

    await crud.mark_indexed(
        document.id,
        chunk_count=3,
        recipe_count=1,
        title="Carbonara",
        ocr_pages=2,
        ocr_confidence=0.5,
        ocr_cache_blob="ocr-cache/second.json",
    )
    await session.refresh(document)

    assert document.ocr_cache_blob == "ocr-cache/second.json"
    assert document.ocr_pages == 2
    assert document.status == IngestionStatus.INDEXED.value
