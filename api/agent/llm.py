"""Chat-model construction for the agent, from injected settings.

Nothing here reads the environment: callers hand in the ``Settings`` the graph
was built with. Models are created on first use, so building the graph needs
no model credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from langchain.chat_models import init_chat_model
from pydantic import BaseModel

from config.settings import Settings


def lazy_chat_model(
    settings: Settings,
    *,
    temperature: float,
    structured_output: type[BaseModel] | None = None,
) -> Callable[[], Any]:
    """A zero-argument getter that builds the model once, on first call."""
    cache: list[Any] = []

    def get() -> Any:
        if not cache:
            model = init_chat_model(settings.llm.chat_model, temperature=temperature)
            if structured_output is not None:
                model = model.with_structured_output(structured_output)
            cache.append(model)
        return cache[0]

    return get
