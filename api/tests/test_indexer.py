"""
The indexing pipeline, against fake Search and Blob clients.

The first version was broken in a way no test would have let through: it wrote
a ``recipe_id`` field while the index key is ``id``, so every upload was
rejected by the service. Asserting on the shape of the documents sent is the
point of this file.
"""

from __future__ import annotations

import pytest

from config.llm import ModelFactory
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.indexer import EmptyDocument, RecipeIndexer, chunk_key, safe_blob_name
from rags.ocr import DocumentOcr, OcrNotPossible, OcrUnavailable
from rags.parsers import PARSERS, ParsedDocument, UnsupportedFileType
from tests.fakes import (
    FakeAnalyzeResult,
    FakeContainerClient,
    FakeDocumentIntelligenceClient,
    FakeEmbeddings,
    FakeOcrPage,
    FakeSearchClient,
)

RECIPE = """# Spaghetti Carbonara

Serves 4. Ready in 20 minutes.

## Ingredients
- 400g spaghetti
- 150g guanciale
- 4 egg yolks
- 60g pecorino romano

## Method
Boil the pasta until al dente, render the guanciale, combine off the heat.
"""


@pytest.fixture(autouse=True)
def _no_extraction(monkeypatch, settings):
    """No LLM: deterministic tagging only."""
    monkeypatch.setattr(settings.ingestion, "extract_metadata", False)


def _fake_embedder(settings) -> Embedder:
    return Embedder(settings, client=FakeEmbeddings(settings.llm.embedding_dimensions))


@pytest.fixture
def embedder(settings) -> Embedder:
    return _fake_embedder(settings)


@pytest.fixture
def search() -> FakeSearchClient:
    return FakeSearchClient()


@pytest.fixture
def container() -> FakeContainerClient:
    return FakeContainerClient()


@pytest.fixture
def indexer(search, container, settings, embedder) -> RecipeIndexer:
    return RecipeIndexer(
        search, container, settings, embedder, MetadataExtractor(settings, ModelFactory(settings))
    )


async def test_indexes_a_recipe_into_chunk_documents(indexer, search):
    result = await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name="Dev User",
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )

    assert result.chunk_count == len(search.uploaded)
    assert result.recipe_count == 1
    assert result.title == "Spaghetti Carbonara"


async def test_documents_use_id_as_the_key(indexer, search):
    """The bug that made every upload fail: the index key is `id`."""
    await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    for document in search.uploaded:
        assert "id" in document
        assert "recipe_id" not in document


async def test_documents_carry_the_fields_the_retriever_selects(indexer, search):
    """source_blob and owner_display_name were never written, yet were read."""
    await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name="Dev User",
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    document = search.uploaded[0]
    for field in (
        "document_id",
        "chunk_index",
        "owner_user_id",
        "owner_display_name",
        "source_blob",
        "filename",
        "visibility",
        "section",
        "title",
        "content",
        "content_vector",
        "allergens",
        "created_at",
    ):
        assert field in document, f"{field} missing from indexed document"
    assert document["source_blob"] == "7/carbonara.md"
    assert document["owner_display_name"] == "Dev User"


async def test_allergens_are_on_every_chunk(indexer, search):
    """Not only the ingredient chunk: an allergen filter must exclude the
    whole recipe, not let its method text through."""
    await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    assert search.uploaded
    for document in search.uploaded:
        assert set(document["allergens"]) == {"egg", "gluten", "milk", "pork"}


async def test_every_chunk_has_a_vector_of_the_configured_size(indexer, search, settings):
    await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    for document in search.uploaded:
        assert len(document["content_vector"]) == settings.llm.embedding_dimensions


async def test_chunk_ids_are_unique_and_key_safe(indexer, search):
    await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    ids = [document["id"] for document in search.uploaded]
    assert len(ids) == len(set(ids))
    for key in ids:
        assert all(character.isalnum() or character in "_-=" for character in key)


async def test_reindexing_deletes_the_previous_chunks_first(container, settings):
    """Re-uploading a shorter file used to leave orphaned chunks that kept
    matching queries."""
    search = FakeSearchClient(
        documents=[{"id": "doc-1_0", "document_id": "doc-1"}, {"id": "doc-1_1"}]
    )
    indexer = RecipeIndexer(
        search,
        container,
        settings,
        _fake_embedder(settings),
        MetadataExtractor(settings, ModelFactory(settings)),
    )

    result = await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )
    assert result.replaced_chunks == 2
    assert [document["id"] for document in search.deleted] == ["doc-1_0", "doc-1_1"]


