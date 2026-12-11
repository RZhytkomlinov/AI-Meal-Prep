"""One factory, one cache: callers share models instead of building their own."""

from __future__ import annotations

from pydantic import BaseModel

from config.llm import ModelFactory


class Answer(BaseModel):
    text: str


def test_models_are_built_once_per_request_shape(settings, monkeypatch):
    built: list[tuple[str, float]] = []

    class FakeChat:
        def with_structured_output(self, schema):
            return ("structured", schema)

    def fake_init(name: str, temperature: float):
        built.append((name, temperature))
        return FakeChat()

    monkeypatch.setattr("config.llm.init_chat_model", fake_init)
    factory = ModelFactory(settings)

    assert factory.chat(temperature=0.2) is factory.chat(temperature=0.2)
    assert factory.structured(Answer, temperature=0.2) == ("structured", Answer)
    factory.structured(Answer, temperature=0.2)
    factory.chat(temperature=0.7)

    # 0.2 once (shared by chat and structured), 0.7 once.
    assert built == [(settings.llm.chat_model, 0.2), (settings.llm.chat_model, 0.7)]


def test_constructing_the_factory_builds_nothing(settings, monkeypatch):
    def explode(*_args, **_kwargs):
        raise AssertionError("a model was built at construction")

    monkeypatch.setattr("config.llm.init_chat_model", explode)
    ModelFactory(settings)
