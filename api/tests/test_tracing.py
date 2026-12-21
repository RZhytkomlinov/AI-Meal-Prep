"""Langfuse tracing: off by default, and never on the global TracerProvider."""

from __future__ import annotations

from typing import Any, ClassVar

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider

from config.settings import Settings
from observability import tracing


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
    assert tracing.trace_id_for("req-1") is None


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
    meta = tracing.trace_metadata(user_id="entra-sub-123", session_id="1:week")
    assert meta["langfuse_user_id"] == "entra-sub-123"
    assert meta["langfuse_session_id"] == "1:week"
