"""
Recipe retrieval.

Hybrid search (BM25 keyword + vector) with optional semantic reranking.

Two things beyond the first version matter most:

* **Deduplication by recipe.** The index stores several chunks per recipe -
  title, ingredients, method, notes - and a plain top-k returns four chunks of
  the same dish instead of four dishes. Results are collapsed to the best
  chunk per ``document_id``, which is why ``top`` is over-fetched.
* **Citations.** Each hit carries its document id, title, source file and
  score, so an answer built on retrieved text can say where it came from and
  the user can check it.

Access control is the filter, built in ``rags.filters`` from the
authenticated user id - never from anything a model produced.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from azure.search.documents.aio import SearchClient
from azure.search.documents.models import QueryType, VectorizedQuery

from config.logger import logger
from config.settings import Settings
from rags.allergens import normalise_allergen
from rags.embeddings import Embedder
from rags.filters import RecipeFilters, build_filter

# Fields worth returning. content_vector is excluded: it is not retrievable
# and would be wasted bandwidth anyway.
DEFAULT_SELECT = [
    "id",
    "document_id",
    "chunk_index",
    "section",
    "title",
    "content",
    "filename",
    "source_blob",
    "owner_display_name",
    "visibility",
    "cuisine",
    "diet_tags",
    "meal_types",
    "allergens",
    "prep_minutes",
    "servings",
    "calories_per_serving",
    "created_at",
]

FACETABLE = ["cuisine", "diet_tags", "meal_types", "allergens", "section"]


@dataclass(slots=True)
class RecipeHit:
    document_id: str
    title: str
    content: str
    score: float
    section: str
    filename: str | None = None
    cuisine: str | None = None
    diet_tags: list[str] = field(default_factory=list)
    allergens: list[str] = field(default_factory=list)
    prep_minutes: int | None = None
    servings: int | None = None
    owner_display_name: str | None = None
    reranker_score: float | None = None
    # Other chunks of the same recipe that also matched, kept so an answer can
    # quote the ingredient list even when the method chunk ranked highest.
    extra_chunks: list[str] = field(default_factory=list)

    def citation(self) -> str:
        source = self.filename or self.document_id
        return f"{self.title} ({source})"


@dataclass(slots=True)
class SearchOutcome:
    hits: list[RecipeHit]
    facets: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    total: int | None = None
    used_semantic: bool = False


class RecipeRetriever:
    def __init__(
        self, search: SearchClient, settings: Settings, embedder: Embedder | None = None
    ) -> None:
        self.search = search
        self.settings = settings
        self.embedder = embedder or Embedder(settings)

    async def search_recipes(
        self,
        query: str,
        *,
        filters: RecipeFilters,
        top_k: int = 5,
        include_facets: bool = False,
        use_semantic: bool | None = None,
    ) -> SearchOutcome:
        """One hybrid query, deduplicated to one hit per recipe."""
        query = (query or "").strip()
        if not query:
            return SearchOutcome(hits=[])

        odata = build_filter(filters)
        semantic = (
            self.settings.search.use_semantic_ranker if use_semantic is None else use_semantic
        )

        # Over-fetch: several chunks of one recipe can occupy the top slots, so
        # fetching top_k would often collapse to fewer than top_k recipes.
        fetch = min(max(top_k * 4, 20), 100)

        vector = await self.embedder.embed_query(query)
        kwargs: dict[str, Any] = {
            "search_text": query,
            "vector_queries": [
                VectorizedQuery(vector=vector, k_nearest_neighbors=fetch, fields="content_vector")
            ],
            "filter": odata,
            "select": DEFAULT_SELECT,
            "top": fetch,
            "include_total_count": True,
        }
        if include_facets:
            kwargs["facets"] = FACETABLE
        if semantic:
            kwargs["query_type"] = QueryType.SEMANTIC
            kwargs["semantic_configuration_name"] = self.settings.search.semantic_config_name
        else:
            kwargs["scoring_profile"] = self.settings.search.scoring_profile_name

        try:
            results = await self.search.search(**kwargs)
            documents = [document async for document in results]
            facets = await results.get_facets() if include_facets else {}
            total = await results.get_count()
        except Exception as exc:
            if semantic:
                # The semantic ranker needs the Basic tier or higher with the
                # feature enabled. Rather than fail the search, drop the rerank
                # and say so once.
                logger.warning(
                    "Semantic search failed (%s); retrying without the reranker. "
                    "Set SEARCH_USE_SEMANTIC_RANKER=false to skip this.",
                    type(exc).__name__,
                )
                return await self.search_recipes(
                    query,
                    filters=filters,
                    top_k=top_k,
                    include_facets=include_facets,
                    use_semantic=False,
                )
            raise

        hits = self._collapse(documents, top_k)
        logger.info(
            "Search %r -> %d chunk(s) -> %d recipe(s)%s",
            query[:60],
            len(documents),
            len(hits),
            " (semantic)" if semantic else "",
        )
        return SearchOutcome(
            hits=hits, facets=facets or {}, total=total, used_semantic=bool(semantic)
        )

    @staticmethod
    def _collapse(documents: list[dict[str, Any]], top_k: int) -> list[RecipeHit]:
        """Keep the best-scoring chunk per recipe, attaching the rest."""
        best: dict[str, RecipeHit] = {}

        for document in documents:
            document_id = str(document.get("document_id") or document.get("id"))
            score = float(document.get("@search.score") or 0.0)
            reranker = document.get("@search.reranker_score")
            content = document.get("content") or ""

            existing = best.get(document_id)
            if existing is None:
                best[document_id] = RecipeHit(
                    document_id=document_id,
                    title=document.get("title") or "Untitled recipe",
                    content=content,
                    score=score,
                    section=document.get("section") or "full",
                    filename=document.get("filename"),
                    cuisine=document.get("cuisine"),
                    diet_tags=list(document.get("diet_tags") or []),
                    allergens=list(document.get("allergens") or []),
                    prep_minutes=document.get("prep_minutes"),
                    servings=document.get("servings"),
                    owner_display_name=document.get("owner_display_name") or None,
                    reranker_score=float(reranker) if reranker is not None else None,
                )
                continue

            # Rank by the reranker when present, since that is the ordering the
            # service applied; otherwise by BM25/vector score.
            current_rank = (
                existing.reranker_score if existing.reranker_score is not None else existing.score
            )
            new_rank = float(reranker) if reranker is not None else score
            if new_rank > current_rank:
                if len(existing.extra_chunks) < 3:
                    existing.extra_chunks.append(existing.content)
                existing.content = content
                existing.score = score
                existing.section = document.get("section") or existing.section
                existing.reranker_score = float(reranker) if reranker is not None else None
            elif len(existing.extra_chunks) < 3 and content:
                existing.extra_chunks.append(content)

        ordered = sorted(
            best.values(),
            key=lambda hit: hit.reranker_score if hit.reranker_score is not None else hit.score,
            reverse=True,
        )
        return ordered[:top_k]

    # --- the two scoped entry points ---------------------------------------

    async def user_recipes(
        self,
        user_id: str,
        query: str,
        *,
        top_k: int = 5,
        include_public: bool = False,
        exclude_allergens: list[str] | None = None,
        **narrowing: Any,
    ) -> SearchOutcome:
        """The caller's own uploads, optionally plus public ones."""
        return await self.search_recipes(
            query,
            filters=RecipeFilters(
                owner_user_id=str(user_id),
                include_public=include_public,
                exclude_allergens=_canonical(exclude_allergens),
                **narrowing,
            ),
            top_k=top_k,
        )

    async def public_recipes(
        self,
        query: str,
        *,
        top_k: int = 10,
        exclude_allergens: list[str] | None = None,
        include_facets: bool = False,
        **narrowing: Any,
    ) -> SearchOutcome:
        """Public uploads only, whoever is asking.

        ``visibility`` is pinned here rather than passed in, so this method
        cannot be made to return private content by a caller's arguments.
        """
        return await self.search_recipes(
            query,
            filters=RecipeFilters(
                visibility="public",
                exclude_allergens=_canonical(exclude_allergens),
                **narrowing,
            ),
            top_k=top_k,
            include_facets=include_facets,
        )


def _canonical(allergens: list[str] | None) -> list[str]:
    """Map user-entered allergies onto canonical index values.

    An unrecognised term is kept as-is: dropping it would quietly widen the
    search, which is the wrong direction for a safety filter.
    """
    if not allergens:
        return []
    out: list[str] = []
    for raw in allergens:
        if not str(raw).strip():
            continue
        out.append(normalise_allergen(str(raw)) or str(raw).strip().lower())
    return sorted(set(out))
