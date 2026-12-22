"""Dependencies for the recipe/retrieval slice."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from config.clients import AzureClients
from config.settings import Settings
from cruds.recipe_document import RecipeDocumentCRUD
from dependencies.db_deps import (
    get_app_settings,
    get_azure_clients,
    get_db_session,
    get_external,
)
from dependencies.model_deps import get_embedder, get_metadata_extractor
from external_services import ExternalServices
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


async def get_recipe_indexer(
    clients: AzureClients = Depends(get_azure_clients),
    settings: Settings = Depends(get_app_settings),
    embedder: Embedder = Depends(get_embedder),
    extractor: MetadataExtractor = Depends(get_metadata_extractor),
) -> RecipeIndexer:
    # Deliberately no OCR. Request handlers use this indexer only to write a
    # blob and to purge a deleted document's chunks; `index_document` - the one
    # method that can reach Document Intelligence - belongs to the worker. A
    # request that could OCR would be a request that can block for twenty
    # seconds and bill a page.
    return RecipeIndexer(
        clients.require_search(),
        clients.require_blob_container(),
        settings,
        embedder,
        extractor,
    )


async def get_recipe_retriever(
    clients: AzureClients = Depends(get_azure_clients),
    settings: Settings = Depends(get_app_settings),
    embedder: Embedder = Depends(get_embedder),
) -> RecipeRetriever:
    return RecipeRetriever(clients.require_search(), settings, embedder)


def get_ingestion_queue(external: ExternalServices = Depends(get_external)) -> QueueBackend:
    """The ingestion queue backend."""
    queue = external.ingestion_queue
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
