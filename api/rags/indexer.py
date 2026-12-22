"""
Indexing: blob -> text -> recipes -> chunks -> metadata -> vectors -> index.

What was wrong before
---------------------
* Documents were written with a ``recipe_id`` field while the index declares
  ``id`` as its key, so every upload was rejected outright.
* ``source_blob`` and ``owner_display_name`` were never written, though the
  retriever selected both.
* Stale chunks were found by paging ``search("*")`` and comparing id prefixes
  in Python, which silently missed everything past the first page, so
  re-uploading a shorter file left orphaned chunks that kept matching.
* The whole file was decoded as UTF-8 and split on character count.

Re-indexing is idempotent: chunks are keyed off ``document_id`` and the old
ones are deleted by a server-side ``source_blob`` filter first, so the same
file ingested twice leaves the index in the same state.

OCR sits at one point in this file and nowhere else. ``parse`` raises
``NeedsOcr`` for a photo or a text-layerless PDF, this catches it, asks
``rags/ocr.py`` for the text, and hands that text to exactly the same
chunking, tagging, embedding and indexing path as a .txt file. OCR'd text is
text; nothing downstream knows the difference, which is the point.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from azure.core.exceptions import ResourceNotFoundError
from azure.search.documents.aio import SearchClient
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import ContainerClient

from config.settings import Settings
from observability.logger import logger
from rags.chunking import chunk_file
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor, RecipeMetadata
from rags.ocr import DocumentOcr, OcrNotPossible, OcrResult, OcrUnavailable
from rags.parsers import NeedsOcr, ParsedDocument, ParseError, UnsupportedFileType, parse
from safety import ContentSafety

# Search rejects a batch over 1000 documents; vectors make them large, so the
# batch is smaller than the hard cap.
UPLOAD_BATCH_SIZE = 100

# Document keys may contain only letters, digits, '_', '-' and '='.
_UNSAFE_KEY_CHARS = re.compile(r"[^A-Za-z0-9_\-=]")


class EmptyDocument(ValueError):
    """Parsed successfully but yielded nothing worth indexing."""


class UnsafeDocument(ValueError):
    """Content Safety moderation flagged the text.

    A ``ValueError``, so the worker already treats it as permanent: retrying
    will not make the same bytes acceptable. The reason stored on the row is
    deliberately coarse - the category and severity go to the log, because a
    per-category message is a free oracle for editing a file until it passes.
    """


@dataclass(slots=True)
class IndexResult:
    document_id: str
    chunk_count: int
    recipe_count: int
    replaced_chunks: int
    title: str | None
    titles: list[str] = field(default_factory=list)
    # Zero unless this document went through OCR. Kept on the row so a
    # poorly-read photo can be told apart from a badly-written recipe: the
    # allergen guard is only as good as the ingredient line it read.
    ocr_pages: int = 0
    ocr_confidence: float | None = None
    # Where the OCR'd text was cached, so that deleting this document can
    # delete the transcription too.
    ocr_cache_blob: str | None = None


def safe_blob_name(filename: str) -> str:
    """Strip path components and anything a blob path or document key rejects.

    Path stripping matters: an upload named ``../../etc/passwd`` must not
    escape the user's blob prefix.
    """
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = name.lstrip(".") or "upload"
    cleaned = re.sub(r"[^A-Za-z0-9_\-=. ]", "_", name).strip()
    return cleaned or "upload"


def chunk_key(document_id: str, index: int) -> str:
    return f"{_UNSAFE_KEY_CHARS.sub('_', document_id)}_{index}"


class RecipeIndexer:
    def __init__(
        self,
        search: SearchClient,
        container: ContainerClient,
        settings: Settings,
        embedder: Embedder,
        extractor: MetadataExtractor,
        ocr: DocumentOcr | None = None,
        safety: ContentSafety | None = None,
    ) -> None:
        self.search = search
        self.container = container
        self.settings = settings
        self.embedder = embedder
        self.extractor = extractor
        # None in every environment without a Document Intelligence endpoint,
        # which is tests, compose and a laptop. An image upload then fails its
        # own row rather than the process.
        self.ocr = ocr
        # Likewise None without a Content Safety endpoint, and `ContentSafety`
        # itself answers "safe, unchecked" when its client is absent - so there
        # are two ways this is off and neither needs a branch at the call site.
        self.safety = safety

    # --- blob ---------------------------------------------------------------

    async def upload_blob(self, blob_path: str, content: bytes, content_type: str | None) -> None:
        await self.container.upload_blob(
            name=blob_path,
            data=content,
            overwrite=True,
            content_settings=ContentSettings(
                content_type=content_type or "application/octet-stream"
            ),
        )

    async def download_blob(self, blob_path: str) -> bytes:
        stream = await self.container.download_blob(blob_path)
        return await stream.readall()

    async def delete_blob(self, blob_path: str) -> None:
        try:
            await self.container.delete_blob(blob_path)
        except ResourceNotFoundError:
            logger.info("Blob %s already gone", blob_path)

    # --- index --------------------------------------------------------------

    async def delete_chunks_by_blob(self, blob_path: str) -> int:
        """Remove every chunk belonging to one source file.

        Filters server-side on ``source_blob``, which the index declares
        filterable precisely so this does not need a client-side scan.
        """
        escaped = blob_path.replace("'", "''")
        results = await self.search.search(
            search_text="*",
            filter=f"source_blob eq '{escaped}'",
            select=["id"],
            top=1000,
        )
        stale = [{"id": document["id"]} async for document in results]
        if not stale:
            return 0

        for start in range(0, len(stale), UPLOAD_BATCH_SIZE):
            await self.search.delete_documents(documents=stale[start : start + UPLOAD_BATCH_SIZE])
        logger.info("Deleted %d stale chunk(s) for %s", len(stale), blob_path)
        return len(stale)

    async def delete_chunks_by_document(self, document_id: str) -> int:
        escaped = document_id.replace("'", "''")
        results = await self.search.search(
            search_text="*",
            filter=f"document_id eq '{escaped}'",
            select=["id"],
            top=1000,
        )
        stale = [{"id": document["id"]} async for document in results]
        if not stale:
            return 0
        for start in range(0, len(stale), UPLOAD_BATCH_SIZE):
            await self.search.delete_documents(documents=stale[start : start + UPLOAD_BATCH_SIZE])
        return len(stale)

    # --- the pipeline -------------------------------------------------------

    async def _read_text(
        self,
        *,
        filename: str,
        content: bytes,
        on_ocr_start: Callable[[], Awaitable[None]] | None,
        on_ocr_done: Callable[[OcrResult], Awaitable[None]] | None,
    ) -> tuple[ParsedDocument, OcrResult | None]:
        """The file's text, from its text layer or from its pixels.

        The local parse always runs first: born-digital uploads are most of
        them, and they must never reach a paid page. ``NeedsOcr`` is the one
        signal that routes a file to OCR, and it carries whatever thin text the
        local parser did find - a page number, a running header - so that a
        deployment without OCR can still index that rather than discarding it.
        """
        try:
            return (
                parse(
                    filename,
                    content,
                    min_chars_per_page=self.settings.document_intelligence.min_chars_per_page,
                ),
                None,
            )
        except NeedsOcr as needs_ocr:
            if self.ocr is None:
                if needs_ocr.partial_text.strip():
                    logger.warning(
                        "OCR is not configured; indexing the %d characters %s did carry",
                        len(needs_ocr.partial_text.strip()),
                        filename,
                    )
                    return ParsedDocument(
                        text=needs_ocr.partial_text, page_count=needs_ocr.page_count
                    ), None
                raise OcrUnavailable(
                    f"{needs_ocr}. OCR is not configured in this environment, so this "
                    "file cannot be read - upload the recipe as text instead."
                ) from needs_ocr

            # The tier's limits are checked here rather than inside ``read``
            # so that a file this tier cannot handle never reaches the `ocr`
            # status: a 30-page scan is refused outright, instead of being
            # announced as "reading your photo" for the instant before it
            # fails. ``read`` checks them again, being a public method.
            self.ocr.check_limits(content, page_count=needs_ocr.page_count)

            if on_ocr_start is not None:
                await on_ocr_start()
            result = await self.ocr.read(content, page_count=needs_ocr.page_count)

            # Before anything that can still fail. Embedding can throttle and
            # the index can reject a batch, and either leaves the transcription
            # on disk; recorded only at the end, a document that OCR'd and then
            # failed to index would be deleted later with its text left behind
            # and no way to find it, the content hash having gone with the
            # bytes.
            if on_ocr_done is not None:
                await on_ocr_done(result)

            if not result.text.strip():
                raise EmptyDocument(
                    "OCR found no text in this file. If it is a photo, check that the "
                    "page is in focus and fills the frame."
                ) from needs_ocr
            return ParsedDocument(text=result.text, page_count=result.page_count), result

    async def _moderate(self, document_id: str, text: str) -> None:
        """Raise ``UnsafeDocument`` if moderation flags the file's text.

        A ``SafetyUnavailable`` is deliberately *not* caught: it is a
        ``RuntimeError``, so the worker's transient branch abandons the message
        and the document is tried again. Nothing is indexed in the meantime and
        no user is blocked - which is the right failure for a background job,
        and is why this surface does not share the request path's 503.
        """
        if self.safety is None:
            return
        verdict = await self.safety.check_text(text)
        if verdict.safe:
            return
        logger.warning("Moderation flagged %s: %s", document_id, verdict.reason)
        raise UnsafeDocument("This file was refused by content safety screening")

    async def index_document(
        self,
        *,
        document_id: str,
        user_id: str,
        display_name: str | None,
        filename: str,
        source_blob: str,
        visibility: str,
        content: bytes | None = None,
        on_ocr_start: Callable[[], Awaitable[None]] | None = None,
        on_ocr_done: Callable[[OcrResult], Awaitable[None]] | None = None,
    ) -> IndexResult:
        """Parse, chunk, tag, embed and index one uploaded file.

        Raises ``UnsupportedFileType``, ``ParseError``, ``OcrNotPossible`` or
        ``EmptyDocument`` for problems that are the file's fault and should be
        reported to the user rather than retried.

        ``on_ocr_start`` is awaited just before a billed OCR call, so the
        worker can move the row to ``ocr`` and the client can say "reading your
        photo" rather than sitting on ``processing`` for twenty seconds.
        ``on_ocr_done`` is awaited as soon as the text is in hand and before
        anything that can still fail, so the cached transcription's path is on
        the row whether or not the rest of the pipeline succeeds.
        """
        if content is None:
            content = await self.download_blob(source_blob)

        parsed, ocr_result = await self._read_text(
            filename=filename,
            content=content,
            on_ocr_start=on_ocr_start,
            on_ocr_done=on_ocr_done,
        )

        # Moderation goes here, after `_read_text` and before anything is
        # chunked or embedded, for the same reason OCR sits where it does: the
        # text is the text by now, whether it came out of a `.txt`, a PDF's
        # layer or Document Intelligence. One call per document rather than one
        # per chunk, which is what keeps this inside F0's 5,000 records a
        # month. Prompt Shields is *not* applied here - an injection attempt
        # that reaches the model is caught at retrieval, where the text and the
        # prompt it will join are both in hand; moderating at ingest is about
        # not storing abusive content in the first place.
        await self._moderate(document_id, parsed.text)

        fallback_title = safe_blob_name(filename).rsplit(".", 1)[0].replace("_", " ").strip()
        recipes = chunk_file(
            parsed.text,
            fallback_title=parsed.metadata_title or fallback_title or "Untitled recipe",
            chunk_size=self.settings.ingestion.chunk_size,
            chunk_overlap=self.settings.ingestion.chunk_overlap,
        )
        if not recipes:
            raise EmptyDocument("No recipe content found in the file")

        now = datetime.now(UTC).isoformat()
        documents: list[dict] = []
        titles: list[str] = []
        chunk_counter = 0

        for recipe, chunks in recipes:
            metadata: RecipeMetadata = await self.extractor.extract(recipe)
            title = metadata.title or recipe.title
            titles.append(title)

            for chunk in chunks:
                documents.append(
                    {
                        "id": chunk_key(document_id, chunk_counter),
                        "document_id": document_id,
                        "chunk_index": chunk_counter,
                        "owner_user_id": str(user_id),
                        "visibility": visibility,
                        "owner_display_name": display_name or "",
                        "source_blob": source_blob,
                        "filename": filename,
                        "section": chunk.section,
                        "title": title,
                        "content": chunk.text,
                        # Stored on every chunk, not just the ingredient one, so
                        # an allergen filter excludes the whole recipe rather
                        # than letting its method text through.
                        "ingredients": recipe.ingredients[:200],
                        "allergens": metadata.suspected_allergens,
                        "diet_tags": metadata.diet_tags,
                        "meal_types": metadata.meal_types,
                        "cuisine": metadata.cuisine,
                        "prep_minutes": metadata.prep_minutes,
                        "calories_per_serving": metadata.calories_per_serving,
                        "servings": metadata.servings,
                        "created_at": now,
                    }
                )
                chunk_counter += 1

        vectors = await self.embedder.embed_documents(
            [document["content"] for document in documents]
        )
        for document, vector in zip(documents, vectors, strict=True):
            document["content_vector"] = vector

        # Old chunks go only after the new ones are built and embedded: if
        # anything above raises, the previous version of the document is still
        # searchable rather than having been deleted for nothing.
        replaced = await self.delete_chunks_by_blob(source_blob)

        for start in range(0, len(documents), UPLOAD_BATCH_SIZE):
            batch = documents[start : start + UPLOAD_BATCH_SIZE]
            results = await self.search.upload_documents(documents=batch)
            failed = [r for r in results if not r.succeeded]
            if failed:
                raise RuntimeError(
                    f"{len(failed)} of {len(batch)} chunks rejected by the index; "
                    f"first error: {failed[0].error_message}"
                )

        logger.info(
            "Indexed document %s: %d recipe(s), %d chunk(s), %d replaced",
            document_id,
            len(recipes),
            len(documents),
            replaced,
        )
        return IndexResult(
            document_id=document_id,
            chunk_count=len(documents),
            recipe_count=len(recipes),
            replaced_chunks=replaced,
            title=titles[0] if titles else None,
            titles=titles,
            ocr_pages=ocr_result.page_count if ocr_result else 0,
            ocr_confidence=ocr_result.mean_confidence if ocr_result else None,
            ocr_cache_blob=ocr_result.cache_blob if ocr_result else None,
        )

    async def purge_document(
        self, document_id: str, source_blob: str, *, ocr_cache_blob: str | None = None
    ) -> int:
        """Remove a document's chunks, its blob, and its OCR transcription.

        The cache entry matters as much as the file. It holds the recipe's full
        text, keyed on the file's content hash - which cannot be recomputed
        once the bytes are gone - so without the path recorded on the row it
        would outlive everything it belonged to.

        Deleting it may cost another user a re-read: the cache is keyed on
        content, so two people who upload the same photograph share one entry.
        That is the right trade. A cache miss costs a page; a transcription
        that survives its own deletion is not a cost, it is a defect.
        """
        removed = await self.delete_chunks_by_document(document_id)
        await self.delete_blob(source_blob)
        if ocr_cache_blob:
            await self.delete_blob(ocr_cache_blob)
        return removed


__all__ = [
    "EmptyDocument",
    "IndexResult",
    "OcrNotPossible",
    "OcrUnavailable",
    "ParseError",
    "RecipeIndexer",
    "UnsupportedFileType",
    "chunk_key",
    "safe_blob_name",
]
