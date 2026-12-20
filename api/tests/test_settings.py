"""Settings loading. These guard the bug that stopped the app importing at
all: a required field with no value in ``.env``."""

from __future__ import annotations

import pytest
from pydantic_settings import SettingsError

from config.settings import Settings, get_settings


def test_settings_load_with_no_env_at_all(monkeypatch):
    """Every field must have a default, or importing the app crashes on a
    machine that has not filled in .env yet."""
    for var in ("COSMOS_ENDPOINT", "COSMOS_KEY", "SEARCH_ENDPOINT", "SEARCH_KEY"):
        monkeypatch.delenv(var, raising=False)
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


def test_load_reads_a_dotenv_file_for_every_group(tmp_path, monkeypatch):
    """Sub-settings are separate classes; each must see the file."""
    for var in ("COSMOS_ENDPOINT", "SEARCH_ENDPOINT", "APP_ENV"):
        monkeypatch.delenv(var, raising=False)
    env_file = tmp_path / "test.env"
    env_file.write_text(
        "APP_ENV=dev\nCOSMOS_ENDPOINT=https://from-file\nSEARCH_ENDPOINT=https://s\n"
    )

    settings = Settings.load(env_file)

    assert settings.app_env == "dev"
    assert settings.cosmos.endpoint == "https://from-file"
    assert settings.search.endpoint == "https://s"


def test_load_ignores_a_missing_file(tmp_path, monkeypatch):
    monkeypatch.delenv("COSMOS_ENDPOINT", raising=False)
    assert Settings.load(tmp_path / "absent.env").cosmos.endpoint == ""


def test_get_settings_honours_api_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    env_file = tmp_path / "x.env"
    env_file.write_text("APP_ENV=prod\n")
    monkeypatch.setenv("API_ENV_FILE", str(env_file))
    assert get_settings().app_env == "prod"


@pytest.mark.parametrize("value", ["local", "dev", "prod"])
def test_app_env_accepts_known_values(monkeypatch, value):
    monkeypatch.setenv("APP_ENV", value)
    assert Settings(_env_file=None).app_env == value


def test_cors_origins_from_the_environment_must_be_json(monkeypatch):
    """`cors_origins` is `list[str]`, and pydantic-settings parses a complex
    type out of the environment as JSON. A bare URL is not a one-element list,
    it is a SettingsError - raised while Settings is built, which `main.py`
    does at process entry, so the whole process dies rather than falling back
    to the default.

    The app layer's Container App set a bare URL and would have crashlooped on
    the first deploy; this is the regression test for the `jsonencode` that
    replaced it. Anything that hands CORS_ORIGINS to this app - Terraform,
    compose, a shell - has to emit a JSON array.
    """
    monkeypatch.setenv("CORS_ORIGINS", "https://ui.example.net")
    with pytest.raises(SettingsError):
        Settings(_env_file=None)

    monkeypatch.setenv("CORS_ORIGINS", '["https://ui.example.net"]')
    settings = Settings(_env_file=None)
    assert settings.cors_origins == ["https://ui.example.net"]
