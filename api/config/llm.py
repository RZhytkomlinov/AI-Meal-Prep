"""Chat models, built from injected settings and shared.

``ModelFactory`` is the one place that calls ``init_chat_model``. The agent
nodes and the metadata extractor ask it for a model instead of building their
own, so there is one model name, one cache, and one thing for a test to fake.

Models are created on first request, not at construction: building a model
needs provider credentials, and building the graph or the application must not.
"""

from __future__ import annotations

from typing import Any, TypeVar, cast

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.runnables import Runnable
from pydantic import BaseModel

from config.model_auth import AzureOpenAIAuth, azure_openai_auth
from config.settings import Settings

SchemaT = TypeVar("SchemaT", bound=BaseModel)


class ModelFactory:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._cache: dict[tuple[Any, ...], Any] = {}
        self._auth: AzureOpenAIAuth | None = None

    @property
    def auth(self) -> AzureOpenAIAuth:
        """Azure endpoint, API version and credentials, built once.

        Deferred like the models themselves: constructing this builds a
        ``DefaultAzureCredential``, which the graph and the app must not need.
        """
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
