"""
Single source of configuration for the whole API.

Design notes
------------
* One ``Settings`` object, composed of small per-service groups. Previously
  there were two competing settings classes (``Settings`` and
  ``DatabaseSettings``) reading the same ``.env`` with different field names,
  and the app crashed at import because ``Settings`` demanded values that were
  never in ``.env``.
* Env var names are kept FLAT (``AZURE_SQL_SERVER``, ``COSMOS_ENDPOINT``, ...)
  via ``env_prefix`` on each group, so existing ``.env`` files keep working.
* Keyless by default. Every service that supports Entra auth treats its
  ``*_key`` as optional; when it is unset we use ``DefaultAzureCredential``.
  ``uses_key`` on each group tells the client factory which path to take.
* ``env_file`` is resolved absolutely from this file's location so settings
  load the same whether the process starts in ``api/`` or at the repo root
  (pytest, alembic, the MCP servers).
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent
# API_ENV_FILE lets CI and the test suite point somewhere else (or at a path
# that does not exist) so a developer's local .env cannot leak into a test run.
ENV_FILE = Path(os.getenv("API_ENV_FILE", str(BASE_DIR / ".env")))

_COMMON = SettingsConfigDict(
    env_file=ENV_FILE,
    env_file_encoding="utf-8",
    extra="ignore",
)


class AzureSQLSettings(BaseSettings):
    """Azure SQL — identity and relational reference data."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="AZURE_SQL_")

    server: str = ""
    database: str = ""
    user: str = ""
    password: str = ""
    driver: str = "ODBC Driver 18 for SQL Server"
    encrypt: str = "yes"
    trust_server_cert: str = "no"
    async_driver: str = "aioodbc"
    mi_id: str = ""
    echo: bool = False
    # Managed Identity for the SQL connection. Aliased because the existing
    # .env spells this USE_DB_AUTH_MI (no AZURE_SQL_ prefix).
    use_mi: bool = Field(
        default=True,
        validation_alias=AliasChoices("USE_DB_AUTH_MI", "AZURE_SQL_USE_MI"),
    )

    @property
    def configured(self) -> bool:
        return bool(self.server and self.database)


class EntraSettings(BaseSettings):
    """Entra ID (Azure AD) — the only thing that authenticates a caller."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="ENTRA_")

    tenant_id: str = "common"
    client_id: str = ""

    @property
    def jwks_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"


class CosmosSettings(BaseSettings):
    """Cosmos DB — per-user application state and graph checkpoints."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="COSMOS_")

    endpoint: str = ""
    key: str = ""
    database: str = "mealplanner"

    @property
    def uses_key(self) -> bool:
        return bool(self.key)


class SearchSettings(BaseSettings):
    """Azure AI Search — recipe retrieval."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="SEARCH_")

    endpoint: str = ""
    key: str = ""
    index_name: str = "recipes-index"
    semantic_config_name: str = "recipes-semantic"
    vector_profile_name: str = "recipes-vector"
    scoring_profile_name: str = "recipes-boost"
    # Semantic (L2) reranking needs the Basic tier or higher with the semantic
    # ranker enabled. Left off so a Free-tier service still works; queries
    # simply skip the rerank.
    use_semantic_ranker: bool = False

    @property
    def uses_key(self) -> bool:
        return bool(self.key)


class BlobSettings(BaseSettings):
    """Blob Storage — source of truth for uploaded recipe files."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="BLOB_")

    account_url: str = ""
    connection_string: str = ""
    container: str = "recipe-uploads"

    @property
    def queue_account_url(self) -> str:
        """Queues live on the same storage account as the blobs."""
        return self.account_url.replace(".blob.", ".queue.") if self.account_url else ""

    @property
    def uses_connection_string(self) -> bool:
        return bool(self.connection_string)

    @model_validator(mode="after")
    def _need_one_target(self) -> BlobSettings:
        # Not fatal at import; the client factory raises only when Blob is used.
        return self


