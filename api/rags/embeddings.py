"""
Embeddings: a separate deployment from the chat model, batched and retried.

The first version called ``init_embeddings(settings.model_name)`` with the
chat deployment (gpt-4o-mini), which cannot produce vectors at all, and
embedded every chunk of a file in one unbounded call with no retry. A single
throttled request there failed the whole upload.

The second version fixed the model but reached for its client through a
module-level ``@lru_cache`` built from ``get_settings()``. That is a global in
all but name: it made the embedding client ambient, so a test had to
monkeypatch the cache to avoid a live endpoint and two call sites could not
use different settings. ``Embedder`` takes its client and its settings as
arguments; ``build_embedder`` is called once from the application lifespan.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any, Protocol

from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from config.logger import logger
from config.model_auth import AzureOpenAIAuth, azure_openai_auth
from config.settings import Settings


class EmbeddingError(RuntimeError):
    """Embedding failed after exhausting retries."""


class EmbeddingClient(Protocol):
    """The slice of LangChain's ``Embeddings`` interface actually used.

    Narrow on purpose: a test fake implements two methods rather than
    subclassing the SDK.
    """

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def aembed_query(self, text: str) -> list[float]: ...


def _batched(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


async def _with_retry(coro_factory, *, attempts: int, what: str):
    """Exponential backoff with jitter.

    Embedding endpoints throttle with 429s under load, and a fixed-delay retry
    from several workers re-collides; jitter spreads them out.
    """
    async for attempt in AsyncRetrying(
        stop=stop_after_attempt(attempts),
        wait=wait_exponential_jitter(initial=1, max=30),
        retry=retry_if_exception_type(Exception),
        reraise=True,
    ):
        with attempt:
            return await coro_factory()
    raise EmbeddingError(f"{what} failed after {attempts} attempts")  # pragma: no cover


class Embedder:
    """Wraps one embedding deployment with batching, retries and a dimension
    check. Injected into the indexer and the retriever."""

    def __init__(
        self,
        client: EmbeddingClient,
        settings: Settings,
        *,
        auth: AzureOpenAIAuth | None = None,
    ) -> None:
        self.client = client
        self.settings = settings
        # Held only so the credentials behind the token provider can be closed
        # on shutdown. A test passes a fake client and no auth.
        self.auth = auth

    async def embed_documents(
        self, texts: Sequence[str], *, batch_size: int | None = None, attempts: int = 4
    ) -> list[list[float]]:
        """Embed many texts, in batches, preserving input order.

        Batches are embedded sequentially rather than with ``asyncio.gather``:
        the point of batching is to stay under the endpoint's rate limit, and
        firing every batch at once defeats that.
        """
        if not texts:
            return []

        size = batch_size or self.settings.ingestion.embedding_batch_size
        batches = _batched(texts, size)
        vectors: list[list[float]] = []

        for index, batch in enumerate(batches, start=1):
            result = await _with_retry(
                lambda b=batch: self.client.aembed_documents(b),
                attempts=attempts,
                what=f"embedding batch {index}",
            )
            if len(result) != len(batch):
                raise EmbeddingError(
                    f"Embedding returned {len(result)} vectors for {len(batch)} inputs"
                )
            vectors.extend(result)

        expected = self.settings.llm.embedding_dimensions
        if vectors and len(vectors[0]) != expected:
            # A dimension mismatch here fails later as an opaque Search error,
            # so catch it at the source.
            raise EmbeddingError(
                f"Embedding model returned {len(vectors[0])} dimensions but the index "
                f"expects {expected}. Check LLM_EMBEDDING_MODEL and "
                f"LLM_EMBEDDING_DIMENSIONS."
            )

        logger.info("Embedded %d texts in %d batch(es)", len(texts), len(batches))
        return vectors

    async def embed_query(self, text: str, *, attempts: int = 3) -> list[float]:
        """Embed a single search query. Fewer retries: a user is waiting."""
        return await _with_retry(
            lambda: self.client.aembed_query(text), attempts=attempts, what="embedding query"
        )

    async def aclose(self) -> None:
        """Close the credentials behind the token provider, if there are any."""
        if self.auth is not None:
            await self.auth.aclose()

    async def warm_up(self) -> bool:
        """Embed a trivial string to surface credential and deployment
        problems at startup rather than on a user's first search."""
        try:
            await asyncio.wait_for(self.embed_query("warm up", attempts=1), timeout=15)
            return True
        except Exception as exc:
            logger.warning("Embedding warm-up failed: %s: %s", type(exc).__name__, exc)
            return False


def build_embedder(settings: Settings) -> Embedder:
    """Build the embedding client from settings.

    Called once from the application lifespan (and from the worker's own entry
    point), never at import time: constructing it reads credentials, which is
    why the old import-time version made tests need live Azure.
    """
    from langchain.embeddings import init_embeddings

    auth = azure_openai_auth(settings, settings.llm.embedding_model)
    client: Any = init_embeddings(settings.llm.embedding_model, **auth.kwargs)
    return Embedder(client, settings, auth=auth)


__all__ = ["Embedder", "EmbeddingClient", "EmbeddingError", "build_embedder"]
