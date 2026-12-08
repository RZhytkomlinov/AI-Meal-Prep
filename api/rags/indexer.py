"""
Recipe ingestion: Blob is the source of truth, AI Search holds the chunks.

Fixes over the first version:
* Documents were written with a ``recipe_id`` field while the index declares
  ``id`` as its key, so every upload was rejected. ``source_blob`` and
  ``owner_display_name`` were never written at all, yet the retriever reads
  them.
* Clients were built at import time from module-level settings; they are
  injected now.
* Blob and Search calls are awaited through the async SDKs.

Still a stopgap: this reads whole files as UTF-8 text and splits on
characters. PDF/DOCX parsing, recipe-aware chunking and LLM metadata
extraction are the next phase; the upload path works end to end in the
meantime.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from azure.search.documents.aio import SearchClient
from azure.storage.blob.aio import ContainerClient
from langchain_text_splitters import RecursiveCharacterTextSplitter

from config.logger import logger
from rags.embeddings import get_embeddings

VISIBILITY_VALUES = ("private", "org", "public")

_splitter = RecursiveCharacterTextSplitter(chunk_size=800, chunk_overlap=100)


def safe_blob_name(filename: str) -> str:
    """Search document keys allow only letters, digits, ``_``, ``-`` and ``=``.

    Also drops any path components a client might send, so an upload named
    ``../../etc/passwd`` cannot escape the user's blob prefix.
    """
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = re.sub(r"[^A-Za-z0-9_\-=.]", "_", name)
    return cleaned or "upload"


class RecipeIndexer:
    def __init__(self, search: SearchClient, container: ContainerClient) -> None:
        self.search = search
        self.container = container

    async def _delete_existing_chunks(self, blob_path: str) -> int:
        """Remove chunks from a previous version of this file.

        Filters on ``source_blob``, which is filterable, so the match happens
        server-side. The old code paged through ``search("*")`` and compared
        id prefixes client-side, which silently missed anything past the
        first page of results.
        """
        results = await self.search.search(
            search_text="*",
            filter=f"source_blob eq '{blob_path}'",
            select=["id"],
            top=1000,
        )
        stale = [{"id": doc["id"]} async for doc in results]
        if stale:
            await self.search.delete_documents(documents=stale)
        return len(stale)

    async def ingest(
        self,
        *,
        user_id: str,
        display_name: str | None,
        filename: str,
        content: bytes,
        visibility: str = "private",
    ) -> dict[str, Any]:
        if visibility not in VISIBILITY_VALUES:
            raise ValueError(f"visibility must be one of {VISIBILITY_VALUES}")

        safe_name = safe_blob_name(filename)
        blob_path = f"{user_id}/{safe_name}"

        await self.container.upload_blob(name=blob_path, data=content, overwrite=True)
        removed = await self._delete_existing_chunks(blob_path)

        text = content.decode("utf-8", errors="ignore")
        chunks = _splitter.split_text(text)
        if not chunks:
            logger.warning("No text extracted from %s", blob_path)
            return {"status": "stored_no_text", "chunks": 0, "blob_path": blob_path}

        vectors = await get_embeddings().aembed_documents(chunks)
        now = datetime.now(UTC).isoformat()

        documents = [
            {
                "id": f"{user_id}_{safe_name}_{i}".replace(".", "_"),
                "owner_user_id": str(user_id),
                "owner_display_name": display_name or "",
                "visibility": visibility,
                "source_blob": blob_path,
                "chunk_index": i,
                "content": chunk,
                "content_vector": vector,
                "created_at": now,
            }
            # strict=True: a length mismatch means the embedding call dropped a
            # chunk, which must fail loudly rather than index a short document.
            for i, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True))
        ]
        await self.search.upload_documents(documents=documents)

        logger.info("Indexed %s: %d chunks (%d stale removed)", blob_path, len(documents), removed)
        return {
            "status": "indexed",
            "chunks": len(documents),
            "replaced_chunks": removed,
            "blob_path": blob_path,
            "visibility": visibility,
        }