class IngestionSettings(BaseSettings):
    """The recipe ingestion pipeline.

    Ingestion is asynchronous: the upload endpoint stores the file and
    enqueues it, then a worker parses, chunks, extracts metadata, embeds and
    indexes it. Parsing a PDF and embedding thirty chunks takes seconds, which
    is far too long to hold an HTTP request open.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="INGEST_")

    queue_name: str = "recipe-ingestion"
    # Storage Queue messages are capped at 64 KiB, so the message carries a
    # blob pointer rather than the file.
    max_upload_bytes: int = 10 * 1024 * 1024
    chunk_size: int = 900
    chunk_overlap: int = 120
    embedding_batch_size: int = 32
    # How long a worker claims a message before it becomes visible again.
    # Must exceed the slowest realistic parse + embed.
    visibility_timeout_seconds: int = 300
    poll_interval_seconds: float = 2.0
    max_attempts: int = 3
    # Local development without a queue service: hand work to an asyncio task
    # in the API process instead. Never set this in a deployed environment -
    # work is lost on restart and does not scale past one replica.
    use_in_process_queue: bool = False
    # Skip the LLM metadata pass (allergens, cuisine, diet tags). Useful for
    # tests and for bulk-loading a corpus without spending tokens.
    extract_metadata: bool = True


class LLMSettings(BaseSettings):
    """Model deployments. ``chat_model``/``embedding_model`` are passed straight
    to ``init_chat_model`` / ``init_embeddings``, so they carry their provider
    prefix. The embedding model is deliberately a separate field: the old code
    fed the chat deployment to ``init_embeddings``, which cannot work."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="LLM_")

    chat_model: str = "azure_openai:gpt-4o-mini"
    embedding_model: str = "azure_openai:text-embedding-3-small"
    embedding_dimensions: int = 1536
    temperature: float = 0.4
    router_temperature: float = 0.0
    max_plan_retries: int = 3


class AzureOpenAISettings(BaseSettings):
    """The Azure OpenAI account itself, as opposed to which deployments to use.

    These were in ``.env.example`` long before they were in any settings group,
    which meant they reached nobody: ``langchain-openai`` reads
    ``AZURE_OPENAI_*`` from the process environment, and nothing here calls
    ``load_dotenv`` or writes to ``os.environ`` - pydantic-settings parses the
    file into objects only. So a correctly filled ``api/.env`` still failed
    with "Missing credentials". The model factories now pass these values
    explicitly instead of hoping the SDK finds them.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="AZURE_OPENAI_")

    endpoint: str = ""
    # Pinned, not "latest": a version bump can change structured-output
    # behaviour, which is what the tagging model depends on.
    api_version: str = "2024-10-21"
    api_key: str = ""

    @property
    def uses_key(self) -> bool:
        return bool(self.api_key)

    @property
    def configured(self) -> bool:
        """An endpoint is the one thing with no sensible default."""
        return bool(self.endpoint)


class FoundrySettings(BaseSettings):
    """Azure AI Foundry — tracing and evaluation (wired up in a later phase)."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="FOUNDRY_")

    project_endpoint: str = ""
    enable_tracing: bool = False


class ThirdPartySettings(BaseSettings):
    """Keys for services outside Azure, used by the MCP tool servers."""

    model_config = SettingsConfigDict(**_COMMON)

    # api.nal.usda.gov. "DEMO_KEY" works for a handful of requests a day,
    # which is enough to see the tool working before signing up.
    usda_api_key: str = "DEMO_KEY"


class MCPSettings(BaseSettings):
    """URLs of the MCP tool servers this API connects to as a client."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="MCP_")

    nutrition_url: str = "http://localhost:8001/mcp"
    pantry_url: str = "http://localhost:8002/mcp"
    grocery_url: str = "http://localhost:8003/mcp"
    # Shared secret the API presents to its own MCP servers. Tool calls must not
    # rely on the model to supply a user id, so identity travels in a header.
    internal_token: str = ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(**_COMMON)

    app_env: Literal["local", "dev", "prod"] = "local"
    log_level: str = "INFO"
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:5173"]
    applicationinsights_connection_string: str = ""

    sql: AzureSQLSettings = Field(default_factory=AzureSQLSettings)
    entra: EntraSettings = Field(default_factory=EntraSettings)
    cosmos: CosmosSettings = Field(default_factory=CosmosSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    blob: BlobSettings = Field(default_factory=BlobSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    azure_openai: AzureOpenAISettings = Field(default_factory=AzureOpenAISettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    foundry: FoundrySettings = Field(default_factory=FoundrySettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    third_party: ThirdPartySettings = Field(default_factory=ThirdPartySettings)

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"


@lru_cache
def get_settings() -> Settings:
    """Cached accessor. Use this (or the FastAPI dependency) rather than a
    module-level instance, so tests can clear the cache and override env."""
    return Settings()
