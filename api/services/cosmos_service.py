"""
Per-user application state in Cosmos DB.

Everything is partitioned by ``user_id`` so one agent run loads a user's whole
context from a single partition instead of joining across containers.

Rewritten to the async SDK: these were synchronous calls made from ``async def``
endpoints, which blocks the event loop for the duration of every round trip.

Containers (partition key ``/user_id`` on each):
  week_plans, pantry, grocery_lists, memory, checkpoints
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from azure.cosmos.aio import DatabaseProxy
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from observability.logger import logger

CONTAINERS = ("week_plans", "pantry", "grocery_lists", "memory", "checkpoints")


class CosmosRepository:
    """Thin typed wrapper over one container."""

    def __init__(self, database: DatabaseProxy, container_name: str) -> None:
        self._container = database.get_container_client(container_name)
        self.name = container_name

    async def upsert(self, user_id: str, doc_id: str, data: dict[str, Any]) -> dict[str, Any]:
        item = {
            "id": doc_id,
            "user_id": user_id,
            "updated_at": datetime.now(UTC).isoformat(),
            **data,
        }
        return await self._container.upsert_item(item)

    async def get(self, user_id: str, doc_id: str) -> dict[str, Any] | None:
        try:
            return await self._container.read_item(item=doc_id, partition_key=user_id)
        except CosmosResourceNotFoundError:
            return None

    async def query_by_user(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        results = self._container.query_items(
            query="SELECT TOP @limit * FROM c WHERE c.user_id = @user_id ORDER BY c._ts DESC",
            parameters=[
                {"name": "@user_id", "value": user_id},
                {"name": "@limit", "value": limit},
            ],
            partition_key=user_id,
        )
        return [item async for item in results]

    async def delete(self, user_id: str, doc_id: str) -> None:
        try:
            await self._container.delete_item(item=doc_id, partition_key=user_id)
        except CosmosResourceNotFoundError:
            pass


class AgentContextRepository:
    """Loads the state an agent run starts from."""

    def __init__(self, database: DatabaseProxy) -> None:
        self.week_plans = CosmosRepository(database, "week_plans")
        self.pantry = CosmosRepository(database, "pantry")
        self.grocery_lists = CosmosRepository(database, "grocery_lists")
        self.memory = CosmosRepository(database, "memory")

    async def load(self, user_id: str) -> dict[str, Any]:
        """Four independent reads, issued concurrently rather than in series."""
        plan, pantry, grocery, memory = await asyncio.gather(
            self.week_plans.get(user_id, "current"),
            self.pantry.get(user_id, "current"),
            self.grocery_lists.get(user_id, "current"),
            self.memory.query_by_user(user_id),
            return_exceptions=True,
        )

        def _ok(value: Any, fallback: Any) -> Any:
            if isinstance(value, BaseException):
                logger.warning("Cosmos read failed, using fallback: %s", value)
                return fallback
            return value if value is not None else fallback

        return {
            "current_week_plan": _ok(plan, None),
            "pantry": _ok(pantry, {"items": []}),
            "grocery_list": _ok(grocery, None),
            "long_term_memory": _ok(memory, []),
        }

    async def save_week_plan(self, user_id: str, plan: dict[str, Any]) -> None:
        await self.week_plans.upsert(user_id, "current", {"plan": plan})

    async def save_grocery_list(self, user_id: str, grocery_list: dict[str, Any]) -> None:
        await self.grocery_lists.upsert(user_id, "current", {"list": grocery_list})
