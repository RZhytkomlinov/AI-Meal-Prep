from __future__ import annotations

from fastapi import Depends

from config.clients import AzureClients
from cruds.user import UserCRUD
from dependencies.crud_deps import get_user_crud
from dependencies.db_deps import get_azure_clients
from rags.indexer import RecipeIndexer
from rags.retriever import RecipeRetriever
from services.cosmos_service import AgentContextRepository
from services.user import UserService


async def get_user_service(crud: UserCRUD = Depends(get_user_crud)) -> UserService:
    return UserService(crud)


async def get_agent_context_repo(
    clients: AzureClients = Depends(get_azure_clients),
) -> AgentContextRepository:
    return AgentContextRepository(clients.require_cosmos())


async def get_recipe_indexer(
    clients: AzureClients = Depends(get_azure_clients),
) -> RecipeIndexer:
    return RecipeIndexer(clients.require_search(), clients.require_blob_container())


async def get_recipe_retriever(
    clients: AzureClients = Depends(get_azure_clients),
) -> RecipeRetriever:
    return RecipeRetriever(clients.require_search())