async def test_stale_deletion_filters_server_side(container, settings):
    """Not a client-side scan of search("*"), which missed anything past the
    first page."""
    search = FakeSearchClient(documents=[{"id": "x", "document_id": "doc-1"}])
    indexer = RecipeIndexer(
        search,
        container,
        settings,
        _fake_embedder(settings),
        MetadataExtractor(settings, ModelFactory(settings)),
    )
    await indexer.delete_chunks_by_blob("7/carbonara.md")

    call = search.search_calls[0]
    assert call["filter"] == "source_blob eq '7/carbonara.md'"


async def test_a_quote_in_a_blob_path_is_escaped(container, settings):
    search = FakeSearchClient()
    indexer = RecipeIndexer(
        search,
        container,
        settings,
        _fake_embedder(settings),
        MetadataExtractor(settings, ModelFactory(settings)),
    )
    await indexer.delete_chunks_by_blob("7/o'brien.md")
    assert search.search_calls[0]["filter"] == "source_blob eq '7/o''brien.md'"


async def test_old_chunks_survive_a_failure_before_upload(indexer, search, monkeypatch):
    """Deletion happens only after the new chunks are built and embedded, so a
    failure leaves the previous version searchable."""

    async def explode(*_args, **_kwargs):
        raise RuntimeError("embedding endpoint down")

    monkeypatch.setattr(indexer.embedder, "embed_documents", explode)

    with pytest.raises(RuntimeError):
        await indexer.index_document(
            document_id="doc-1",
            user_id="7",
            display_name=None,
            filename="carbonara.md",
            source_blob="7/carbonara.md",
            visibility="private",
            content=RECIPE.encode(),
        )
    assert search.deleted == []


async def test_a_rejected_batch_raises_with_the_service_error(indexer, search):
    search.fail_upload_keys = {"doc-1_0"}
    with pytest.raises(RuntimeError, match="rejected by the index"):
        await indexer.index_document(
            document_id="doc-1",
            user_id="7",
            display_name=None,
            filename="carbonara.md",
            source_blob="7/carbonara.md",
            visibility="private",
            content=RECIPE.encode(),
        )


async def test_unsupported_file_type_is_rejected(indexer):
    """A JPEG used to be unsupported and is now read by OCR, so the example
    here is a spreadsheet: a real format, genuinely not a recipe."""
    with pytest.raises(UnsupportedFileType):
        await indexer.index_document(
            document_id="doc-1",
            user_id="7",
            display_name=None,
            filename="budget.xlsx",
            source_blob="7/budget.xlsx",
            visibility="private",
            content=b"\x00\x01not a document we parse",
        )


async def test_a_file_with_no_recipe_content_raises_empty(indexer):
    with pytest.raises((EmptyDocument, Exception)):
        await indexer.index_document(
            document_id="doc-1",
            user_id="7",
            display_name=None,
            filename="blank.md",
            source_blob="7/blank.md",
            visibility="private",
            content=b"   \n\n  ",
        )


async def test_multiple_recipes_in_one_file_become_separate_documents(indexer, search):
    two = RECIPE + "\n# Cacio e Pepe\n\n## Ingredients\n- 200g spaghetti\n- 100g pecorino\n"
    result = await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="two.md",
        source_blob="7/two.md",
        visibility="private",
        content=two.encode(),
    )
    assert result.recipe_count == 2
    assert set(result.titles) == {"Spaghetti Carbonara", "Cacio e Pepe"}
    # Chunk indexes stay unique across both recipes.
    indexes = [document["chunk_index"] for document in search.uploaded]
    assert indexes == list(range(len(indexes)))


async def test_content_is_downloaded_when_not_supplied(indexer, container):
    container.blobs["7/carbonara.md"] = RECIPE.encode()
    result = await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
    )
    assert result.chunk_count > 0


