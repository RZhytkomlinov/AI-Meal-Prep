"""The composition root: what it builds, what it skips, how it shuts down."""

from __future__ import annotations

import pytest

from external_services import ExternalServices, _resolve


def test_components_imply_their_dependencies():
    assert _resolve({"queue"}) == {"queue", "blob"}
    # OCR caches its results in the uploads container, so it pulls in blob.
    assert _resolve({"ocr"}) == {"ocr", "blob"}
    assert _resolve({"worker"}) == {
        "worker",
        "queue",
        "database",
        "search",
        "blob",
        "ocr",
        # The worker moderates a document's text before indexing it.
        "safety",
    }
    # The recipe-search tool shields retrieved text before it reaches the
    # model, so a process that runs the graph needs Content Safety too.
    assert _resolve({"graph"}) == {"graph", "cosmos", "safety"}
    assert _resolve({"cosmos"}) == {"cosmos"}
    assert _resolve(()) == set()


async def test_only_builds_the_requested_clients(settings, monkeypatch):
    monkeypatch.setattr(settings.cosmos, "endpoint", "https://cosmos.example")
    monkeypatch.setattr(settings.cosmos, "key", "k")
    monkeypatch.setattr(settings.search, "endpoint", "https://search.example")
    monkeypatch.setattr(settings.search, "key", "k")

    only_cosmos = await ExternalServices.create(settings, only={"cosmos"})
    try:
        assert only_cosmos.clients.cosmos_db is not None
        assert only_cosmos.clients.search_client is None
        assert only_cosmos.clients.blob_client is None
    finally:
        await only_cosmos.aclose()


async def test_always_builds_clients_and_models(settings):
    external = await ExternalServices.create(settings, only=())
    try:
        assert external.clients is not None
        assert external.embedder.settings is settings
        assert external.extractor.settings is settings
        # Optional components are skipped when not asked for.
        assert external.database is None
        assert external.ingestion_queue is None
        assert external.graph is None
        assert external.worker is None
    finally:
        await external.aclose()


async def test_unknown_component_is_a_programming_error(settings):
    with pytest.raises(ValueError, match="Unknown component"):
        await ExternalServices.create(settings, only={"databse"})


async def test_unconfigured_services_are_left_unset_not_fatal(settings):
    """The API still boots with nothing configured; /health/ready reports it."""
    external = await ExternalServices.create(settings, only={"database", "queue", "graph"})
    try:
        assert external.database is None  # no Azure SQL settings
        assert external.ingestion_queue is None  # no Blob settings
        assert external.jwk_client is not None  # needs no network to build
        assert external.graph is not None  # in-memory persistence fallback
        assert external.agent_store is not None
    finally:
        await external.aclose()


async def test_aclose_runs_callbacks_in_reverse_order(settings):
    external = await ExternalServices.create(settings, only=())
    order: list[str] = []

    async def first() -> None:
        order.append("first")

    async def second() -> None:
        order.append("second")

    external._stack.push_async_callback(first)
    external._stack.push_async_callback(second)
    await external.aclose()

    assert order == ["second", "first"]
