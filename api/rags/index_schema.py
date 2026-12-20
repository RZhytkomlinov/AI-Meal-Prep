"""
Azure AI Search index definition.

Run ``python -m rags.index_schema`` to create or update the index.

Written against azure-search-documents 12.x: ``SearchFieldDataType`` members
are upper-case there (the PascalCase aliases still resolve but are legacy),
and ``SearchField`` takes ``retrievable`` rather than ``hidden``.

Field design notes
------------------
* ``id`` is the key and must contain only letters, digits, ``_``, ``-`` and
  ``=``. It is ``<document_id>_<chunk_index>``.
* ``document_id`` groups the chunks of one upload, and ``source_blob`` is
  filterable so re-indexing a file can delete its previous chunks
  server-side. The first version wrote neither, then tried to find stale
  chunks by paging ``search("*")`` and matching id prefixes in Python, which
  silently missed everything past the first page of results.
* ``visibility``, ``allergens`` and ``diet_tags`` are filterable because they
  are the security and safety trim. A user must never retrieve someone
  else's private recipe, and a search can exclude allergens before the model
  ever sees a chunk.
* ``content_vector`` is not retrievable: returning 1536 floats per hit wastes
  bandwidth and we never use the vector client-side.
"""

from __future__ import annotations

from datetime import timedelta

from azure.core.credentials import AzureKeyCredential
from azure.identity import DefaultAzureCredential
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    CorsOptions,
    FreshnessScoringFunction,
    FreshnessScoringParameters,
    HnswAlgorithmConfiguration,
    HnswParameters,
    ScoringFunctionAggregation,
    ScoringProfile,
    SearchableField,
    SearchField,
    SearchFieldDataType,
    SearchIndex,
    SemanticConfiguration,
    SemanticField,
    SemanticPrioritizedFields,
    SemanticSearch,
    SimpleField,
    TextWeights,
    VectorSearch,
    VectorSearchAlgorithmMetric,
    VectorSearchProfile,
)

from config.settings import SearchSettings, Settings, get_settings
from observability.logger import configure_logging

HNSW_CONFIG_NAME = "recipes-hnsw"
SCORING_PROFILE_NAME = "recipes-boost"

# Section labels produced by rags.chunking. Stored so a query can target just
# ingredient lists ("what can I make with chickpeas") or just method text.
SECTIONS = ("title", "ingredients", "steps", "notes", "full")


def build_fields(settings: Settings) -> list[SearchField]:
    return [
        # --- identity ---
        SimpleField(name="id", type=SearchFieldDataType.STRING, key=True),
        SimpleField(
            name="document_id", type=SearchFieldDataType.STRING, filterable=True, sortable=True
        ),
        SimpleField(
            name="chunk_index", type=SearchFieldDataType.INT32, filterable=True, sortable=True
        ),
        # --- access control (the security trim) ---
        SimpleField(name="owner_user_id", type=SearchFieldDataType.STRING, filterable=True),
        SimpleField(
            name="visibility",
            type=SearchFieldDataType.STRING,
            filterable=True,
            facetable=True,
        ),
        # --- provenance, so an answer can cite its source ---
        SimpleField(name="owner_display_name", type=SearchFieldDataType.STRING),
        SimpleField(name="source_blob", type=SearchFieldDataType.STRING, filterable=True),
        SimpleField(name="filename", type=SearchFieldDataType.STRING, filterable=True),
        SimpleField(
            name="section", type=SearchFieldDataType.STRING, filterable=True, facetable=True
        ),
        # --- retrieval content ---
        SearchableField(
            name="title", type=SearchFieldDataType.STRING, analyzer_name="en.microsoft"
        ),
        SearchableField(
            name="content", type=SearchFieldDataType.STRING, analyzer_name="en.microsoft"
        ),
        SearchableField(
            name="ingredients",
            type=SearchFieldDataType.STRING,
            collection=True,
            facetable=True,
        ),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.SINGLE),  # type: ignore[operator]
            searchable=True,
            # No reason to ship the raw vector back to the caller.
            retrievable=False,
            vector_search_dimensions=settings.llm.embedding_dimensions,
            vector_search_profile_name=settings.search.vector_profile_name,
        ),
        # --- extracted metadata (filters and facets) ---
        SimpleField(
            name="allergens",
            type=SearchFieldDataType.Collection(SearchFieldDataType.STRING),  # type: ignore[operator]
            filterable=True,
            facetable=True,
        ),
        SimpleField(
            name="diet_tags",
            type=SearchFieldDataType.Collection(SearchFieldDataType.STRING),  # type: ignore[operator]
            filterable=True,
            facetable=True,
        ),
        SimpleField(
            name="meal_types",
            type=SearchFieldDataType.Collection(SearchFieldDataType.STRING),  # type: ignore[operator]
            filterable=True,
            facetable=True,
        ),
        SimpleField(
            name="cuisine", type=SearchFieldDataType.STRING, filterable=True, facetable=True
        ),
        SimpleField(
            name="prep_minutes",
            type=SearchFieldDataType.INT32,
            filterable=True,
            sortable=True,
            facetable=True,
        ),
        SimpleField(
            name="calories_per_serving",
            type=SearchFieldDataType.INT32,
            filterable=True,
            sortable=True,
        ),
        SimpleField(name="servings", type=SearchFieldDataType.INT32, filterable=True),
        # --- freshness ---
        SimpleField(
            name="created_at",
            type=SearchFieldDataType.DATE_TIME_OFFSET,
            filterable=True,
            sortable=True,
        ),
    ]


