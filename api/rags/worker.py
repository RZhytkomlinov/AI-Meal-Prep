"""
The ingestion worker.

Runs either as its own process (``python -m rags.worker``, which is what a
Container Apps job does) or as a background task inside the API when
``INGEST_USE_IN_PROCESS_QUEUE`` is on for local development.

Failure handling is the substance here. A message can fail for two very
different reasons and they must not be treated alike:

* **The file is the problem** - unsupported type, an empty document, a scan
  with more pages than the OCR tier will read. Retrying is pointless. The
  message is completed, the row is marked failed with a reason the user can
  read, and the queue moves on.
* **We are the problem** - the embedding endpoint throttled, Search was
  briefly unavailable, the process was killed. Retrying is exactly right, so
  the message is abandoned and reappears. After ``INGEST_MAX_ATTEMPTS``
  dequeues it is given up on, so one bad message cannot spin forever.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal

from config.settings import Settings, get_settings
from external_services import ExternalServices
from observability.logger import configure_logging
from observability.telemetry import configure_telemetry
from observability.tracing import configure_tracing, shutdown_tracing
from rags.ingestion_worker import IngestionWorker


async def main(settings: Settings) -> None:
    """Standalone entry point: ``python -m rags.worker``."""
    configure_logging(settings)
    configure_telemetry(settings)
    # The worker makes model calls of its own: `rags.extraction` asks the LLM
    # for recipe metadata on every ingested document. Without this they are
    # the one set of LLM calls with no trace, no token count and no cost.
    configure_tracing(settings)
    if not settings.sql.configured:
        raise SystemExit("Azure SQL is not configured; the worker needs it for status rows")

    # Search and Blob (via the queue), database, queue and OCR. No Cosmos,
    # graph, auth or in-process worker. OCR is where a photo upload is read,
    # and it is the worker's job alone - never a request's.
    external = await ExternalServices.create(
        settings, only={"database", "queue", "search", "ocr", "safety"}
    )
    if external.database is None or external.ingestion_queue is None:
        await external.aclose()
        raise SystemExit("The worker needs Azure SQL and a configured ingestion queue")

    worker = IngestionWorker(
        queue=external.ingestion_queue,
        clients=external.clients,
        database=external.database,
        settings=settings,
        embedder=external.embedder,
        extractor=external.extractor,
        ocr=external.ocr,
        safety=external.safety,
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            # Not available on Windows; Ctrl-C still raises KeyboardInterrupt.
            loop.add_signal_handler(sig, worker.request_stop)

    try:
        await worker.run()
    finally:
        await external.aclose()
        await shutdown_tracing()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        # Composition root: the one place this process resolves its settings.
        asyncio.run(main(get_settings()))
