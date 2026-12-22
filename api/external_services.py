"""
The composition root: every external service the app talks to, built in one place.

``ExternalServices.create(settings)`` is the single factory. The API lifespan, the
standalone ingestion worker and the evaluation CLI all call it, so the wiring
exists once and ``aclose()`` is the only place that decides shutdown order.

Components are built from ``settings`` and handed to each other as constructor
arguments; nothing downstream is given the container itself. Request handlers
reach individual services through ``dependencies/`` (``get_database``,
``get_embedder``, ...), which read typed attributes from here.

Always built: embedder, metadata extractor, rate limiter and JWKS client (all lazy
or free). Everything
else is chosen with ``only=``: ``cosmos``, ``search``, ``blob``, ``database``,
``queue``, ``ocr``, ``safety``, ``graph``, ``worker``. A process asks for what it uses:
the pantry server is ``only={"cosmos"}``, the eval CLI ``{"search", "blob"}``.
Components imply what they depend on (``queue`` needs ``blob``, ``ocr`` needs
``blob`` for its result cache), so asking for the queue never silently yields
none.

Startup stays tolerant, as before: an unconfigured service is left ``None`` and
reported by ``/health/ready`` rather than killing the process.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

from azure.storage.blob.aio import ContainerClient
from jwt import PyJWKClient
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from agent.graph import build_graph
from agent.persistence import create_persistence
from config.clients import AzureClients
from config.database import Database
from config.llm import ModelFactory
from config.settings import Settings
from observability.logger import get_logger
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor
from rags.ingestion_queue import QueueBackend, create_queue_backend
from rags.ingestion_worker import IngestionWorker
from rags.ocr import DocumentOcr
from rate_limiting import RateLimiter
from safety import ContentSafety

logger = get_logger("app.external")

COMPONENTS = frozenset(
    {"cosmos", "search", "blob", "database", "queue", "ocr", "safety", "graph", "worker"}
)

# What a component cannot work without. Resolved transitively in ``create``.
_IMPLIES: dict[str, frozenset[str]] = {
    "graph": frozenset({"cosmos", "safety"}),
    "queue": frozenset({"blob"}),
    # OCR results are cached in the uploads container, keyed on the file's
    # content hash, so that a worker retry does not re-bill the same pages.
    "ocr": frozenset({"blob"}),
    # The guard node and the recipe-search tool both shield text, so a
    # process that runs the graph needs it; so does the worker, which moderates
    # an uploaded document before it is indexed.
    "worker": frozenset({"queue", "database", "search", "blob", "ocr", "safety"}),
}


def _resolve(only: Iterable[str] | None) -> set[str]:
    wanted = set(COMPONENTS if only is None else only)
    unknown = wanted - COMPONENTS
    if unknown:
        raise ValueError(f"Unknown component(s) {sorted(unknown)}; expected {sorted(COMPONENTS)}")
    pending = list(wanted)
    while pending:
        for dependency in _IMPLIES.get(pending.pop(), ()):
            if dependency not in wanted:
                wanted.add(dependency)
                pending.append(dependency)
    return wanted


@dataclass(slots=True)
class ExternalServices:
    settings: Settings
    clients: AzureClients
    models: ModelFactory
    embedder: Embedder
    extractor: MetadataExtractor
    jwk_client: PyJWKClient
    rate_limiter: RateLimiter
    database: Database | None = None
    ingestion_queue: QueueBackend | None = None
    graph: CompiledStateGraph | None = None
    agent_store: BaseStore | None = None
    ocr: DocumentOcr | None = None
    safety: ContentSafety | None = None
    worker: IngestionWorker | None = None
    worker_task: asyncio.Task[None] | None = None
    _stack: AsyncExitStack = field(default_factory=AsyncExitStack, repr=False)

    @classmethod
    async def create(
        cls, settings: Settings, *, only: Iterable[str] | None = None
    ) -> ExternalServices:
        wanted = _resolve(only)

        stack = AsyncExitStack()
        await stack.__aenter__()
        try:
            clients = await AzureClients.create(
                settings,
                with_cosmos="cosmos" in wanted,
                with_search="search" in wanted,
                with_blob="blob" in wanted,
                with_ocr="ocr" in wanted,
                with_safety="safety" in wanted,
            )
            stack.push_async_callback(clients.aclose)

            models = ModelFactory(settings)
            stack.push_async_callback(models.aclose)

            embedder = Embedder(settings)
            stack.push_async_callback(embedder.aclose)

            external = cls(
                settings=settings,
                clients=clients,
                models=models,
                embedder=embedder,
                extractor=MetadataExtractor(settings, models),
                jwk_client=PyJWKClient(settings.entra.jwks_url, cache_keys=True, lifespan=3600),
                # One per process, because a counter rebuilt per request
                # counts to one. Free: a dictionary and nothing else, with no
                # client to close, so it is built unconditionally rather than
                # gated behind `only=`.
                rate_limiter=RateLimiter(max_tracked_keys=settings.rate_limit.max_tracked_keys),
                _stack=stack,
            )
            if "database" in wanted:
                external._build_database()
            if "ocr" in wanted:
                external._build_ocr()
            if "safety" in wanted:
                external._build_safety()
            if "queue" in wanted:
                await external._build_queue()
            if "worker" in wanted:
                external._start_in_process_worker()
            if "graph" in wanted:
                await external._build_graph()
        except BaseException:
            await stack.aclose()
            raise
        return external

    # --- components ----------------------------------------------------------

    def _build_database(self) -> None:
        if not self.settings.sql.configured:
            logger.warning("Azure SQL not configured; database-backed routes will fail")
            return
        self.database = Database(self.settings.sql)
        self._stack.push_async_callback(self.database.dispose)

    def _build_ocr(self) -> None:
        # Off without an endpoint, which is what tests, docker compose and
        # `uvicorn --reload` get. An image upload then fails its own row with
        # "needs OCR, which is not configured" instead of taking the process
        # down - the same shape as Langfuse and App Insights.
        if self.clients.document_intelligence_client is None:
            logger.info("Document Intelligence not configured; photo uploads will not be read")
            return
        cache: ContainerClient | None = None
        if self.clients.blob_client is not None:
            cache = self.clients.require_blob_container()
        self.ocr = DocumentOcr(
            self.clients.document_intelligence_client,
            self.settings.document_intelligence,
            cache_container=cache,
        )
        # The client is closed by AzureClients.aclose, which owns it.

    def _build_safety(self) -> None:
        # Always constructed when asked for, configured or not: `ContentSafety`
        # answers "safe, unchecked" without a client, so callers never carry an
        # `if safety is not None`. The decision is made here, once.
        self.safety = ContentSafety(
            self.settings.content_safety, self.clients.content_safety_client
        )
        if not self.safety.enabled:
            logger.info("Content Safety not configured; moderation and prompt shields are off")
        # The client is closed by AzureClients.aclose, which owns it.

    async def _build_queue(self) -> None:
        # Queues live on the storage account, so no Blob config means no queue.
        # Upload returns a clear error rather than failing startup.
        if self.clients.blob_client is None:
            logger.warning("Blob Storage not configured; recipe uploads are unavailable")
            return
        try:
            self.ingestion_queue = await create_queue_backend(
                self.settings, self.clients.shared_credential
            )
        except Exception:
            logger.exception("Could not create the ingestion queue; uploads will fail")
            return
        self._stack.push_async_callback(self.ingestion_queue.aclose)

    def _start_in_process_worker(self) -> None:
        if not (
            self.settings.ingestion.use_in_process_queue
            and self.ingestion_queue is not None
            and self.database is not None
        ):
            return

        # Local development convenience only: run the worker inside the API so
        # there is one process to start. Deployed, the worker is its own
        # container (python -m rags.worker).
        self.worker = IngestionWorker(
            queue=self.ingestion_queue,
            clients=self.clients,
            database=self.database,
            settings=self.settings,
            embedder=self.embedder,
            extractor=self.extractor,
            ocr=self.ocr,
            safety=self.safety,
        )
        self.worker_task = asyncio.create_task(self.worker.run())
        self._stack.push_async_callback(self._stop_worker)
        logger.info("In-process ingestion worker started")

    async def _stop_worker(self) -> None:
        if self.worker is None or self.worker_task is None:
            return
        self.worker.request_stop()
        # Give the worker a moment to finish the message in hand, then stop
        # waiting: shutdown must not hang on a slow embedding call.
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError):
            await asyncio.wait_for(self.worker_task, timeout=10)
        if not self.worker_task.done():
            self.worker_task.cancel()

    async def _build_graph(self) -> None:
        # Compiled once with durable persistence. It used to be compiled at
        # import time with a module-level in-memory saver, which meant a paused
        # grocery review could not survive a restart.
        try:
            persistence = await create_persistence(self.settings, self.clients)
            self.agent_store = persistence.store
            self.graph = build_graph(
                self.settings,
                checkpointer=persistence.checkpointer,
                store=persistence.store,
                models=self.models,
            )
            logger.info("Agent graph compiled with %s", persistence.describe())
        except Exception:
            logger.exception("Could not compile the agent graph; /agent routes will fail")

    # --- shutdown ------------------------------------------------------------

    async def aclose(self) -> None:
        """Close everything in the reverse of the order it was built."""
        await self._stack.aclose()
