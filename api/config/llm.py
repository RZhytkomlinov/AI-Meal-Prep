"""Azure OpenAI models: how they are authenticated, and who builds them.

Two things live here because they are one concern. ``azure_openai_auth``
works out what an Azure OpenAI model must be told, and ``ModelFactory`` is
the one place that calls ``init_chat_model``. The embedder in
``rags.embeddings`` asks for the first without wanting the second.

The agent nodes and the metadata extractor ask the factory for a model
instead of building their own, so there is one model name, one cache, and one
thing for a test to fake.

**Why the arguments are passed explicitly.** ``langchain-openai`` reads
``AZURE_OPENAI_ENDPOINT`` and ``AZURE_OPENAI_API_KEY`` from the *process*
environment. Nothing in this project calls ``load_dotenv`` or writes to
``os.environ``: pydantic-settings parses ``api/.env`` into settings objects
and stops there. So a correctly filled ``.env`` produced

    OpenAIError: Missing credentials. Please pass one of `api_key`,
    `azure_ad_token`, `azure_ad_token_provider`, or the
    `AZURE_OPENAI_API_KEY` or `AZURE_OPENAI_AD_TOKEN` environment variables.

and keyless auth was not reachable at all, because ``init_embeddings`` will
not construct a ``DefaultAzureCredential`` on its own however the account is
configured. Both problems are the same mistake: letting a library discover
configuration out of the ambient environment rather than being told. Keyless
stays the default, in line with every other client here.

Models and credentials are created on first request, not at construction:
building either needs provider credentials, and building the graph or the
application must not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from azure.identity import DefaultAzureCredential, get_bearer_token_provider
from azure.identity.aio import DefaultAzureCredential as AsyncDefaultAzureCredential
from azure.identity.aio import get_bearer_token_provider as get_async_bearer_token_provider
from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from config.settings import Settings
from observability.logger import logger

SchemaT = TypeVar("SchemaT", bound=BaseModel)

# The audience for data-plane calls to a Cognitive Services account. Not the
# ARM scope: a token for management.azure.com is rejected here.
COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"

AZURE_PREFIX = "azure_openai:"


@dataclass(slots=True)
class AzureOpenAIAuth:
    """Keyword arguments for a LangChain model, plus the credentials behind
    them so they can be closed again."""

    kwargs: dict[str, Any] = field(default_factory=dict)
    credentials: tuple[Any, ...] = ()

    async def aclose(self) -> None:
        for credential in self.credentials:
            close = getattr(credential, "close", None)
            if close is None:
                continue
            try:
                result = close()
                if hasattr(result, "__await__"):
                    await result
            except Exception:  # pragma: no cover - best effort on shutdown
                logger.exception("Error closing %s", type(credential).__name__)


def azure_openai_auth(settings: Settings, model: str) -> AzureOpenAIAuth:
    """Build the arguments one Azure OpenAI model needs.

    Returns nothing at all for a non-Azure model string (``openai:...``) or
    when no endpoint is configured: passing ``azure_endpoint=""`` to another
    provider's client is worse than leaving it to the library.
    """
    if not model.startswith(AZURE_PREFIX):
        return AzureOpenAIAuth()

    azure = settings.azure_openai
    if not azure.configured:
        logger.warning(
            "AZURE_OPENAI_ENDPOINT is not set; %r will be built from whatever is "
            "in the process environment, which usually means it will not build "
            "at all",
            model,
        )
        return AzureOpenAIAuth()

    kwargs: dict[str, Any] = {
        "azure_endpoint": azure.endpoint,
        "api_version": azure.api_version,
    }

    if azure.uses_key:
        logger.warning("Azure OpenAI: key auth (prefer RBAC with Managed Identity)")
        kwargs["api_key"] = azure.api_key
        return AzureOpenAIAuth(kwargs=kwargs)

    # Both providers, because langchain-openai builds a sync client and an
    # async client up front and the underlying SDK refuses to construct either
    # without credentials. Only the async one is ever called from this
    # codebase - every model call here is awaited - so the synchronous
    # credential never blocks the event loop.
    sync_credential = DefaultAzureCredential()
    async_credential = AsyncDefaultAzureCredential()
    kwargs["azure_ad_token_provider"] = get_bearer_token_provider(
        sync_credential, COGNITIVE_SERVICES_SCOPE
    )
    kwargs["azure_ad_async_token_provider"] = get_async_bearer_token_provider(
        async_credential, COGNITIVE_SERVICES_SCOPE
    )
    return AzureOpenAIAuth(kwargs=kwargs, credentials=(sync_credential, async_credential))


class ModelFactory:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cache: dict[tuple[Any, ...], Any] = {}
        self._auth: AzureOpenAIAuth | None = None

    @property
    def auth(self) -> AzureOpenAIAuth:
        """Azure endpoint, API version and credentials, built once."""
        if self._auth is None:
            self._auth = azure_openai_auth(self.settings, self.settings.llm.chat_model)
        return self._auth

    async def aclose(self) -> None:
        """Close the token credentials, if any were built."""
        if self._auth is not None:
            await self._auth.aclose()
            self._auth = None

    def chat(self, *, temperature: float) -> BaseChatModel:
        """The plain chat model, for callers that bind tools or build an agent."""
        key = ("chat", temperature)
        if key not in self._cache:
            self._cache[key] = init_chat_model(
                self.settings.llm.chat_model, temperature=temperature, **self.auth.kwargs
            )
        return cast(BaseChatModel, self._cache[key])

    def structured(
        self, schema: type[SchemaT], *, temperature: float
    ) -> Runnable[LanguageModelInput, SchemaT]:
        """A model whose output is validated into ``schema``."""
        key = ("structured", schema, temperature)
        if key not in self._cache:
            self._cache[key] = self.chat(temperature=temperature).with_structured_output(schema)
        return cast("Runnable[LanguageModelInput, SchemaT]", self._cache[key])


__all__ = [
    "AZURE_PREFIX",
    "COGNITIVE_SERVICES_SCOPE",
    "AzureOpenAIAuth",
    "ModelFactory",
    "azure_openai_auth",
]
