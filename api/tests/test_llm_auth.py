"""
Azure OpenAI authentication arguments.

The bug being protected against: ``AZURE_OPENAI_*`` lived in ``.env.example``
without ever reaching a settings group, and ``langchain-openai`` reads those
names from the *process* environment. Nothing here calls ``load_dotenv``, so a
correctly filled ``api/.env`` built no model at all - and keyless auth was
unreachable, because ``init_embeddings`` will not construct a credential by
itself. Every assertion below is about configuration being passed explicitly
rather than discovered.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from config.llm import COGNITIVE_SERVICES_SCOPE, azure_openai_auth
from rags.embeddings import Embedder


@pytest.fixture
def azure_settings(settings):
    settings.azure_openai.endpoint = "https://oai-test.openai.azure.com/"
    return settings


def test_the_endpoint_is_passed_explicitly_not_left_to_the_environment(azure_settings):
    auth = azure_openai_auth(azure_settings, "azure_openai:text-embedding-3-small")
    assert auth.kwargs["azure_endpoint"] == "https://oai-test.openai.azure.com/"
    assert auth.kwargs["api_version"] == azure_settings.azure_openai.api_version


def test_keyless_is_the_default(azure_settings):
    """No AZURE_OPENAI_API_KEY means a token provider, in line with every other
    client in this project."""
    auth = azure_openai_auth(azure_settings, "azure_openai:gpt-4o-mini")

    assert "api_key" not in auth.kwargs
    # Both, because langchain-openai builds a sync and an async client up front
    # and the SDK refuses to construct either without credentials.
    assert callable(auth.kwargs["azure_ad_token_provider"])
    assert callable(auth.kwargs["azure_ad_async_token_provider"])
    assert len(auth.credentials) == 2


def test_a_key_takes_the_key_path(azure_settings):
    azure_settings.azure_openai.api_key = "a-test-value"
    auth = azure_openai_auth(azure_settings, "azure_openai:gpt-4o-mini")

    assert auth.kwargs["api_key"] == "a-test-value"
    assert "azure_ad_token_provider" not in auth.kwargs
    # Nothing to close: no credential was created.
    assert auth.credentials == ()


def test_a_non_azure_model_gets_nothing(azure_settings):
    """``azure_endpoint`` passed to another provider's client is an error, so a
    model string without the azure_openai prefix is left alone."""
    assert azure_openai_auth(azure_settings, "openai:text-embedding-3-small").kwargs == {}


def test_no_endpoint_means_no_arguments(settings):
    """Better to let the library fail with its own message than to pass
    azure_endpoint=""."""
    assert settings.azure_openai.endpoint == ""
    assert azure_openai_auth(settings, "azure_openai:gpt-4o-mini").kwargs == {}


async def test_aclose_closes_every_credential(azure_settings):
    auth = azure_openai_auth(azure_settings, "azure_openai:gpt-4o-mini")

    closed: list[str] = []

    class FakeCredential:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self) -> None:
            closed.append(self.name)

    class FakeAsyncCredential:
        async def close(self) -> None:
            closed.append("async")

    auth.credentials = (FakeCredential("sync"), FakeAsyncCredential())
    await auth.aclose()
    assert closed == ["sync", "async"]


async def test_build_embedder_needs_nothing_from_the_environment(monkeypatch, azure_settings):
    """The regression test for the original bug.

    With no AZURE_OPENAI_* in os.environ this used to raise OpenAIError
    ("Missing credentials"), because .env never reached the SDK. Constructing
    the client makes no network call, so this stays offline.
    """
    for name in ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_API_KEY", "AZURE_OPENAI_AD_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    embedder = Embedder(azure_settings)
    try:
        # Past the EmbeddingModel protocol on purpose: the point of the test is
        # what reached the concrete AzureOpenAIEmbeddings object, and the
        # protocol only declares the two calls Embedder makes.
        client = cast(Any, embedder.client)
        assert client.azure_endpoint == azure_settings.azure_openai.endpoint
        assert client.azure_ad_async_token_provider is not None
    finally:
        await embedder.aclose()


def test_the_scope_is_the_data_plane_audience():
    """A token for management.azure.com is rejected by a Cognitive Services
    data-plane call, and the failure is an opaque 401."""
    assert COGNITIVE_SERVICES_SCOPE == "https://cognitiveservices.azure.com/.default"
