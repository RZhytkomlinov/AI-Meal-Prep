"""
Hybrid (keyword + vector) recipe retrieval, security-trimmed.

The filters here are the access control for recipe content, so they are built
from the authenticated user id only - never from anything the model produced.
``_escape`` guards the one OData injection vector: a single quote in a value.
"""

from __future__ import annotations

from typing import Any

from azure.search.documents.aio import SearchClient
from azure.search.documents.models import VectorizedQuery

from rags.embeddings import get_embeddings


def _escape(value: str) -> str:
    """OData string literals escape a quote by doubling it."""
    return str(value).replace("'", "''")


class RecipeRetriever:
    def __init__(self, search: SearchClient) -> None:
        self.search = search

    async def _hybrid(
        self, query: str, odata_filter: str, top_k: int, select: list[str]
    ) -> list[dict[str, Any]]:
        vector = await get_embeddings().aembed_query(query)
        results = await self.search.search(
            search_text=query,
            vector_queries=[
                VectorizedQuery(vector=vector, k_nearest_neighbors=top_k, fields="content_vector")
            ],
            filter=odata_filter,
            select=select,
            top=top_k,
        )
        return [dict(doc) async for doc in results]

    async def user_recipes(self, user_id: str, query: str, top_k: int = 5) -> list[dict[str, Any]]:
        """The caller's own uploads. Owning a document is enough; visibility
        does not restrict the owner."""
        return await self._hybrid(
            query,
            f"owner_user_id eq '{_escape(user_id)}'",
            top_k,
            ["id", "content", "source_blob"],
        )

    async def public_recipes(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        """Everyone's public uploads, whoever is asking."""
        return await self._hybrid(
            query,
            "visibility eq 'public'",
            top_k,
            ["id", "content", "owner_display_name"],
        )
