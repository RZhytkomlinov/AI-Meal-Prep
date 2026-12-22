"""
Document Intelligence: the limits, the cache, and what comes back.

Three things are worth testing here and they are all about money or safety:

* The F0 limits are **refused before the call**, so a 30-page scan fails its
  row with a sentence a person can act on rather than being truncated to two
  pages and indexed as though it were whole.
* The **cache** is consulted, so a worker retry does not re-bill pages the
  service has already read.
* **Confidence** survives the trip, because it is the only signal that
  separates a badly-written recipe from a blurry photograph, and the allergen
  guard is only as good as the ingredient line it was handed.
"""

from __future__ import annotations

import json

import pytest

from rags.ocr import (
    DocumentOcr,
    OcrNotPossible,
    OcrResult,
    content_hash,
    extract_text,
)
from tests.fakes import (
    FakeAnalyzeResult,
    FakeContainerClient,
    FakeDocumentIntelligenceClient,
    FakeOcrPage,
)

PHOTO = b"\xff\xd8\xff\xe0" + b"photo-bytes" * 16


@pytest.fixture
def di_settings(settings):
    return settings.document_intelligence


@pytest.fixture
def client() -> FakeDocumentIntelligenceClient:
    return FakeDocumentIntelligenceClient()


@pytest.fixture
def cache() -> FakeContainerClient:
    return FakeContainerClient()


@pytest.fixture
def ocr(client, di_settings, cache) -> DocumentOcr:
    return DocumentOcr(client, di_settings, cache_container=cache)


# --- what comes back --------------------------------------------------------


@pytest.mark.asyncio
async def test_reads_a_photo_into_lines(ocr, client):
    result = await ocr.read(PHOTO)

    assert "400g spaghetti" in result.text
    assert result.page_count == 1
    assert client.calls == [PHOTO]


@pytest.mark.asyncio
async def test_lines_stay_on_their_own_lines(ocr):
    """`AnalyzeResult.content` is built for reading; chunking needs lines. An
    ingredient list is only an ingredient list while each item is on its own
    line - joined into a paragraph it embeds as anonymous pantry prose and
    retrieves badly."""
    result = await ocr.read(PHOTO)

    assert result.text.splitlines() == ["Carbonara", "400g spaghetti", "4 egg yolks"]


@pytest.mark.asyncio
async def test_pages_are_separated_by_a_blank_line(client, di_settings, cache):
    """`rags/chunking.py` splits recipes on blank lines, so a page break has to
    look like one rather than running two recipes together."""
    client.result = FakeAnalyzeResult(
        [FakeOcrPage(["Carbonara", "400g spaghetti"]), FakeOcrPage(["Tiramisu", "6 eggs"])]
    )
    result = await DocumentOcr(client, di_settings, cache_container=cache).read(PHOTO, page_count=2)

    assert result.page_count == 2
    assert "400g spaghetti\n\nTiramisu" in result.text


def test_confidence_is_the_mean_across_every_word():
    result = FakeAnalyzeResult(
        [FakeOcrPage(["one two", "three four"], confidence=0.9), FakeOcrPage(["five"], 0.5)]
    )
    _text, pages, confidence = extract_text(result)

    assert pages == 2
    # Four words at 0.9 and one at 0.5.
    assert confidence == pytest.approx((0.9 * 4 + 0.5) / 5)


def test_a_response_with_no_lines_falls_back_to_content():
    """Some responses carry `content` without per-page lines. Losing the line
    structure beats returning nothing."""
    text, _pages, _confidence = extract_text(FakeAnalyzeResult([], content="4 eggs"))

    assert text == "4 eggs"


@pytest.mark.asyncio
async def test_nothing_legible_comes_back_as_empty_text(client, di_settings):
    client.result = FakeAnalyzeResult([FakeOcrPage([])])

    result = await DocumentOcr(client, di_settings).read(PHOTO)

    assert result.text.strip() == ""


# --- the free tier's limits -------------------------------------------------


@pytest.mark.asyncio
async def test_a_file_over_the_size_cap_is_refused_before_the_call(ocr, client, di_settings):
    """F0 rejects anything over 4 MB. Spending the round trip to be told so
    wastes a worker attempt and tells the user nothing."""
    too_big = b"\xff\xd8\xff" + b"x" * (di_settings.max_bytes + 1)

    with pytest.raises(OcrNotPossible, match="MB"):
        await ocr.read(too_big)

    assert client.calls == []


@pytest.mark.asyncio
async def test_too_many_pages_is_refused_rather_than_truncated(ocr, client, di_settings):
    """The important one. F0 returns only the first two pages of any request,
    so a 30-page scan would come back looking like a complete two-page
    document - indexed, green, and missing 28 pages of ingredients. An
    allergen that is on page nine would simply not exist."""
    with pytest.raises(OcrNotPossible, match="30 pages"):
        await ocr.read(PHOTO, page_count=30)

    assert client.calls == []
    assert di_settings.max_pages == 2


