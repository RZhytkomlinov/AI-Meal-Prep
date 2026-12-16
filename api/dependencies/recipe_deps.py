"""Dependencies for the recipe/retrieval slice."""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from config.clients import AzureClients
from config.settings import Settings
from cruds.recipe_document import RecipeDocumentCRUD
from dependencies.db_deps import get_app_settings, get_azure_clients, get_db_session
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.indexer import RecipeIndexer
from rags.ingestion_queue import QueueBackend
from rags.retriever import RecipeRetriever
from services.recipe_service import RecipeService


async def get_recipe_document_crud(
    session: AsyncSession = Depends(get_db_session),
) -> RecipeDocumentCRUD:
    return RecipeDocumentCRUD(session)


def get_embedder(request: Request) -> Embedder:
    """The embedding client created in the application lifespan.

    Missing means the deployment could not be built - almost always an absent
    AZURE_OPENAI_ENDPOINT - and both search and ingestion need it, so this
    fails loudly rather than returning something that embeds nothing.
    """
    embedder: Embedder | None = getattr(request.app.state, "embedder", None)
    if embedder is None:
        raise RuntimeError(
            "Embeddings are not initialised; check AZURE_OPENAI_ENDPOINT and "
            "LLM_EMBEDDING_MODEL, and the application lifespan"
        )
    return embedder


def get_metadata_extractor(request: Request) -> MetadataExtractor:
    """The tagging model created in the application lifespan.

    Unlike the embedder this is never None in a running app: the lifespan
    falls back to a model-less extractor, which still produces the
    deterministic allergen tags.
    """
    extractor: MetadataExtractor | None = getattr(request.app.state, "metadata_extractor", None)
    if extractor is None:
        raise RuntimeError("Metadata extractor not initialised; check the application lifespan")
    return extractor


async def get_recipe_indexer(
    clients: AzureClients = Depends(get_azure_clients),
    settings: Settings = Depends(get_app_settings),
    embedder: Embedder = Depends(get_embedder),
    extractor: MetadataExtractor = Depends(get_metadata_extractor),
) -> RecipeIndexer:
    return RecipeIndexer(
        clients.require_search(),
        clients.require_blob_container(),
        settings,
        embedder=embedder,
        extractor=extractor,
    )


async def get_recipe_retriever(
    clients: AzureClients = Depends(get_azure_clients),
    settings: Settings = Depends(get_app_settings),
    embedder: Embedder = Depends(get_embedder),
) -> RecipeRetriever:
    return RecipeRetriever(clients.require_search(), settings, embedder=embedder)


def get_ingestion_queue(request: Request) -> QueueBackend:
    """The queue backend created in the application lifespan."""
    queue: QueueBackend | None = getattr(request.app.state, "ingestion_queue", None)
    if queue is None:
        raise RuntimeError(
            "Ingestion queue not initialised; check the application lifespan "
            "and that Blob Storage is configured"
        )
    return queue


async def get_recipe_service(
    crud: RecipeDocumentCRUD = Depends(get_recipe_document_crud),
    indexer: RecipeIndexer = Depends(get_recipe_indexer),
    queue: QueueBackend = Depends(get_ingestion_queue),
    settings: Settings = Depends(get_app_settings),
) -> RecipeService:
    return RecipeService(crud=crud, indexer=indexer, queue=queue, settings=settings)
