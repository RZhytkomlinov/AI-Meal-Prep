"""
Azure SDK clients, created once per process and shared.

Two problems in the first version are fixed here:

1. Clients were built at import time from module-level settings. Importing a
   router therefore opened connections, and nothing was ever closed.
2. The synchronous SDK clients were called from ``async def`` endpoints, so
   every Cosmos/Search/Blob call blocked the event loop. These are the
   ``.aio`` clients and are awaited.

Keyless is the default: when a service's key is absent we authenticate with
``DefaultAzureCredential`` (``az login`` locally, Managed Identity in Azure).
The required data-plane roles are listed in ``docs/azure-resources.md``.
"""

from __future__ import annotations

from dataclasses import dataclass

from azure.ai.contentsafety.aio import ContentSafetyClient
from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.cosmos.aio import CosmosClient, DatabaseProxy
from azure.identity.aio import DefaultAzureCredential
from azure.search.documents.aio import SearchClient
from azure.storage.blob.aio import BlobServiceClient, ContainerClient

from config.settings import Settings
from observability.logger import logger


@dataclass(slots=True)
class AzureClients:
    """Holds every long-lived Azure client for the process lifetime."""

    settings: Settings
    credential: DefaultAzureCredential | None
    cosmos_client: CosmosClient | None
    cosmos_db: DatabaseProxy | None
    search_client: SearchClient | None
    blob_client: BlobServiceClient | None
    document_intelligence_client: DocumentIntelligenceClient | None = None
    content_safety_client: ContentSafetyClient | None = None

    @classmethod
    async def create(
        cls,
        settings: Settings,
        *,
        with_cosmos: bool = True,
        with_search: bool = True,
        with_blob: bool = True,
        with_ocr: bool = True,
        with_safety: bool = True,
    ) -> AzureClients:
        """Build the clients that are both requested and configured."""
        credential: DefaultAzureCredential | None = None

        def _credential() -> DefaultAzureCredential:
            nonlocal credential
            if credential is None:
                credential = DefaultAzureCredential()
            return credential

        cosmos_client: CosmosClient | None = None
        cosmos_db: DatabaseProxy | None = None
        if with_cosmos and settings.cosmos.endpoint:
            if settings.cosmos.uses_key:
                logger.warning("Cosmos: key auth (prefer RBAC with Managed Identity)")
                cosmos_client = CosmosClient(
                    settings.cosmos.endpoint, credential=settings.cosmos.key
                )
            else:
                cosmos_client = CosmosClient(settings.cosmos.endpoint, credential=_credential())
            cosmos_db = cosmos_client.get_database_client(settings.cosmos.database)

        search_client: SearchClient | None = None
        if with_search and settings.search.endpoint:
            search_cred = (
                AzureKeyCredential(settings.search.key)
                if settings.search.uses_key
                else _credential()
            )
            if settings.search.uses_key:
                logger.warning("AI Search: key auth (prefer RBAC with Managed Identity)")
            search_client = SearchClient(
                endpoint=settings.search.endpoint,
                index_name=settings.search.index_name,
                credential=search_cred,
            )

        blob_client: BlobServiceClient | None = None
        if not with_blob:
            pass
        elif settings.blob.uses_connection_string:
            logger.warning("Blob: connection string auth (prefer account_url + Managed Identity)")
            blob_client = BlobServiceClient.from_connection_string(settings.blob.connection_string)
        elif settings.blob.account_url:
            blob_client = BlobServiceClient(settings.blob.account_url, credential=_credential())

        # Document Intelligence: keyless needs the account to carry a custom
        # subdomain, because the regional endpoint
        # (westeurope.api.cognitive.microsoft.com) accepts keys only - there is
        # no resource in the URL for a token to be scoped to. Terraform sets
        # `custom_subdomain_name` for exactly this reason.
        ocr_client: DocumentIntelligenceClient | None = None
        if with_ocr and settings.document_intelligence.configured:
            if settings.document_intelligence.uses_key:
                logger.warning(
                    "Document Intelligence: key auth (prefer RBAC with Managed Identity)"
                )
                ocr_client = DocumentIntelligenceClient(
                    endpoint=settings.document_intelligence.endpoint,
                    credential=AzureKeyCredential(settings.document_intelligence.key),
                )
            else:
                ocr_client = DocumentIntelligenceClient(
                    endpoint=settings.document_intelligence.endpoint,
                    credential=_credential(),
                )

        # Content Safety: the same custom-subdomain requirement as Document
        # Intelligence, for the same reason - a bearer token needs a resource
        # in the URL to be scoped to.
        safety_client: ContentSafetyClient | None = None
        if with_safety and settings.content_safety.configured:
            if settings.content_safety.uses_key:
                logger.warning("Content Safety: key auth (prefer RBAC with Managed Identity)")
                safety_client = ContentSafetyClient(
                    endpoint=settings.content_safety.endpoint,
                    credential=AzureKeyCredential(settings.content_safety.key),
                )
            else:
                safety_client = ContentSafetyClient(
                    endpoint=settings.content_safety.endpoint,
                    credential=_credential(),
                )

        logger.info(
            "Azure clients ready (cosmos=%s search=%s blob=%s ocr=%s safety=%s)",
            cosmos_client is not None,
            search_client is not None,
            blob_client is not None,
            ocr_client is not None,
            safety_client is not None,
        )
        return cls(
            settings=settings,
            credential=credential,
            cosmos_client=cosmos_client,
            cosmos_db=cosmos_db,
            search_client=search_client,
            blob_client=blob_client,
            document_intelligence_client=ocr_client,
            content_safety_client=safety_client,
        )

    def shared_credential(self) -> DefaultAzureCredential:
        """The one credential for the process, created on first use.

        Everything that needs ``DefaultAzureCredential`` (Cosmos, Blob, the
        ingestion queue) takes it from here, so there is one token cache and
        one thing to close.
        """
        if self.credential is None:
            self.credential = DefaultAzureCredential()
        return self.credential

    # --- accessors that fail loudly instead of returning None ---

    def require_cosmos(self) -> DatabaseProxy:
        if self.cosmos_db is None:
            raise RuntimeError("Cosmos DB is not configured (set COSMOS_ENDPOINT)")
        return self.cosmos_db

    def require_search(self) -> SearchClient:
        if self.search_client is None:
            raise RuntimeError("Azure AI Search is not configured (set SEARCH_ENDPOINT)")
        return self.search_client

    def require_document_intelligence(self) -> DocumentIntelligenceClient:
        if self.document_intelligence_client is None:
            raise RuntimeError(
                "Document Intelligence is not configured (set DOCUMENT_INTELLIGENCE_ENDPOINT)"
            )
        return self.document_intelligence_client

    def require_content_safety(self) -> ContentSafetyClient:
        if self.content_safety_client is None:
            raise RuntimeError("Content Safety is not configured (set CONTENT_SAFETY_ENDPOINT)")
        return self.content_safety_client

    def require_blob_container(self) -> ContainerClient:
        if self.blob_client is None:
            raise RuntimeError(
                "Blob Storage is not configured (set BLOB_ACCOUNT_URL or BLOB_CONNECTION_STRING)"
            )
        return self.blob_client.get_container_client(self.settings.blob.container)

    async def aclose(self) -> None:
        for client in (
            self.search_client,
            self.content_safety_client,
            self.document_intelligence_client,
            self.blob_client,
            self.cosmos_client,
            self.credential,
        ):
            if client is None:
                continue
            try:
                await client.close()
            except Exception:  # pragma: no cover - best effort on shutdown
                logger.exception("Error closing %s", type(client).__name__)
