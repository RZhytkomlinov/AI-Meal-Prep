"""Embedding model accessor.

Separate from the chat model on purpose: the first version passed
``settings.model_name`` (a chat deployment, gpt-4o-mini) to
``init_embeddings``, which cannot produce vectors. ``LLM_EMBEDDING_MODEL``
names a real embedding deployment and must match the index's
``vector_search_dimensions``.
"""

from __future__ import annotations

from functools import lru_cache

from langchain.embeddings import init_embeddings

from config.settings import get_settings


@lru_cache(maxsize=1)
def get_embeddings():
    settings = get_settings()
    return init_embeddings(settings.llm.embedding_model)