def build_vector_search(search: SearchSettings) -> VectorSearch:
    return VectorSearch(
        algorithms=[
            HnswAlgorithmConfiguration(
                name=HNSW_CONFIG_NAME,
                parameters=HnswParameters(
                    # Defaults, stated explicitly so the trade-off is visible:
                    # m/ef_construction buy recall at index time, ef_search at
                    # query time.
                    m=4,
                    ef_construction=400,
                    ef_search=500,
                    metric=VectorSearchAlgorithmMetric.COSINE,
                ),
            )
        ],
        profiles=[
            VectorSearchProfile(
                name=search.vector_profile_name,
                algorithm_configuration_name=HNSW_CONFIG_NAME,
            )
        ],
    )


def build_semantic_search(search: SearchSettings) -> SemanticSearch:
    """Semantic (L2) reranking.

    Needs the Basic tier or higher with semantic ranker enabled. Queries pass
    ``query_type="semantic"`` only when ``SEARCH_USE_SEMANTIC_RANKER`` is on,
    so a Free-tier service still works - it just loses the rerank.
    """
    return SemanticSearch(
        configurations=[
            SemanticConfiguration(
                name=search.semantic_config_name,
                prioritized_fields=SemanticPrioritizedFields(
                    title_field=SemanticField(field_name="title"),
                    content_fields=[SemanticField(field_name="content")],
                    keywords_fields=[
                        SemanticField(field_name="ingredients"),
                        SemanticField(field_name="cuisine"),
                    ],
                ),
            )
        ]
    )


def build_scoring_profiles() -> list[ScoringProfile]:
    """Boost a title match over a body match, and recent uploads slightly.

    A user searching "carbonara" means the recipe called carbonara, not every
    recipe that mentions it in a note.
    """
    return [
        ScoringProfile(
            name=SCORING_PROFILE_NAME,
            text_weights=TextWeights(weights={"title": 3.0, "content": 1.0, "ingredients": 1.5}),
            functions=[
                FreshnessScoringFunction(
                    field_name="created_at",
                    boost=1.3,
                    parameters=FreshnessScoringParameters(boosting_duration=timedelta(days=90)),
                    interpolation="linear",
                )
            ],
            function_aggregation=ScoringFunctionAggregation.SUM,
        )
    ]


def build_index(settings: Settings) -> SearchIndex:
    return SearchIndex(
        name=settings.search.index_name,
        fields=build_fields(settings),
        vector_search=build_vector_search(settings.search),
        semantic_search=build_semantic_search(settings.search),
        scoring_profiles=build_scoring_profiles(),
        cors_options=CorsOptions(allowed_origins=["*"], max_age_in_seconds=60),
    )


def main(settings: Settings) -> None:
    configure_logging(settings)
    if not settings.search.endpoint:
        raise SystemExit("SEARCH_ENDPOINT is not set")

    # Index management is a one-off admin action, so the synchronous client is
    # the right choice here - unlike the request path, which uses .aio.
    credential = (
        AzureKeyCredential(settings.search.key)
        if settings.search.uses_key
        else DefaultAzureCredential()
    )
    client = SearchIndexClient(settings.search.endpoint, credential)
    result = client.create_or_update_index(build_index(settings))
    print(f"Index '{result.name}' created/updated with {len(result.fields)} fields.")


if __name__ == "__main__":
    # Composition root: this process resolves its settings exactly once.
    main(get_settings())
