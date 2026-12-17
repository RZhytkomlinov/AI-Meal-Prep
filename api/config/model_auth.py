"""
How the Azure OpenAI deployments are authenticated.

``langchain-openai`` reads ``AZURE_OPENAI_ENDPOINT`` and
``AZURE_OPENAI_API_KEY`` from the *process* environment. Nothing in this
project calls ``load_dotenv`` or writes to ``os.environ``: pydantic-settings
parses ``api/.env`` into settings objects and stops there. So a correctly
filled ``.env`` produced

    OpenAIError: Missing credentials. Please pass one of `api_key`,
    `azure_ad_token`, `azure_ad_token_provider`, or the
    `AZURE_OPENAI_API_KEY` or `AZURE_OPENAI_AD_TOKEN` environment variables.

and keyless auth was not reachable at all, because ``init_embeddings`` will
not construct a ``DefaultAzureCredential`` on its own however the account is
configured. Both problems are the same mistake: letting a library discover
configuration out of the ambient environment rather than being told.

This module hands the model factories explicit keyword arguments. Keyless
stays the default, in line with every other client here: a token provider is
built from ``DefaultAzureCredential`` unless ``AZURE_OPENAI_API_KEY`` is set.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from config.logger import logger
from config.settings import Settings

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

    from azure.identity import DefaultAzureCredential, get_bearer_token_provider
    from azure.identity.aio import DefaultAzureCredential as AsyncDefaultAzureCredential
    from azure.identity.aio import get_bearer_token_provider as get_async_bearer_token_provider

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


__all__ = ["AZURE_PREFIX", "COGNITIVE_SERVICES_SCOPE", "AzureOpenAIAuth", "azure_openai_auth"]
