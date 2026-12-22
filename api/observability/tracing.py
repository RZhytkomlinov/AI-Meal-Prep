"""Langfuse - LLM tracing for the agent.

What this adds over ``telemetry.py``: that exports request telemetry and logs
to Application Insights, which tells you a run happened and how long it took.
This tells you what the model actually did - a span per graph node, the
prompt and completion, tokens and cost per run.

**The TracerProvider is deliberately isolated.** Langfuse's SDK is built on
OpenTelemetry and by default attaches its span processor to the *global*
provider - the same one ``configure_azure_monitor`` has already claimed, with
FastAPI, httpx and SQLAlchemy auto-instrumentation hanging off it. Sharing it
goes wrong in both directions at once: every HTTP and database span in the
process would reach Langfuse, where each one is a billable observation, and
every Langfuse span would reach Application Insights, where none of them
belong. So Langfuse gets a ``TracerProvider`` of its own that is never
registered globally.

The documented cost of that choice is parent-child relationships: an isolated
provider still shares OTel *context*, but a span whose parent lives in the
other provider can show up orphaned. That is an acceptable trade here,
because the join between the two systems is not the span tree - it is the
identity on each observation. ``trace_metadata`` sets ``langfuse_user_id`` and
``langfuse_session_id``, which Langfuse stores as queryable ``userId`` and
``sessionId`` fields (verified: a smoke run through the handler came back with
both set, and ``environment`` from ``app_env``). The request id rides along as
plain trace metadata for the same purpose, but note that **Langfuse v4's
public API no longer returns observation metadata** - the list endpoint omits
it and the single-observation endpoints answer 404/410 - so that one is
visible in the UI rather than queryable here, and is not something to build a
tool on.

**Do not pin the trace id to the request id.** It is tempting, and
``CallbackHandler`` accepts ``trace_context={"trace_id": ...}`` for exactly
that. It would be wrong here: the SDK already groups a LangGraph run with the
``interrupt()`` resume that finishes it, keyed on ``metadata["thread_id"]``,
which ``ensure_config`` copies out of ``configurable``. A run and its resume
arrive on two different HTTP requests with two different request ids, so
seeding the trace id from the request id would give them two trace ids and
defeat that grouping - breaking the human-in-the-loop view, which is the most
interesting thing the agent does.

It is a no-op without ``LANGFUSE_PUBLIC_KEY`` and ``LANGFUSE_SECRET_KEY``, so
tests, ``docker compose`` and ``uvicorn --reload`` need no account and reach
no network. A failed setup logs and carries on: tracing is not worth taking a
deployment down for.
"""

from __future__ import annotations

import asyncio
from typing import Any

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry.sdk.trace import TracerProvider

from config.settings import Settings
from observability.logger import get_logger
from prompts import versions

logger = get_logger()

_client: Langfuse | None = None


def configure_tracing(settings: Settings) -> bool:
    """Build the Langfuse client, or leave tracing off.

    Returns whether it was switched on, so an entry point can say so in its
    startup line - the same contract as ``configure_telemetry``.
    """
    global _client

    if not settings.langfuse.configured:
        logger.info("Langfuse: not configured, LLM tracing off")
        return False

    try:
        _client = Langfuse(
            public_key=settings.langfuse.public_key.strip(),
            secret_key=settings.langfuse.secret_key.strip(),
            host=settings.langfuse.base_url.strip(),
            # Never registered as the global provider: see the module
            # docstring. This is the whole reason the two exporters coexist.
            tracer_provider=TracerProvider(),
            environment=settings.app_env,
        )
    except Exception:
        logger.exception("Langfuse: setup failed, continuing without LLM tracing")
        _client = None
        return False

    logger.info("Langfuse: tracing LLM calls", extra={"langfuse_host": settings.langfuse.base_url})
    return True


def tracing_enabled() -> bool:
    return _client is not None


def callback_handler() -> CallbackHandler | None:
    """A handler to put in a LangChain/LangGraph ``config["callbacks"]``."""
    if _client is None:
        return None
    return CallbackHandler()


def trace_metadata(*, user_id: str, session_id: str, request_id: str = "") -> dict[str, Any]:
    """Trace-level attributes, in the keys the LangChain integration reads.

    ``user_id`` is the Entra ``sub`` claim rather than the SQL row id: it is
    the identity that survives a database rebuild, and the one an allergen
    incident would be traced back through. It is deliberately not ``oid``,
    which is what `CLAUDE.md` says per-user rate limiting should key on - the
    token this API validates requires ``sub``, so ``sub`` is what it holds.

    ``request_id`` is not a Langfuse field; it rides along as plain trace
    metadata so a trace can be tied back to an App Insights log line. Unlike
    ``user_id`` and ``session_id`` it is not queryable through the v4 public
    API, which returns no observation metadata at all - treat it as something
    to read in the UI, not to filter on.

    ``prompt_versions`` names the version of every prompt this process would
    send. It is the other half of the eval harness: the report says a number,
    the trace says which text produced it, and a prompt edited without a
    version bump fails `test_prompts.py` rather than quietly detaching the
    two.

    ``thread_id`` is deliberately absent: ``ensure_config`` copies it out of
    ``configurable`` only when metadata does not already carry it, and the
    SDK needs it there to group a run with its resume.
    """
    metadata: dict[str, Any] = {
        "langfuse_user_id": user_id,
        "langfuse_session_id": session_id,
        "langfuse_tags": ["agent", "meal-plan"],
        # Which prompts produced this run. A trace is the only place the two
        # can be seen together, and without it a score that moved between two
        # eval runs cannot be told apart from a prompt that was edited.
        "prompt_versions": versions(),
    }
    if request_id:
        metadata["request_id"] = request_id
    return metadata


async def shutdown_tracing() -> None:
    """Flush queued spans. Without this the tail of every run is lost.

    ``flush`` and ``shutdown`` are synchronous and do network I/O, so they go
    to a worker thread: a slow or unreachable Langfuse must not hold the event
    loop through the lifespan's ``finally`` and turn a clean exit into a
    SIGKILL on the container's shutdown timeout.
    """
    global _client
    client, _client = _client, None
    if client is None:
        return

    def _close() -> None:
        client.flush()
        client.shutdown()

    try:
        await asyncio.to_thread(_close)
    except Exception:
        logger.exception("Langfuse: shutdown failed")


__all__ = [
    "callback_handler",
    "configure_tracing",
    "shutdown_tracing",
    "trace_metadata",
    "tracing_enabled",
]
