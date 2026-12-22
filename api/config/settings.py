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
from pathlib import Path
from typing import Any, Literal

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent

# Deliberately no ``env_file`` here. A path baked into the class is import-time
# state: it forces tests to set an environment variable before importing
# anything. Instead, ``Settings.load(env_file)`` passes the file in explicitly,
# and a bare ``Settings()`` reads the process environment only.
_COMMON = SettingsConfigDict(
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


class DocumentIntelligenceSettings(BaseSettings):
    """Azure AI Document Intelligence - OCR for photos and scanned PDFs.

    Blank endpoint means OCR is off, which is what tests, ``docker compose``
    and ``uvicorn --reload`` get: an image upload then fails its own row with
    "needs OCR, which is not configured" rather than taking anything down.

    The three numeric limits are F0's, not ours, and they have to live in code
    rather than in a comment. F0 returns **only the first two pages** of any
    request and caps a file at **4 MB** (S0 allows 2000 pages and 500 MB), so
    a 30-page scan has to fail its row with a readable reason instead of being
    silently truncated to two pages and indexed as if it were whole.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="DOCUMENT_INTELLIGENCE_")

    endpoint: str = ""
    key: str = ""
    # prebuilt-read, not prebuilt-layout: a recipe is not a form, chunking
    # already finds the title/ingredients/method, and layout is $10 per 1,000
    # pages against read's $1.50.
    model_id: str = "prebuilt-read"
    # F0's cap. Raise it with the SKU, never past what the SKU returns.
    max_pages: int = 2
    max_bytes: int = 4 * 1024 * 1024
    # Below this many characters per page a PDF's text layer counts as absent,
    # so OCR takes over. A born-digital recipe clears it by an order of
    # magnitude; a scan with a stray header does not.
    min_chars_per_page: int = 50
    # OCR'd text is written back to blob under this prefix, keyed on the
    # content hash. The worker retries on dequeue_count, and without the cache
    # every retry would re-bill the same pages.
    cache_prefix: str = "ocr-cache"
    # Seconds to wait for the long-running analyse call before giving up and
    # letting the message come back.
    timeout_seconds: float = 120.0

    @property
    def configured(self) -> bool:
        return bool(self.endpoint.strip())

    @property
    def uses_key(self) -> bool:
        return bool(self.key)


class ContentSafetySettings(BaseSettings):
    """Azure AI Content Safety: moderation, and Prompt Shields for injection.

    Blank endpoint means both are off and no network call is made, which is
    what tests, ``docker compose`` and ``uvicorn --reload`` get. That is the
    one failure mode here that is deliberately open: a screen nobody has
    provisioned is not a screen somebody disabled. Once it *is* configured, a
    service failure is an error rather than a pass - see ``safety.py``.

    The numbers are F0's shape, not padding. F0 allows 5,000 text records a
    month and 1,000 a minute, a record being 1,000 characters, so the point of
    ``min_document_chars`` is to keep one retrieval from spending a record per
    one-line ingredient chunk. Note that screening one agent request spends two
    records, which at the deployed ``RATE_LIMIT_EXPENSIVE_REQUESTS`` lets a
    single user outrun the monthly allowance in a day - ``safety.py`` has the
    arithmetic and says which lever gives.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="CONTENT_SAFETY_")

    endpoint: str = ""
    key: str = ""
    # Severity runs 0-6 in steps of 2 on the four-level scale the API returns
    # by default. 4 is "high": 2 catches a recipe for a cocktail, which is not
    # what this is for.
    severity_threshold: int = 4
    # One call's budget. The service's documented limits are 10K characters for
    # a user prompt and 10K *in total* across the documents array - a total, not
    # a per-document cap, which is the easy mistake. A record is 1,000
    # characters, so a long document is deliberately truncated rather than split
    # into ten records.
    max_chars: int = 10_000
    # How many retrieved chunks one shield call covers. **Five is the API's
    # own ceiling** - it "analyzes a userPrompt and up to five documents" - so
    # this cannot be raised to match `RecipeSearchInput.top_k`'s 10 however
    # much one would like it to: a sixth document makes the request a 400, and
    # a 400 is a whole retrieval returned unshielded. `safety.py` clamps to
    # `SHIELD_MAX_DOCUMENTS` whatever is configured here, and what does not fit
    # one call is reported as unexamined and dropped from the retrieval rather
    # than passed along as clean.
    max_documents: int = 5
    # A chunk shorter than this cannot carry an instruction, and shielding it
    # would spend a record to say so.
    min_document_chars: int = 40
    timeout_seconds: float = 10.0

    @property
    def configured(self) -> bool:
        return bool(self.endpoint.strip())

    @property
    def uses_key(self) -> bool:
        return bool(self.key)


