"""Dependencies for the recipe/retrieval slice."""

from __future__ import annotations

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from config.clients import AzureClients
from config.settings import Settings
from cruds.recipe_document import RecipeDocumentCRUD
from dependencies.db_deps import get_app_settings, get_azure_clients, get_db_session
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
) -> RecipeIndexer:
    return RecipeIndexer(clients.require_search(), clients.require_blob_container(), settings)


async def get_recipe_retriever(
    clients: AzureClients = Depends(get_azure_clients),
    settings: Settings = Depends(get_app_settings),
) -> RecipeRetriever:
    return RecipeRetriever(clients.require_search(), settings)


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
