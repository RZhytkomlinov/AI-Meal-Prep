from azure.core.credentials import AzureKeyCredential
from azure.search.documents.indexes import SearchIndexClient
from azure.search.documents.indexes.models import (
    HnswAlgorithmConfiguration,
    SearchableField,
    SearchField,
    SearchFieldDataType,
    SearchIndex,
    SemanticConfiguration,
    SemanticField,
    SemanticPrioritizedFields,
    SemanticSearch,
    SimpleField,
    VectorSearch,
    VectorSearchProfile,
)

from config.settings import get_settings

_settings = get_settings()

fields = [
    # --- identity ---
    SimpleField(name="id", type=SearchFieldDataType.String, key=True),
    # filterable so re-indexing a file can delete its old chunks server-side
    SimpleField(name="source_blob", type=SearchFieldDataType.String, filterable=True),
    SimpleField(name="chunk_index", type=SearchFieldDataType.Int32, filterable=True, sortable=True),
    SimpleField(name="owner_user_id", type=SearchFieldDataType.String, filterable=True),
    # --- access control ---
    SimpleField(
        name="visibility", type=SearchFieldDataType.String, filterable=True
    ),  # "private" | "public"
    # --- attribution / traceability ---
    SimpleField(name="owner_display_name", type=SearchFieldDataType.String, filterable=False),
    # --- retrieval content ---
    SearchableField(name="content", type=SearchFieldDataType.String),  # the chunk text itself
    SearchField(
        name="content_vector",
        type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
        searchable=True,
        vector_search_dimensions=_settings.llm.embedding_dimensions,
        vector_search_profile_name=_settings.search.vector_profile_name,
    ),
    # --- freshness / sorting ---
    SimpleField(
        name="created_at", type=SearchFieldDataType.DateTimeOffset, filterable=True, sortable=True
    ),
]

vector_search = VectorSearch(
    algorithms=[HnswAlgorithmConfiguration(name="default-hnsw")],
    profiles=[
        VectorSearchProfile(
            name=_settings.search.vector_profile_name,
            algorithm_configuration_name="default-hnsw",
        )
    ],
)

# optional but worth having: semantic ranker improves relevance ordering on
# hybrid queries with near-zero extra code, only used if you pass query_type="semantic"
semantic_search = SemanticSearch(
    configurations=[
        SemanticConfiguration(
            name=_settings.search.semantic_config_name,
            prioritized_fields=SemanticPrioritizedFields(
                content_fields=[SemanticField(field_name="content")],
            ),
        )
    ]
)

index = SearchIndex(
    name=_settings.search.index_name,
    fields=fields,
    vector_search=vector_search,
    semantic_search=semantic_search,
)

if __name__ == "__main__":
    client = SearchIndexClient(_settings.search.endpoint, AzureKeyCredential(_settings.search.key))
    client.create_or_update_index(index)
    print(f"Index '{_settings.search.index_name}' created/updated.")
