"""
OCR for uploads whose text is in pixels: photos and scanned PDFs.

"Take a photo of a recipe" is the upload a phone user actually reaches for,
and every other parser in ``rags/parsers.py`` assumes a text layer. Azure AI
Document Intelligence's ``prebuilt-read`` closes that gap.

Why this model, and not the obvious alternatives
------------------------------------------------
* **Not gpt-4o vision**, which would need no new resource at all, being
  already deployed. It costs about six times as much per photo - roughly 1,300
  input and 600 output tokens against $1.50 per 1,000 pages - and it is
  generative where this has to be literal. The allergen guard is only as good
  as the ingredient line it reads, and a model that half-sees "peanut oil" can
  return a clean, plausible line that was never on the page. ``prebuilt-read``
  returns a confidence number per word instead, which is why
  ``OcrResult.mean_confidence`` exists and is stored on the row.
* **Not ``prebuilt-layout``** at $10 per 1,000 pages. A recipe is not a form,
  and ``rags/chunking.py`` already finds a title, an ingredient list and a
  method in plain text.
* **Not Tesseract in the worker image**: free of licence, paid for in
  vCPU-seconds and ~100 MB of image, and weakest exactly where this feature
  lives - an angled phone photo of a curved cookbook page.

Where it is called from
-----------------------
The **worker**, never a request - the same rule as the rest of ingestion. The
decision that a file needs OCR is made by ``rags/parsers.py``, which stays
pure and network-free and signals it by raising ``NeedsOcr``;
``rags/indexer.py`` catches that and calls this.

Keeping the bill at zero
------------------------
Four things, in order of how much each saves:

1. **Born-digital files never reach here.** ``parse`` runs first and OCR is
   the fallback. Most "PDF of a recipe" has a text layer, so most uploads cost
   nothing.
2. **F0, the free tier**: about 500 pages a month. Its two hard limits live in
   ``DocumentIntelligenceSettings`` rather than in a comment, because F0
   returns **only the first two pages** of any request and caps a file at
   **4 MB**. A 30-page scan therefore has to be refused with a readable reason,
   not silently truncated to two pages and indexed as though it were whole -
   which is what ``OcrNotPossible`` is for.
3. **The result is cached in blob**, keyed on the SHA-256 of the file's own
   bytes. The worker retries on ``dequeue_count``, and without this every
   retry would re-bill the same pages; a re-upload of the same photo is free
   too. Blob is ~$0.018 per GB-month against $1.50 per 1,000 pages, so the
   cache pays for itself the first time anything downstream fails.
4. **Nothing stands.** A Cognitive Services account with no calls bills
   nothing, so unlike Azure AI Search this resource can be left applied
   between demos.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass

from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeDocumentRequest, AnalyzeResult
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import ContainerClient

from config.settings import DocumentIntelligenceSettings
from observability.logger import get_logger

logger = get_logger("app.ocr")


class OcrUnavailable(RuntimeError):
    """OCR is not configured in this environment.

    Deliberately not a ``ParseError``: the file is fine, the deployment is
    short a resource. The caller decides whether that is the user's problem.
    """


class OcrNotPossible(ValueError):
    """This file cannot be OCR'd on this tier, and no retry will change that.

    Raised for the two F0 limits - too many pages, too many bytes - so the
    worker marks the row failed with a message a person can act on ("split it,
    or photograph the page") rather than retrying three times and giving up
    with a timeout.
    """


@dataclass(slots=True)
class OcrResult:
    text: str
    page_count: int
    # Mean per-word confidence across every page, 0.0-1.0, or None when the
    # response carried no per-word confidences at all. Stored on the row
    # because a 0.55 is the difference between "the model paraphrased" and
    # "the photo was blurry", and an allergen read off a blurry line is the
    # one failure mode of this feature that actually matters.
    #
    # None rather than 0.0 for the absent case, for the same reason the column
    # is nullable: "nothing to report" and "every word was unreadable" are
    # different facts, and conflating them puts a perfectly good document at
    # the top of any "which photos were read badly" list.
    mean_confidence: float | None
    # True when this came out of the blob cache and cost nothing.
    from_cache: bool = False
    # Where the text was cached, so that deleting the document can delete the
    # transcription too. Recorded on the row rather than recomputed at delete
    # time, because by then the file's bytes - and so its hash - are gone.
    cache_blob: str | None = None


def content_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _page_text(page: object) -> str:
    """One page's text, line by line.

    ``AnalyzeResult.content`` is the whole document already concatenated, but
    it is built for reading rather than for chunking. Lines are what
    ``rags/chunking.py`` needs: an ingredient list is only an ingredient list
    while each item is still on its own line.
    """
    lines = getattr(page, "lines", None) or []
    return "\n".join(line.content for line in lines if getattr(line, "content", ""))


def extract_text(result: AnalyzeResult) -> tuple[str, int | None, float | None]:
    """Text, page count and mean word confidence from one analyse response.

    The page count is None when the response carried no ``pages`` array at all,
    for the same reason the confidence is: "the service did not say" is not the
    same fact as "one page", and the difference matters downstream, where an
    unknown count cannot be used to detect truncation.
    """
    pages = list(result.pages or [])
    page_texts = [_page_text(page) for page in pages]
    text = "\n\n".join(block for block in page_texts if block.strip())

    if not text.strip():
        # Some responses carry ``content`` without per-page lines. Falling back
        # to it loses the line structure but beats returning nothing.
        text = (result.content or "").strip()

    confidences = [
        word.confidence
        for page in pages
        for word in (getattr(page, "words", None) or [])
        if getattr(word, "confidence", None) is not None
    ]
    mean = sum(confidences) / len(confidences) if confidences else None
    return text, len(pages) or None, mean


class DocumentOcr:
    """Reads text out of an image or a scanned PDF, once per distinct file."""

    def __init__(
        self,
        client: DocumentIntelligenceClient,
        settings: DocumentIntelligenceSettings,
        *,
        cache_container: ContainerClient | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        self.cache_container = cache_container

    # --- the cache ----------------------------------------------------------

    def cache_path(self, digest: str) -> str:
        return f"{self.settings.cache_prefix}/{digest}.json"

    async def _read_cache(self, digest: str) -> OcrResult | None:
        if self.cache_container is None:
            return None
        try:
            stream = await self.cache_container.download_blob(self.cache_path(digest))
            payload = json.loads(await stream.readall())
            # Inside the guard, not after it. An entry that parses as JSON but
            # is a list, a string, or an object with a page count of "many" is
            # just as corrupt as one that is not JSON at all, and coercing it
            # out here is where that would otherwise escape - to be caught by
            # the worker as a transient error and retried to the attempt limit
            # against the same poisoned entry, which is the opposite of the one
            # extra page this is supposed to cost.
            raw_confidence = payload.get("mean_confidence")
            return OcrResult(
                text=str(payload["text"]),
                page_count=int(payload.get("page_count", 1)),
                mean_confidence=None if raw_confidence is None else float(raw_confidence),
                from_cache=True,
            )
        except ResourceNotFoundError:
            return None
        except Exception:
            # A corrupt or unreadable cache entry must never fail an upload;
            # the worst case is one more page billed.
            logger.warning("Unreadable OCR cache entry for %s; re-reading", digest[:12])
            return None

    async def _write_cache(self, digest: str, result: OcrResult) -> bool:
        """True when the text is now in blob, so the caller can record where.

        A path recorded for a write that did not happen would be a lie on the
        row - harmless to the delete, which tolerates a missing blob, but a
        reader would take it as evidence the transcription exists.
        """
        if self.cache_container is None:
            return False
        payload = json.dumps(
            {
                "text": result.text,
                "page_count": result.page_count,
                "mean_confidence": result.mean_confidence,
                "model_id": self.settings.model_id,
            }
        ).encode("utf-8")
        try:
            await self.cache_container.upload_blob(
                name=self.cache_path(digest),
                data=payload,
                overwrite=True,
                content_settings=ContentSettings(content_type="application/json"),
            )
        except Exception:
            # The text is already in hand; failing to cache it costs money
            # later, not correctness now.
            logger.warning("Could not cache OCR text for %s", digest[:12])
            return False
        return True

    # --- the call -----------------------------------------------------------

    def check_limits(self, content: bytes, *, page_count: int) -> None:
        """Refuse what this tier would truncate or reject. Raises OcrNotPossible.

        Checked before the cache is consulted as well as before the call, so a
        file that is too large is reported the same way whether or not it has
        been seen before.
        """
        if len(content) > self.settings.max_bytes:
            raise OcrNotPossible(
                f"This file is {len(content) / 1_048_576:.1f} MB and OCR accepts at most "
                f"{self.settings.max_bytes / 1_048_576:.0f} MB. Photograph the page again "
                "at a lower resolution, or upload it as text."
            )
        if page_count > self.settings.max_pages:
            raise OcrNotPossible(
                f"This document has {page_count} pages and OCR reads at most "
                f"{self.settings.max_pages} on the current tier. Upload the pages "
                "you need separately."
            )

    async def read(self, content: bytes, *, page_count: int = 1) -> OcrResult:
        """Text for one file, from the cache if it has been read before.

        Raises ``OcrNotPossible`` for a file this tier cannot handle, and lets
        transport errors through so the worker can retry them.
        """
        self.check_limits(content, page_count=page_count)

        digest = content_hash(content)
        cached = await self._read_cache(digest)
        if cached is not None:
            cached.cache_blob = self.cache_path(digest)
            logger.info(
                "OCR cache hit for %s: %d page(s), %d chars",
                digest[:12],
                cached.page_count,
                len(cached.text),
            )
            return cached

        logger.info("Reading %d bytes with %s", len(content), self.settings.model_id)
        poller = await self.client.begin_analyze_document(
            self.settings.model_id,
            AnalyzeDocumentRequest(bytes_source=content),
        )
        try:
            analysis = await asyncio.wait_for(
                poller.result(), timeout=self.settings.timeout_seconds
            )
        except TimeoutError as exc:
            # Transient by nature. Let it come back rather than failing the row.
            raise RuntimeError(
                f"OCR did not finish within {self.settings.timeout_seconds:.0f}s"
            ) from exc

        text, reported_pages, confidence = extract_text(analysis)

        # The service is the only authority on how many pages it actually read,
        # and the count handed in above is an estimate from a local parser -
        # exact for a PDF and a TIFF, a guess of 1 for an HEIF, whose box
        # structure needs a real parser to walk. So if it read more pages than
        # the estimate and stopped at the tier's cap, the estimate was wrong
        # and the document may well be longer still. Indexing it would publish
        # a truncated recipe as a whole one, which is the failure the cap
        # exists to prevent, so it is refused here instead.
        #
        # A response with no ``pages`` array says nothing either way, and the
        # one path where the local estimate is least trustworthy must not be
        # the one where nothing checks it - so an unknown count is treated as
        # "may have been truncated" whenever the estimate was already at the
        # cap or the text is long enough to have come from several pages.
        if reported_pages is None:
            logger.warning(
                "OCR returned no page breakdown for a %d-char result; "
                "trusting the local estimate of %d page(s)",
                len(text),
                page_count,
            )
        elif reported_pages > page_count and reported_pages >= self.settings.max_pages:
            raise OcrNotPossible(
                f"This document turned out to hold at least {reported_pages} pages, and "
                f"OCR reads at most {self.settings.max_pages} on the current tier, so "
                "part of it would be missing. Upload the pages you need separately."
            )

        pages = reported_pages if reported_pages is not None else page_count
        result = OcrResult(text=text, page_count=pages, mean_confidence=confidence)
        logger.info(
            "OCR read %d page(s), %d chars, mean confidence %s",
            result.page_count,
            len(result.text),
            f"{result.mean_confidence:.2f}" if result.mean_confidence is not None else "n/a",
        )
        if result.text.strip() and await self._write_cache(digest, result):
            result.cache_blob = self.cache_path(digest)
        return result

    async def aclose(self) -> None:
        await self.client.close()


__all__ = [
    "DocumentOcr",
    "OcrNotPossible",
    "OcrResult",
    "OcrUnavailable",
    "content_hash",
    "extract_text",
]
