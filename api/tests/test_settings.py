"""Settings loading. These guard the bug that stopped the app importing at
all: a required field with no value in ``.env``."""

from __future__ import annotations

import pytest

from config.settings import Settings, get_settings


def test_settings_load_with_no_env_at_all(monkeypatch):
    """Every field must have a default, or importing the app crashes on a
    machine that has not filled in .env yet."""
    for var in ("COSMOS_ENDPOINT", "COSMOS_KEY", "SEARCH_ENDPOINT", "SEARCH_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr("config.settings.ENV_FILE", "/nonexistent/.env")
    settings = Settings(_env_file=None)
    assert settings.app_env in {"local", "dev", "prod"}
    assert settings.llm.chat_model
    assert settings.cosmos.database == "mealplanner"


def test_embedding_model_is_separate_from_chat_model():
    """The original code fed the chat deployment to init_embeddings, which
    cannot return vectors."""
    settings = Settings(_env_file=None)
    assert settings.llm.chat_model != settings.llm.embedding_model
    assert "embedding" in settings.llm.embedding_model


def test_use_db_auth_mi_alias(monkeypatch):
    """The existing .env spells this without the AZURE_SQL_ prefix."""
    monkeypatch.setenv("USE_DB_AUTH_MI", "false")
    settings = Settings(_env_file=None)
    assert settings.sql.use_mi is False


def test_keyless_detection(monkeypatch):
    monkeypatch.delenv("COSMOS_KEY", raising=False)
    monkeypatch.setenv("COSMOS_ENDPOINT", "https://example.documents.azure.com")
    settings = Settings(_env_file=None)
    assert settings.cosmos.uses_key is False

    monkeypatch.setenv("COSMOS_KEY", "some-key")
    settings = Settings(_env_file=None)
    assert settings.cosmos.uses_key is True


def test_entra_urls_derive_from_tenant(monkeypatch):
    monkeypatch.setenv("ENTRA_TENANT_ID", "abc-123")
    settings = Settings(_env_file=None)
    assert settings.entra.jwks_url.endswith("/discovery/v2.0/keys")
    assert "abc-123" in settings.entra.jwks_url
    assert settings.entra.issuer == "https://login.microsoftonline.com/abc-123/v2.0"


def test_sql_configured_requires_server_and_database(monkeypatch):
    monkeypatch.delenv("AZURE_SQL_SERVER", raising=False)
    monkeypatch.delenv("AZURE_SQL_DATABASE", raising=False)
    assert Settings(_env_file=None).sql.configured is False


def test_get_settings_is_cached():
    get_settings.cache_clear()
    assert get_settings() is get_settings()


@pytest.mark.parametrize("value", ["local", "dev", "prod"])
def test_app_env_accepts_known_values(monkeypatch, value):
    monkeypatch.setenv("APP_ENV", value)
    assert Settings(_env_file=None).app_env == value
