"""
LangGraph needs a checkpointer to persist graph state across an interrupt()
pause (e.g. the grocery-list human review step) — without it, resuming after
the user approves/edits the list is impossible since the graph would lose
all prior state.

There's no official Cosmos DB checkpoint saver in langgraph-checkpoint, so
this is a minimal implementation of the BaseCheckpointSaver interface backed
by the same Cosmos DB account/database as the rest of the app (container:
"checkpoints", partition key: /thread_id). Test this against whichever
langgraph-checkpoint version you pin — the saver interface has shifted
between releases, so treat this as a reference implementation, not a
drop-in guarantee.

For local dev / a quick demo, swap this out for
`from langgraph.checkpoint.memory import MemorySaver` — same call sites,
zero setup, just not durable across restarts.
"""

import json
from collections.abc import Iterator

from azure.cosmos import ContainerProxy
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)


class CosmosDBSaver(BaseCheckpointSaver):
    def __init__(self, container: ContainerProxy):
        super().__init__()
        self.container = container

    def _doc_id(self, thread_id: str, checkpoint_id: str) -> str:
        return f"{thread_id}::{checkpoint_id}"

    def put(
        self, config: dict, checkpoint: Checkpoint, metadata: CheckpointMetadata, new_versions: dict
    ) -> dict:
        thread_id = config["configurable"]["thread_id"]
        checkpoint_id = checkpoint["id"]
        self.container.upsert_item(
            {
                "id": self._doc_id(thread_id, checkpoint_id),
                "thread_id": thread_id,
                "checkpoint_id": checkpoint_id,
                "checkpoint": json.dumps(checkpoint, default=str),
                "metadata": json.dumps(metadata, default=str),
            }
        )
        return {"configurable": {"thread_id": thread_id, "checkpoint_id": checkpoint_id}}

    def get_tuple(self, config: dict) -> CheckpointTuple | None:
        thread_id = config["configurable"]["thread_id"]
        items = list(
            self.container.query_items(
                query=("SELECT TOP 1 * FROM c WHERE c.thread_id = @tid ORDER BY c._ts DESC"),
                parameters=[{"name": "@tid", "value": thread_id}],
                partition_key=thread_id,
            )
        )
        if not items:
            return None
        doc = items[0]
        return CheckpointTuple(
            config=config,
            checkpoint=json.loads(doc["checkpoint"]),
            metadata=json.loads(doc["metadata"]),
            parent_config=None,
        )

    def list(
        self,
        config: dict,
        *,
        filter: dict | None = None,
        before: dict | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        thread_id = config["configurable"]["thread_id"]
        for doc in self.container.query_items(
            query="SELECT * FROM c WHERE c.thread_id = @tid ORDER BY c._ts DESC",
            parameters=[{"name": "@tid", "value": thread_id}],
            partition_key=thread_id,
        ):
            yield CheckpointTuple(
                config=config,
                checkpoint=json.loads(doc["checkpoint"]),
                metadata=json.loads(doc["metadata"]),
                parent_config=None,
            )
