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
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from azure.search.documents.aio import SearchClient
from azure.storage.blob.aio import ContainerClient

from config.logger import logger
from config.settings import Settings
from rags.chunking import chunk_file
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor, RecipeMetadata
from rags.parsers import ParseError, UnsupportedFileType, parse

# Search rejects a batch over 1000 documents; vectors make them large, so the
# batch is smaller than the hard cap.
UPLOAD_BATCH_SIZE = 100

# Document keys may contain only letters, digits, '_', '-' and '='.
_UNSAFE_KEY_CHARS = re.compile(r"[^A-Za-z0-9_\-=]")


class EmptyDocument(ValueError):
    """Parsed successfully but yielded nothing worth indexing."""


@dataclass(slots=True)
class IndexResult:
    document_id: str
    chunk_count: int
    recipe_count: int
    replaced_chunks: int
    title: str | None
    titles: list[str] = field(default_factory=list)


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
    """The ingestion pipeline for one uploaded file.

    Every collaborator is an argument: the embedding deployment and the
    tagging model used to be reached through module-level caches, which made
    this class untestable without monkeypatching them and meant two indexers
    could not run against different settings.
    """

    def __init__(
        self,
        search: SearchClient,
        container: ContainerClient,
        settings: Settings,
        *,
        embedder: Embedder,
        extractor: MetadataExtractor,
    ) -> None:
        self.search = search
        self.container = container
        self.settings = settings
        self.embedder = embedder
        self.extractor = extractor

    # --- blob ---------------------------------------------------------------

    async def upload_blob(self, blob_path: str, content: bytes, content_type: str | None) -> None:
        from azure.storage.blob import ContentSettings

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
        from azure.core.exceptions import ResourceNotFoundError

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
    ) -> IndexResult:
        """Parse, chunk, tag, embed and index one uploaded file.

        Raises ``UnsupportedFileType``, ``ParseError`` or ``EmptyDocument`` for
        problems that are the file's fault and should be reported to the user
        rather than retried.
        """
        if content is None:
            content = await self.download_blob(source_blob)

        parsed = parse(filename, content)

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
        )

    async def purge_document(self, document_id: str, source_blob: str) -> int:
        """Remove a document's chunks and its blob."""
        removed = await self.delete_chunks_by_document(document_id)
        await self.delete_blob(source_blob)
        return removed


__all__ = [
    "EmptyDocument",
    "IndexResult",
    "ParseError",
    "RecipeIndexer",
    "UnsupportedFileType",
    "chunk_key",
    "safe_blob_name",
]