@pytest.mark.asyncio
async def test_the_refusal_says_what_to_do_about_it(ocr):
    with pytest.raises(OcrNotPossible) as caught:
        await ocr.read(PHOTO, page_count=9)

    assert "separately" in str(caught.value)


@pytest.mark.asyncio
async def test_a_limit_is_a_permanent_failure_not_a_retry(ocr):
    """OcrNotPossible is a ValueError, which the worker's PERMANENT_ERRORS
    already covers: no number of retries turns a 30-page scan into a 2-page
    one."""
    with pytest.raises(ValueError):
        await ocr.read(PHOTO, page_count=30)


# --- the cache --------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_result_is_cached_under_the_content_hash(ocr, cache):
    await ocr.read(PHOTO)

    path = f"ocr-cache/{content_hash(PHOTO)}.json"
    assert path in cache.blobs
    assert json.loads(cache.blobs[path])["text"].startswith("Carbonara")


@pytest.mark.asyncio
async def test_a_second_read_of_the_same_bytes_costs_nothing(ocr, client):
    """The worker abandons a message on a transient failure and it comes back,
    so without the cache every retry would re-bill the same pages. Keyed on
    the content rather than the blob path, so a re-upload of the same photo
    under a different name is free as well."""
    first = await ocr.read(PHOTO)
    second = await ocr.read(PHOTO)

    assert len(client.calls) == 1
    assert second.from_cache is True
    assert first.from_cache is False
    assert second.text == first.text
    assert second.mean_confidence == pytest.approx(first.mean_confidence)


@pytest.mark.asyncio
async def test_a_different_photo_is_not_served_from_the_cache(ocr, client):
    await ocr.read(PHOTO)
    await ocr.read(PHOTO + b"different")

    assert len(client.calls) == 2


@pytest.mark.asyncio
async def test_an_unreadable_cache_entry_costs_a_page_not_an_upload(ocr, client, cache):
    """Worst case has to be one more page billed, never a failed upload."""
    cache.blobs[f"ocr-cache/{content_hash(PHOTO)}.json"] = b"{not json"

    result = await ocr.read(PHOTO)

    assert "400g spaghetti" in result.text
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_nothing_legible_is_not_cached(client, di_settings, cache):
    """An empty read is cheap to repeat and may be worth repeating - a user who
    re-uploads a better photograph of the same page gets a different file, but
    a transient service hiccup should not be remembered as "this page is
    blank" forever."""
    client.result = FakeAnalyzeResult([FakeOcrPage([])])

    await DocumentOcr(client, di_settings, cache_container=cache).read(PHOTO)

    assert cache.blobs == {}


@pytest.mark.asyncio
async def test_ocr_works_without_a_cache_container(client, di_settings):
    """Blob is optional to this class; losing the cache costs money, not
    correctness."""
    result = await DocumentOcr(client, di_settings, cache_container=None).read(PHOTO)

    assert "Carbonara" in result.text


@pytest.mark.asyncio
async def test_a_failed_cache_write_does_not_fail_the_read(ocr, cache, monkeypatch):
    async def refuse(**_kwargs):
        raise RuntimeError("storage is having a moment")

    monkeypatch.setattr(cache, "upload_blob", refuse)

    assert (await ocr.read(PHOTO)).text.startswith("Carbonara")


def test_the_cache_key_is_the_file_hash_not_its_name(ocr):
    assert ocr.cache_path(content_hash(PHOTO)).endswith(f"{content_hash(PHOTO)}.json")
    assert content_hash(b"a") != content_hash(b"b")


def test_an_ocr_result_knows_whether_it_was_billed():
    assert OcrResult(text="x", page_count=1, mean_confidence=0.9).from_cache is False


# --- confidence that nobody reported ----------------------------------------


def test_no_word_confidences_is_unknown_rather_than_zero():
    """`ocr_confidence` is nullable so that "no OCR ran" and "OCR read nothing
    confidently" stay distinguishable. The same distinction has to hold one
    level down, or a perfectly good document sorts to the top of any "which
    photos were read badly" query."""
    result = FakeAnalyzeResult([FakeOcrPage([])], content="4 eggs")
    _text, _pages, confidence = extract_text(result)

    assert confidence is None


@pytest.mark.asyncio
async def test_an_unknown_confidence_survives_the_cache(client, di_settings, cache):
    client.result = FakeAnalyzeResult([FakeOcrPage([])], content="4 eggs")
    ocr = DocumentOcr(client, di_settings, cache_container=cache)

    first = await ocr.read(PHOTO)
    second = await ocr.read(PHOTO)

    assert first.mean_confidence is None
    assert second.mean_confidence is None


