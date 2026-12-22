"""Langfuse tracing: off by default, and never on the global TracerProvider."""

from __future__ import annotations

import logging
from typing import Any, ClassVar

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from config.settings import Settings
from models.user import User
from observability import tracing
from observability.request_metadata import UNSET
from routers import agent as agent_router


@pytest.fixture(autouse=True)
def _reset() -> Any:
    tracing._client = None
    yield
    tracing._client = None


class _FakeLangfuse:
    """Stands in for the SDK so no client is built and no thread starts."""

    instances: ClassVar[list[dict[str, Any]]] = []

    def __init__(self, **kwargs: Any) -> None:
        type(self).instances.append(kwargs)

    def flush(self) -> None: ...

    def shutdown(self) -> None: ...


def test_tracing_is_off_without_keys() -> None:
    assert tracing.configure_tracing(Settings()) is False
    assert tracing.tracing_enabled() is False
    assert tracing.callback_handler() is None


def test_a_public_key_alone_is_not_configured() -> None:
    # Half-filled credentials are the likely copy-paste mistake, and they must
    # not count as configured: a client built with a placeholder secret would
    # fail in the background rather than at startup.
    settings = Settings(langfuse={"public_key": "proj-1", "secret_key": ""})
    assert settings.langfuse.configured is False
    assert tracing.configure_tracing(settings) is False


def test_langfuse_never_touches_the_global_tracer_provider(monkeypatch: Any) -> None:
    """The whole reason both exporters can coexist.

    ``configure_azure_monitor`` owns the global provider. If Langfuse attached
    its processor there, every FastAPI, httpx and SQLAlchemy span in the
    process would become a billable Langfuse observation, and every Langfuse
    span would land in Application Insights.
    """
    _FakeLangfuse.instances = []
    monkeypatch.setattr(tracing, "Langfuse", _FakeLangfuse)
    before = trace.get_tracer_provider()

    settings = Settings(langfuse={"public_key": "proj-1", "secret_key": "sk-lf-x"})
    assert tracing.configure_tracing(settings) is True

    assert trace.get_tracer_provider() is before, "the global provider was replaced"
    (kwargs,) = _FakeLangfuse.instances
    provider = kwargs["tracer_provider"]
    assert isinstance(provider, TracerProvider)
    assert provider is not before, "Langfuse was handed the global provider"


def test_a_failed_setup_does_not_take_the_process_down(monkeypatch: Any) -> None:
    def _boom(**_: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(tracing, "Langfuse", _boom)
    settings = Settings(langfuse={"public_key": "p", "secret_key": "s"})
    assert tracing.configure_tracing(settings) is False
    assert tracing.tracing_enabled() is False


def test_trace_metadata_carries_the_entra_subject() -> None:
    meta = tracing.trace_metadata(user_id="entra-sub-123", session_id="1:week", request_id="req-7")
    assert meta["langfuse_user_id"] == "entra-sub-123"
    assert meta["langfuse_session_id"] == "1:week"
    # The join to Application Insights: searching Langfuse for the id in a log
    # line has to find the trace behind it.
    assert meta["request_id"] == "req-7"


def test_trace_metadata_never_carries_a_thread_id() -> None:
    """``ensure_config`` copies ``thread_id`` out of ``configurable`` only when
    metadata does not already hold it, and the SDK keys its LangGraph resume
    grouping on exactly that. Putting one here would silently split a run from
    the ``interrupt()`` resume that finishes it.
    """
    meta = tracing.trace_metadata(user_id="u", session_id="1:week", request_id="r")
    assert "thread_id" not in meta


def test_an_absent_request_id_is_not_stored() -> None:
    meta = tracing.trace_metadata(user_id="u", session_id="1:week")
    assert "request_id" not in meta


def test_run_config_has_no_tracing_keys_when_tracing_is_off() -> None:
    config = agent_router._run_config(User(id=7, sub="entra-sub-7"), "week", None, None)
    assert "callbacks" not in config
    assert "metadata" not in config
    assert config["configurable"]["thread_id"] == "7:week"


def test_run_config_attaches_the_handler_and_the_identity(monkeypatch: Any) -> None:
    """The wiring the whole feature rests on: without this, nothing is traced."""
    sentinel = object()
    monkeypatch.setattr(agent_router, "callback_handler", lambda: sentinel)
    monkeypatch.setattr(agent_router, "current_request_id", lambda: "req-42")

    config = agent_router._run_config(User(id=7, sub="entra-sub-7"), "week", None, None)

    assert config["callbacks"] == [sentinel]
    metadata = config["metadata"]
    assert metadata["langfuse_user_id"] == "entra-sub-7", "identity must be the Entra subject"
    assert metadata["langfuse_session_id"] == "7:week"
    assert metadata["request_id"] == "req-42"
    assert "thread_id" not in metadata


def test_the_trace_id_is_logged_so_a_log_line_links_to_its_trace(
    caplog: Any,
) -> None:
    """The only join that works: Langfuse v4 will not let us search its
    metadata for our request id, so its trace id has to come to the logs.
    """

    class _Handler:
        last_trace_id = "11598339c7754e02794fa32e853767c6"

    config: Any = {"callbacks": [_Handler()]}
    with caplog.at_level(logging.INFO):
        agent_router._log_trace(config)

    assert any(
        getattr(r, "langfuse_trace_id", None) == "11598339c7754e02794fa32e853767c6"
        for r in caplog.records
    )


def test_nothing_is_logged_when_the_run_was_not_traced(caplog: Any) -> None:
    with caplog.at_level(logging.INFO):
        agent_router._log_trace({})
    assert not [r for r in caplog.records if hasattr(r, "langfuse_trace_id")]


def test_the_request_id_placeholder_is_not_stored(monkeypatch: Any) -> None:
    monkeypatch.setattr(agent_router, "callback_handler", lambda: object())
    monkeypatch.setattr(agent_router, "current_request_id", lambda: UNSET)

    config = agent_router._run_config(User(id=1, sub="s"), "week", None, None)

    assert "request_id" not in config["metadata"]
