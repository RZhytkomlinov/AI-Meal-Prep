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
Both fall back to ``DefaultAzureCredential`` when no key is supplied.

Everything here degrades rather than fails. If the package is missing or
Cosmos is not configured, the graph gets in-memory persistence and the API
still works - it just loses state on restart, which is acceptable locally and
loudly logged so it cannot be mistaken for production behaviour.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from config.logger import logger
from config.settings import Settings

CHECKPOINT_CONTAINER = "checkpoints"
STORE_CONTAINER = "agent_memory"


@dataclass(slots=True)
class Persistence:
    """What the graph needs to be compiled with."""

    checkpointer: Any
    store: Any
    durable: bool

    def describe(self) -> str:
        return (
            f"{type(self.checkpointer).__name__}/"
            f"{type(self.store).__name__}"
            f"{'' if self.durable else ' (in-memory, not durable)'}"
        )


def _in_memory() -> Persistence:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.store.memory import InMemoryStore

    return Persistence(checkpointer=InMemorySaver(), store=InMemoryStore(), durable=False)


async def create_persistence(settings: Settings, stack: AsyncExitStack) -> Persistence:
    """Build durable persistence, falling back to in-memory.

    ``stack`` is the application lifespan's exit stack: the async Cosmos saver
    is an async context manager, so its teardown is registered there rather
    than left to garbage collection.
    """
    if not settings.cosmos.endpoint:
        logger.warning(
            "COSMOS_ENDPOINT is not set: using in-memory checkpoints. A paused "
            "grocery review will not survive a restart."
        )
        return _in_memory()

    try:
        from langchain_azure_cosmosdb import CosmosDBSaver
    except ImportError:
        logger.warning(
            "langchain-azure-cosmosdb is not installed (run 'uv sync'): using "
            "in-memory checkpoints."
        )
        return _in_memory()

    # key=None makes the integration use DefaultAzureCredential.
    key = settings.cosmos.key or None

    try:
        checkpointer = await stack.enter_async_context(
            CosmosDBSaver.from_conn_info(
                endpoint=settings.cosmos.endpoint,
                key=key,
                database_name=settings.cosmos.database,
                container_name=CHECKPOINT_CONTAINER,
            )
        )
    except Exception:
        logger.exception("Could not open the Cosmos checkpointer; falling back to in-memory")
        return _in_memory()

    store = await _create_store(settings, stack, key)
    logger.info("Graph persistence: Cosmos DB (database %s)", settings.cosmos.database)
    return Persistence(checkpointer=checkpointer, store=store, durable=True)


async def _create_store(settings: Settings, stack: AsyncExitStack, key: str | None) -> Any:
    """The cross-thread store, for preferences learned across runs.

    Separate from the checkpointer on purpose: a checkpoint is one
    conversation's state and is disposable, whereas the store holds facts
    about a user that should outlive any single run.

    Construction is attempted two ways because the integration exposes both a
    ``from_conn_info`` context manager and a plain constructor depending on
    version; an in-memory store is the fallback.
    """
    try:
        from langchain_azure_cosmosdb import AsyncCosmosDBStore
    except ImportError:
        from langgraph.store.memory import InMemoryStore

        logger.info("No Cosmos store available; learned preferences are in-memory only")
        return InMemoryStore()

    kwargs = {
        "endpoint": settings.cosmos.endpoint,
        "key": key,
        "database_name": settings.cosmos.database,
        "container_name": STORE_CONTAINER,
    }

    if hasattr(AsyncCosmosDBStore, "from_conn_info"):
        try:
            return await stack.enter_async_context(AsyncCosmosDBStore.from_conn_info(**kwargs))
        except Exception:
            logger.exception("AsyncCosmosDBStore.from_conn_info failed; trying the constructor")

    try:
        return AsyncCosmosDBStore(**kwargs)
    except Exception:
        from langgraph.store.memory import InMemoryStore

        logger.exception("Could not open the Cosmos store; using in-memory")
        return InMemoryStore()


# --- long-term memory helpers ---------------------------------------------

MEMORY_NAMESPACE = "preferences"


def memory_namespace(user_id: str) -> tuple[str, str]:
    """Store namespaces are tuples; keyed per user so memories never cross."""
    return (MEMORY_NAMESPACE, str(user_id))


async def remember(store: Any, user_id: str, key: str, fact: str) -> None:
    """Record something learned about a user, for future runs."""
    if store is None:
        return
    try:
        await store.aput(memory_namespace(user_id), key, {"fact": fact})
    except Exception:
        logger.exception("Could not write memory %r for user %s", key, user_id)


async def recall(store: Any, user_id: str, limit: int = 20) -> list[dict[str, Any]]:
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