class RateLimitSettings(BaseSettings):
    """Per-user request limits, keyed on the Entra object id.

    Two policies, because the routes do not cost the same. `default` is the
    allowance for reading your own uploads and searching; `expensive` covers
    the two routes that spend money per call - an agent run (LLM tokens) and
    an upload (embeddings, and sometimes an OCR page).

    Setting a `*_requests` value to 0 disables that policy, and `enabled =
    false` disables both. Off is the right default for tests and for a
    laptop: a developer hammering their own API is not a threat, and a limit
    that fires during a demo is worse than no limit at all.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="RATE_LIMIT_")

    enabled: bool = False

    default_requests: int = 120
    default_window_seconds: float = 60.0

    # Deliberately small. The point is to stop a runaway client or a curious
    # reviewer spending the month's token budget in an afternoon, and nobody
    # plans more than a handful of weeks of meals in five minutes.
    expensive_requests: int = 10
    expensive_window_seconds: float = 300.0

    # The counters are in process memory, so this is also the number of
    # distinct people the process will remember at once. An LRU past it.
    max_tracked_keys: int = 10_000


class LLMSettings(BaseSettings):
    """Model deployments. ``chat_model``/``embedding_model`` are passed straight
    to ``init_chat_model`` / ``init_embeddings``, so they carry their provider
    prefix. The embedding model is deliberately a separate field: the old code
    fed the chat deployment to ``init_embeddings``, which cannot work."""

    model_config = SettingsConfigDict(**_COMMON, env_prefix="LLM_")

    chat_model: str = "azure_openai:gpt-4o"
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


class LangfuseSettings(BaseSettings):
    """Langfuse - LLM tracing: spans per graph node, tokens and cost per run.

    Chosen over ``FoundrySettings.enable_tracing`` above, which is the
    Application Insights path this plan originally named. Both are
    OpenTelemetry, so they are not exclusive: Langfuse takes the LLM traces
    while App Insights keeps request telemetry and logs.

    All three blank means tracing is off, which is what tests, ``docker
    compose`` and ``uvicorn --reload`` get. ``public_key`` is the Langfuse
    project id; ``secret_key`` is a real secret.
    """

    model_config = SettingsConfigDict(**_COMMON, env_prefix="LANGFUSE_")

    public_key: str = ""
    secret_key: str = ""
    base_url: str = "https://cloud.langfuse.com"

    @property
    def configured(self) -> bool:
        return bool(self.public_key.strip() and self.secret_key.strip())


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
    # "auto" means text on a developer's machine and JSON everywhere else. A
    # container platform ships stdout to a log store, where a formatted
    # sentence is one opaque string and structured fields are queryable.
    log_format: Literal["auto", "text", "json"] = "auto"
    # Also write rotating files under api/logs/. Off by default so tests, the
    # eval CLI and containers log to stdout only; set LOG_TO_FILE=true locally.
    log_to_file: bool = False
    cors_origins: list[str] = ["http://localhost:3000", "http://localhost:5173"]
    applicationinsights_connection_string: str = ""

    sql: AzureSQLSettings = Field(default_factory=AzureSQLSettings)
    entra: EntraSettings = Field(default_factory=EntraSettings)
    cosmos: CosmosSettings = Field(default_factory=CosmosSettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    blob: BlobSettings = Field(default_factory=BlobSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    content_safety: ContentSafetySettings = Field(default_factory=ContentSafetySettings)
    azure_openai: AzureOpenAISettings = Field(default_factory=AzureOpenAISettings)
    document_intelligence: DocumentIntelligenceSettings = Field(
        default_factory=DocumentIntelligenceSettings
    )
    foundry: FoundrySettings = Field(default_factory=FoundrySettings)
    langfuse: LangfuseSettings = Field(default_factory=LangfuseSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    third_party: ThirdPartySettings = Field(default_factory=ThirdPartySettings)

    @property
    def is_local(self) -> bool:
        return self.app_env == "local"

    @classmethod
    def load(cls, env_file: Path | str | None = None) -> Settings:
        """Build settings from the environment plus an optional dotenv file.

        pydantic-settings only applies ``_env_file`` to the class it is called
        on, so the per-service groups are given the same file explicitly.
        Environment variables always win over the file. A file that does not
        exist is ignored, which is how tests keep a developer's ``.env`` out.
        """
        groups: dict[str, Any] = {
            name: field.annotation(_env_file=env_file)
            for name, field in cls.model_fields.items()
            if isinstance(field.annotation, type) and issubclass(field.annotation, BaseSettings)
        }
        return cls(_env_file=env_file, **groups)


def get_settings() -> Settings:
    """Resolve settings for a process entry point. Not for use anywhere else.

    ``API_ENV_FILE`` points at a different dotenv file (CI, a one-off run); the
    default is ``api/.env``. Everything below the entry point receives the
    result as an argument or through ``get_app_settings``.
    """
    return Settings.load(os.getenv("API_ENV_FILE", str(BASE_DIR / ".env")))