# --- truncation the local parser could not predict ---------------------------


@pytest.mark.asyncio
async def test_a_document_longer_than_it_claimed_is_refused_after_the_call(
    client, di_settings, cache
):
    """The local parser's page count is exact for a PDF and a TIFF and a guess
    of 1 for an HEIF, whose box structure needs a real parser. So the service's
    own count is checked too: more pages than expected, and stopped at the
    cap, means the rest of the document is missing - which is the failure the
    cap exists to prevent."""
    client.result = FakeAnalyzeResult([FakeOcrPage(["Carbonara"]), FakeOcrPage(["Tiramisu"])])
    ocr = DocumentOcr(client, di_settings, cache_container=cache)

    with pytest.raises(OcrNotPossible, match="at least 2 pages"):
        await ocr.read(PHOTO, page_count=1)


@pytest.mark.asyncio
async def test_a_document_that_said_two_pages_and_read_two_is_fine(client, di_settings, cache):
    """Exactly at the cap, and expected to be: a genuine two-page scan is
    complete, not truncated."""
    client.result = FakeAnalyzeResult([FakeOcrPage(["Carbonara"]), FakeOcrPage(["Tiramisu"])])
    ocr = DocumentOcr(client, di_settings, cache_container=cache)

    result = await ocr.read(PHOTO, page_count=2)

    assert result.page_count == 2


@pytest.mark.asyncio
async def test_a_single_page_read_is_never_suspected_of_truncation(ocr):
    assert (await ocr.read(PHOTO, page_count=1)).page_count == 1


# --- knowing where the text was cached --------------------------------------


@pytest.mark.asyncio
async def test_the_result_says_where_it_was_cached(ocr):
    """Recorded on the row, because by the time a document is deleted its bytes
    are gone and the content hash cannot be recomputed."""
    result = await ocr.read(PHOTO)

    assert result.cache_blob == f"ocr-cache/{content_hash(PHOTO)}.json"


@pytest.mark.asyncio
async def test_a_cache_hit_reports_the_same_path(ocr):
    await ocr.read(PHOTO)
    second = await ocr.read(PHOTO)

    assert second.cache_blob == f"ocr-cache/{content_hash(PHOTO)}.json"


@pytest.mark.asyncio
async def test_an_uncached_read_reports_no_path(client, di_settings):
    result = await DocumentOcr(client, di_settings, cache_container=None).read(PHOTO)

    assert result.cache_blob is None


@pytest.mark.asyncio
async def test_a_failed_cache_write_reports_no_path(ocr, cache, monkeypatch):
    """A path recorded for a write that did not happen is a lie on the row."""

    async def refuse(**_kwargs):
        raise RuntimeError("storage is having a moment")

    monkeypatch.setattr(cache, "upload_blob", refuse)

    assert (await ocr.read(PHOTO)).cache_blob is None


# --- a cache entry that parses but is nonsense -------------------------------


@pytest.mark.parametrize(
    "entry",
    [
        b"[]",
        b'"just a string"',
        b"null",
        b'{"page_count": "many", "text": "x"}',
        b'{"text": "x", "mean_confidence": "high"}',
        b"{}",
    ],
)
@pytest.mark.asyncio
async def test_a_cache_entry_that_parses_but_is_nonsense_costs_a_page(ocr, client, cache, entry):
    """The guard says a corrupt entry costs one more page, never an upload.
    Valid JSON of the wrong shape is just as corrupt as bytes that are not
    JSON, and coercing it outside the guard is how it used to escape - to be
    retried to the attempt limit against the same poisoned entry."""
    cache.blobs[f"ocr-cache/{content_hash(PHOTO)}.json"] = entry

    result = await ocr.read(PHOTO)

    assert "400g spaghetti" in result.text
    assert len(client.calls) == 1


# --- a response that reports no pages ----------------------------------------


def test_a_response_with_no_pages_reports_an_unknown_count():
    """None, not 1. "The service did not say" and "one page" are different
    facts, and only one of them can be used to detect truncation."""
    _text, pages, _confidence = extract_text(FakeAnalyzeResult([], content="4 eggs"))

    assert pages is None


@pytest.mark.asyncio
async def test_an_unknown_page_count_falls_back_to_the_local_estimate(client, di_settings, cache):
    client.result = FakeAnalyzeResult([], content="400g spaghetti")
    ocr = DocumentOcr(client, di_settings, cache_container=cache)

    result = await ocr.read(PHOTO, page_count=1)

    assert result.page_count == 1
    assert result.text == "400g spaghetti"
