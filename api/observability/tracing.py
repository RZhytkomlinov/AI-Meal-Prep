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
request id, which ``trace_id_for`` turns into a deterministic Langfuse trace
id. The same id names a log line in App Insights and a trace in Langfuse.

It is a no-op without ``LANGFUSE_PUBLIC_KEY`` and ``LANGFUSE_SECRET_KEY``, so
tests, ``docker compose`` and ``uvicorn --reload`` need no account and reach
no network. A failed setup logs and carries on: tracing is not worth taking a
deployment down for.
"""

from __future__ import annotations

from typing import Any

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry.sdk.trace import TracerProvider

from config.settings import Settings
from observability.logger import get_logger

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


def trace_id_for(request_id: str) -> str | None:
    """A Langfuse trace id derived from this project's request id.

    Deterministic, so the id in a log line and the id of a Langfuse trace are
    the same string, and so the two halves of a human-in-the-loop run - the
    ``/agent/run`` that interrupts and the ``/agent/resume`` that finishes it
    - land in one trace rather than two unrelated ones.
    """
    if _client is None or not request_id:
        return None
    return Langfuse.create_trace_id(seed=request_id)


def callback_handler() -> CallbackHandler | None:
    """A handler to put in a LangChain/LangGraph ``config["callbacks"]``."""
    if _client is None:
        return None
    return CallbackHandler()


def trace_metadata(*, user_id: str, session_id: str) -> dict[str, Any]:
    """Trace-level attributes, in the keys the LangChain integration reads.

    ``user_id`` is the Entra ``oid`` rather than the SQL row id: it is the
    identity that survives a database rebuild, and the one an allergen
    incident would be traced back through.
    """
    return {
        "langfuse_user_id": user_id,
        "langfuse_session_id": session_id,
        "langfuse_tags": ["agent", "meal-plan"],
    }


async def shutdown_tracing() -> None:
    """Flush queued spans. Without this the tail of every run is lost."""
    global _client
    if _client is None:
        return
    try:
        _client.flush()
        _client.shutdown()
    except Exception:
        logger.exception("Langfuse: shutdown failed")
    finally:
        _client = None


__all__ = [
    "callback_handler",
    "configure_tracing",
    "shutdown_tracing",
    "trace_id_for",
    "trace_metadata",
    "tracing_enabled",
]
