"""
Graph persistence: the checkpointer and the long-term memory store.

Why the hand-rolled saver is gone
---------------------------------
``agent/checkpointer.py`` implemented ``BaseCheckpointSaver`` by hand against
Cosmos. It had no async methods, so ``ainvoke`` could not use it; it had no
``put_writes``, which LangGraph needs to resume after an ``interrupt()``; and
it serialised checkpoints with ``json.dumps(..., default=str)``, which cannot
round-trip message objects - so the state that came back was not the state
that went in. The human review step could never have resumed through it.

``langchain-azure-cosmosdb`` provides maintained implementations instead:
``CosmosDBSaver`` for checkpoints and ``AsyncCosmosDBStore`` for the store.
Both are handed the Cosmos client ``AzureClients`` already built, so auth is
decided and the connection is closed in one place.

Everything here degrades rather than fails. If Cosmos is unreachable or
not configured, the graph gets in-memory persistence and the API
still works - it just loses state on restart, which is acceptable locally and
loudly logged so it cannot be mistaken for production behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from azure.cosmos import PartitionKey
from azure.cosmos.aio import CosmosClient
from langchain_azure_cosmosdb import AsyncCosmosDBStore, CosmosDBSaver
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from config.clients import AzureClients
from config.logger import logger
from config.settings import Settings

CHECKPOINT_CONTAINER = "checkpoints"
STORE_CONTAINER = "agent_memory"
# Fixed by ``CosmosDBSaver``: it reads and writes by this key. Terraform's
# ``checkpoints`` container has to match.
CHECKPOINT_PARTITION_KEY = "/partition_key"


@dataclass(slots=True)
class Persistence:
    """What the graph needs to be compiled with."""

    checkpointer: BaseCheckpointSaver
    store: BaseStore
    durable: bool

    def describe(self) -> str:
        return (
            f"{type(self.checkpointer).__name__}/"
            f"{type(self.store).__name__}"
            f"{'' if self.durable else ' (in-memory, not durable)'}"
        )


def _in_memory() -> Persistence:
    return Persistence(checkpointer=InMemorySaver(), store=InMemoryStore(), durable=False)


async def create_persistence(settings: Settings, clients: AzureClients) -> Persistence:
    """Build durable persistence on the shared Cosmos client, or fall back.

    Nothing is opened here, so there is nothing to close: ``clients`` owns the
    connection.
    """
    if clients.cosmos is None:
        logger.warning(
            "COSMOS_ENDPOINT is not set: using in-memory checkpoints. A paused "
            "grocery review will not survive a restart."
        )
        return _in_memory()

    try:
        # A read when both exist. Creating them needs key auth (the local
        # emulator); deployed, Terraform owns them.
        database = await clients.cosmos.create_database_if_not_exists(settings.cosmos.database)
        container = await database.create_container_if_not_exists(
            id=CHECKPOINT_CONTAINER,
            partition_key=PartitionKey(path=CHECKPOINT_PARTITION_KEY),
        )
        checkpointer = CosmosDBSaver(container)
    except Exception:
        logger.exception("Could not open the Cosmos checkpointer; falling back to in-memory")
        return _in_memory()

    store = await _create_store(settings, clients.cosmos)
    logger.info("Graph persistence: Cosmos DB (database %s)", settings.cosmos.database)
    return Persistence(checkpointer=checkpointer, store=store, durable=True)


async def _create_store(settings: Settings, client: CosmosClient) -> BaseStore:
    """The cross-thread store, for preferences learned across runs.

    Separate from the checkpointer on purpose: a checkpoint is one
    conversation's state and is disposable, whereas the store holds facts
    about a user that should outlive any single run.
    """
    try:
        store = AsyncCosmosDBStore(
            client, database_name=settings.cosmos.database, container_name=STORE_CONTAINER
        )
        await store.setup()
    except Exception:
        logger.exception("Could not open the Cosmos store; using in-memory")
        return InMemoryStore()
    return store


# --- long-term memory helpers ---------------------------------------------

MEMORY_NAMESPACE = "preferences"


def memory_namespace(user_id: str) -> tuple[str, str]:
    """Store namespaces are tuples; keyed per user so memories never cross."""
    return (MEMORY_NAMESPACE, str(user_id))


async def remember(store: BaseStore | None, user_id: str, key: str, fact: str) -> None:
    """Record something learned about a user, for future runs."""
    if store is None:
        return
    try:
        await store.aput(memory_namespace(user_id), key, {"fact": fact})
    except Exception:
        logger.exception("Could not write memory %r for user %s", key, user_id)


async def recall(store: BaseStore | None, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """Everything remembered about a user, for the generator's prompt."""
    if store is None:
        return []
    try:
        items = await store.asearch(memory_namespace(user_id), limit=limit)
    except Exception:
        logger.exception("Could not read memories for user %s", user_id)
        return []

    memories = []
    for item in items:
        value = getattr(item, "value", None)
        if isinstance(value, dict):
            memories.append(value)
    return memories
