"""
The ingestion queue.

Why a queue at all: parsing a PDF, calling the model for metadata and
embedding its chunks takes seconds to tens of seconds. Doing that inside the
upload request means a request that times out behind a load balancer, no
retry when the embedding endpoint throttles, and an upload that fails
halfway leaving chunks in the index with no record of them.

Two implementations behind one protocol:

* ``StorageQueueBackend`` - Azure Storage Queue. What runs deployed. Gives
  at-least-once delivery, a visibility timeout so a crashed worker's message
  comes back, and a dequeue count so a message that keeps failing can be
  dropped instead of looping forever.
* ``InProcessQueueBackend`` - an ``asyncio.Queue`` in the API process, for
  local development with no queue service. Work is lost on restart and it
  does not scale past one replica, so it is gated behind
  ``INGEST_USE_IN_PROCESS_QUEUE`` and never used deployed.

Messages carry a blob pointer, not the file: Storage Queue caps a message at
64 KiB.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, Protocol

from azure.storage.queue.aio import QueueClient

from config.settings import Settings
from observability.logger import logger


@dataclass(slots=True, frozen=True)
class IngestionMessage:
    """What a worker needs to do the job. Deliberately small and serialisable."""

    document_id: str
    user_id: str
    source_blob: str
    filename: str
    visibility: str

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str) -> IngestionMessage:
        data = json.loads(raw)
        return cls(
            document_id=str(data["document_id"]),
            user_id=str(data["user_id"]),
            source_blob=str(data["source_blob"]),
            filename=str(data["filename"]),
            visibility=str(data.get("visibility", "private")),
        )


@dataclass(slots=True)
class ReceivedMessage:
    """A claimed message plus whatever the backend needs to delete it."""

    body: IngestionMessage
    receipt: object
    dequeue_count: int = 1


class QueueBackend(Protocol):
    async def send(self, message: IngestionMessage) -> None: ...
    async def receive(self, max_messages: int) -> list[ReceivedMessage]: ...
    async def complete(self, received: ReceivedMessage) -> None: ...
    async def abandon(self, received: ReceivedMessage) -> None: ...
    async def aclose(self) -> None: ...

    async def ping(self) -> None:
        """Raise if the queue cannot be reached with the credential in hand.

        Readiness needs a call that exercises the data plane. Blob and queue
        are separate data planes with separate role assignments - `Storage Blob
        Data Contributor` does not grant `Storage Queue Data Contributor` - so
        a working blob says nothing about this, and the failure it would hide
        is an upload accepted by the API that no worker ever hears about.
        """


# --- Azure Storage Queue ---------------------------------------------------


class StorageQueueBackend:
    def __init__(self, client, *, visibility_timeout: int) -> None:
        self._client = client
        self._visibility_timeout = visibility_timeout

    @classmethod
    async def create(
        cls, settings: Settings, credential_factory: Callable[[], Any]
    ) -> StorageQueueBackend:
        name = settings.ingestion.queue_name
        if settings.blob.uses_connection_string:
            client = QueueClient.from_connection_string(
                settings.blob.connection_string, queue_name=name
            )
        else:
            if not settings.blob.queue_account_url:
                raise RuntimeError(
                    "Set BLOB_ACCOUNT_URL or BLOB_CONNECTION_STRING to use the "
                    "Storage Queue backend"
                )
            client = QueueClient(
                account_url=settings.blob.queue_account_url,
                queue_name=name,
                credential=credential_factory(),
            )

        try:
            await client.create_queue()
        except Exception as exc:
            # Already existing is the normal case; anything else is real.
            if "QueueAlreadyExists" not in str(exc):
                logger.debug("create_queue: %s", exc)

        return cls(client, visibility_timeout=settings.ingestion.visibility_timeout_seconds)

    async def ping(self) -> None:
        await self._client.get_queue_properties()

    async def send(self, message: IngestionMessage) -> None:
        await self._client.send_message(message.to_json())

    async def receive(self, max_messages: int) -> list[ReceivedMessage]:
        received: list[ReceivedMessage] = []
        pages = self._client.receive_messages(
            messages_per_page=max_messages, visibility_timeout=self._visibility_timeout
        )
        async for raw in pages:
            try:
                body = IngestionMessage.from_json(raw.content)
            except (ValueError, KeyError):
                # Unparseable message: delete it rather than let it poison the
                # queue forever.
                logger.exception("Dropping malformed queue message %s", raw.id)
                await self._client.delete_message(raw)
                continue
            received.append(
                ReceivedMessage(
                    body=body, receipt=raw, dequeue_count=getattr(raw, "dequeue_count", 1) or 1
                )
            )
        return received

    async def complete(self, received: ReceivedMessage) -> None:
        await self._client.delete_message(received.receipt)

    async def abandon(self, received: ReceivedMessage) -> None:
        """Make the message visible again immediately for another attempt."""
        try:
            await self._client.update_message(received.receipt, visibility_timeout=0)
        except Exception:
            logger.exception("Could not abandon message; it will reappear after the timeout")

    async def aclose(self) -> None:
        await self._client.close()


# --- in-process (local development only) -----------------------------------


class InProcessQueueBackend:
    def __init__(self) -> None:
        self._queue: asyncio.Queue[tuple[IngestionMessage, int]] = asyncio.Queue()

    async def ping(self) -> None:
        """Always reachable: it is an ``asyncio.Queue`` in this process."""

    async def send(self, message: IngestionMessage) -> None:
        await self._queue.put((message, 1))

    async def receive(self, max_messages: int) -> list[ReceivedMessage]:
        """Block briefly for the first message, then drain without waiting.

        The short timeout keeps the worker loop responsive to shutdown.
        """
        try:
            message, count = await asyncio.wait_for(self._queue.get(), timeout=1.0)
        except TimeoutError:
            return []

        batch = [ReceivedMessage(body=message, receipt=None, dequeue_count=count)]
        while len(batch) < max_messages:
            try:
                message, count = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            batch.append(ReceivedMessage(body=message, receipt=None, dequeue_count=count))
        return batch

    async def complete(self, received: ReceivedMessage) -> None:
        self._queue.task_done()

    async def abandon(self, received: ReceivedMessage) -> None:
        self._queue.task_done()
        await self._queue.put((received.body, received.dequeue_count + 1))

    async def aclose(self) -> None:
        return None

    @property
    def depth(self) -> int:
        return self._queue.qsize()


async def create_queue_backend(
    settings: Settings, credential_factory: Callable[[], Any]
) -> QueueBackend:
    if settings.ingestion.use_in_process_queue:
        logger.warning(
            "Using the in-process ingestion queue: work is lost on restart and "
            "does not scale past one replica. Local development only."
        )
        return InProcessQueueBackend()
    return await StorageQueueBackend.create(settings, credential_factory)
