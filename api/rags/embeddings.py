"""
Embeddings: a separate deployment from the chat model, batched and retried.

The first version called ``init_embeddings(settings.model_name)`` with the
chat deployment (gpt-4o-mini), which cannot produce vectors at all, and
embedded every chunk of a file in one unbounded call with no retry. A single
throttled request there failed the whole upload.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Protocol, TypeVar, cast

from langchain.embeddings import init_embeddings
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from config.llm import AzureOpenAIAuth, azure_openai_auth
from config.settings import Settings
from observability.logger import logger

T = TypeVar("T")


class EmbeddingModel(Protocol):
    """The two calls ``Embedder`` makes, so a test fake satisfies the type."""

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def aembed_query(self, text: str) -> list[float]: ...


class EmbeddingError(RuntimeError):
    """Embedding failed after exhausting retries."""


def _batched(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i : i + size]) for i in range(0, len(items), size)]


async def _with_retry(coro_factory: Callable[[], Awaitable[T]], *, attempts: int, what: str) -> T:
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
    """Embedding client bound to one ``Settings``.

    Built once in the application lifespan and reached through
    ``dependencies.model_deps.get_embedder``. The underlying client is created
    on first use, so constructing an ``Embedder`` needs no credentials; tests
    pass ``client`` to skip the model entirely.
    """

    def __init__(self, settings: Settings, client: EmbeddingModel | None = None) -> None:
        self.settings = settings
        self._client = client
        self._auth: AzureOpenAIAuth | None = None

    @property
    def client(self) -> EmbeddingModel:
        if self._client is None:
            self._auth = azure_openai_auth(self.settings, self.settings.llm.embedding_model)
            self._client = cast(
                EmbeddingModel,
                init_embeddings(self.settings.llm.embedding_model, **self._auth.kwargs),
            )
        return self._client

    async def aclose(self) -> None:
        """Close the token credentials, if the client was ever built."""
        if self._auth is not None:
            await self._auth.aclose()
            self._auth = None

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
        client = self.client
        vectors: list[list[float]] = []

        for index, batch in enumerate(_batched(texts, size), start=1):
            result = await _with_retry(
                partial(client.aembed_documents, batch),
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

        logger.info("Embedded %d texts in %d batch(es)", len(texts), len(_batched(texts, size)))
        return vectors

    async def embed_query(self, text: str, *, attempts: int = 3) -> list[float]:
        """Embed a single search query. Fewer retries: a user is waiting."""
        client = self.client
        return await _with_retry(
            lambda: client.aembed_query(text), attempts=attempts, what="embedding query"
        )

    async def warm_up(self) -> bool:
        """Embed a trivial string to surface credential and deployment problems
        at startup rather than on a user's first search."""
        try:
            await asyncio.wait_for(self.embed_query("warm up", attempts=1), timeout=15)
            return True
        except Exception as exc:
            logger.warning("Embedding warm-up failed: %s: %s", type(exc).__name__, exc)
            return False