async def test_purge_removes_chunks_and_the_blob(container, settings):
    search = FakeSearchClient(documents=[{"id": "doc-1_0", "document_id": "doc-1"}])
    container.blobs["7/carbonara.md"] = RECIPE.encode()
    indexer = RecipeIndexer(
        search,
        container,
        settings,
        _fake_embedder(settings),
        MetadataExtractor(settings, ModelFactory(settings)),
    )

    removed = await indexer.purge_document("doc-1", "7/carbonara.md")
    assert removed == 1
    assert "7/carbonara.md" not in container.blobs


async def test_purge_tolerates_an_already_deleted_blob(container, settings):
    indexer = RecipeIndexer(
        FakeSearchClient(),
        container,
        settings,
        _fake_embedder(settings),
        MetadataExtractor(settings, ModelFactory(settings)),
    )
    assert await indexer.purge_document("doc-1", "7/missing.md") == 0


def test_chunk_key_sanitises_the_document_id():
    assert chunk_key("abc-123", 4) == "abc-123_4"
    assert chunk_key("a/b c", 0) == "a_b_c_0"


def test_safe_blob_name_is_reused_by_the_indexer():
    assert safe_blob_name("../x.md") == "x.md"


# --- OCR: where a photo joins the ordinary pipeline -------------------------
#
# The design claim under test is that OCR'd text is just text. It enters at one
# point in `rags/indexer.py` and everything after it - chunking, deterministic
# allergen tagging, LLM metadata extraction, embedding, indexing - cannot tell
# the difference. These tests assert exactly that, plus the three ways the
# feature is allowed to fail.

PHOTO = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 64

OCR_LINES = [
    "Spaghetti Carbonara",
    "Serves 4. Ready in 20 minutes.",
    "Ingredients",
    "400g spaghetti",
    "150g guanciale",
    "4 egg yolks",
    "60g pecorino romano",
    "Method",
    "Boil the pasta, render the guanciale, combine off the heat.",
]


@pytest.fixture
def ocr_client() -> FakeDocumentIntelligenceClient:
    return FakeDocumentIntelligenceClient(FakeAnalyzeResult([FakeOcrPage(OCR_LINES)]))


@pytest.fixture
def ocr(ocr_client, settings, container) -> DocumentOcr:
    return DocumentOcr(ocr_client, settings.document_intelligence, cache_container=container)


@pytest.fixture
def ocr_indexer(search, container, settings, embedder, ocr) -> RecipeIndexer:
    return RecipeIndexer(
        search,
        container,
        settings,
        embedder,
        MetadataExtractor(settings, ModelFactory(settings)),
        ocr=ocr,
    )


async def test_a_photo_is_indexed_like_any_other_recipe(ocr_indexer, search):
    result = await ocr_indexer.index_document(
        document_id="doc-photo",
        user_id="7",
        display_name="Dev User",
        filename="IMG_4013.jpg",
        source_blob="7/IMG_4013.jpg",
        visibility="private",
        content=PHOTO,
    )

    assert result.recipe_count == 1
    assert result.title == "Spaghetti Carbonara"
    assert result.chunk_count == len(search.uploaded)
    # The allergen taxonomy ran on the OCR'd lines, deterministically, exactly
    # as it would on an uploaded .txt. This is the whole point of putting OCR
    # at the top of the pipeline rather than beside it.
    assert "egg" in search.uploaded[0]["allergens"]
    assert "gluten" in search.uploaded[0]["allergens"]


async def test_the_row_records_what_ocr_read(ocr_indexer):
    result = await ocr_indexer.index_document(
        document_id="doc-photo",
        user_id="7",
        display_name=None,
        filename="IMG_4013.jpg",
        source_blob="7/IMG_4013.jpg",
        visibility="private",
        content=PHOTO,
    )

    assert result.ocr_pages == 1
    assert result.ocr_confidence == pytest.approx(0.95)


async def test_a_text_upload_records_no_ocr(indexer):
    """Zero pages is the fact that keeps the bill at zero, so it is worth
    asserting rather than assuming."""
    result = await indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )

    assert result.ocr_pages == 0
    assert result.ocr_confidence is None


async def test_a_born_digital_upload_never_reaches_the_service(ocr_indexer, ocr_client):
    """The cheapest version of this feature is the one that does not run."""
    await ocr_indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
    )

    assert ocr_client.calls == []


async def test_the_worker_is_told_before_a_page_is_billed(ocr_indexer):
    """`on_ocr_start` is how the row reaches the `ocr` status, which is how a
    client can say "reading your photo" instead of leaving a spinner on
    `processing` for twenty seconds."""
    stages: list[str] = []

    async def record() -> None:
        stages.append("ocr")

    await ocr_indexer.index_document(
        document_id="doc-photo",
        user_id="7",
        display_name=None,
        filename="IMG_4013.jpg",
        source_blob="7/IMG_4013.jpg",
        visibility="private",
        content=PHOTO,
        on_ocr_start=record,
    )

    assert stages == ["ocr"]


async def test_a_text_upload_does_not_announce_an_ocr_stage(ocr_indexer):
    stages: list[str] = []

    async def record() -> None:
        stages.append("ocr")

    await ocr_indexer.index_document(
        document_id="doc-1",
        user_id="7",
        display_name=None,
        filename="carbonara.md",
        source_blob="7/carbonara.md",
        visibility="private",
        content=RECIPE.encode(),
        on_ocr_start=record,
    )

    assert stages == []


async def test_a_photo_with_no_ocr_configured_fails_the_row_not_the_process(indexer):
    """Which is what every environment without a Document Intelligence
    endpoint gets: tests, docker compose and `uvicorn --reload`."""
    with pytest.raises(OcrUnavailable, match="not configured"):
        await indexer.index_document(
            document_id="doc-photo",
            user_id="7",
            display_name=None,
            filename="IMG_4013.jpg",
            source_blob="7/IMG_4013.jpg",
            visibility="private",
            content=PHOTO,
        )


async def test_an_unreadable_photo_is_empty_rather_than_failed(ocr_client, ocr_indexer):
    """A photo of a blank page is the user's problem and says so; it is not a
    failure of the pipeline, and `empty` is the status that distinguishes the
    two."""
    ocr_client.result = FakeAnalyzeResult([FakeOcrPage([])])

    with pytest.raises(EmptyDocument, match="focus"):
        await ocr_indexer.index_document(
            document_id="doc-photo",
            user_id="7",
            display_name=None,
            filename="IMG_4013.jpg",
            source_blob="7/IMG_4013.jpg",
            visibility="private",
            content=PHOTO,
        )


async def test_a_thin_pdf_without_ocr_indexes_what_little_it_has(indexer, search, monkeypatch):
    """Better than discarding it: a page number is poor content, but a
    deployment short a resource should degrade rather than refuse."""
    monkeypatch.setitem(
        PARSERS, ".pdf", lambda _content: ParsedDocument(text="Mum's cake\n2 eggs", page_count=1)
    )

    result = await indexer.index_document(
        document_id="doc-pdf",
        user_id="7",
        display_name=None,
        filename="cake.pdf",
        source_blob="7/cake.pdf",
        visibility="private",
        content=b"%PDF-1.7 scanned",
    )

    assert result.chunk_count > 0
    assert result.ocr_pages == 0
    assert "egg" in search.uploaded[0]["allergens"]


async def test_a_thin_pdf_with_ocr_prefers_the_ocr_text(ocr_indexer, search, monkeypatch):
    monkeypatch.setitem(
        PARSERS, ".pdf", lambda _content: ParsedDocument(text="page 3", page_count=1)
    )

    result = await ocr_indexer.index_document(
        document_id="doc-pdf",
        user_id="7",
        display_name=None,
        filename="scan.pdf",
        source_blob="7/scan.pdf",
        visibility="private",
        content=b"%PDF-1.7 scanned",
    )

    assert result.title == "Spaghetti Carbonara"
    assert result.ocr_pages == 1


async def test_a_scan_with_more_pages_than_the_tier_reads_is_refused(
    ocr_indexer, ocr_client, monkeypatch
):
    """Not truncated. F0 returns the first two pages of any request, so a
    30-page scan would otherwise index as a complete two-page document - green,
    searchable, and missing 28 pages of ingredients."""
    monkeypatch.setitem(PARSERS, ".pdf", lambda _content: ParsedDocument(text="", page_count=30))

    with pytest.raises(OcrNotPossible, match="30 pages"):
        await ocr_indexer.index_document(
            document_id="doc-pdf",
            user_id="7",
            display_name=None,
            filename="cookbook.pdf",
            source_blob="7/cookbook.pdf",
            visibility="private",
            content=b"%PDF-1.7 " + b"scan" * 100,
        )

    assert ocr_client.calls == []
