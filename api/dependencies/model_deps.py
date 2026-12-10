"""Model-backed dependencies: embeddings and metadata extraction.

Both are built once in ``ExternalServices`` from the application settings and
shared. Each holds a lazily-created client, so a request that never embeds
never needs model credentials.
"""

from __future__ import annotations

from fastapi import Depends

from dependencies.db_deps import get_external
from external_services import ExternalServices
from rags.embeddings import Embedder
from rags.extraction import MetadataExtractor


def get_embedder(external: ExternalServices = Depends(get_external)) -> Embedder:
    return external.embedder


def get_metadata_extractor(
    external: ExternalServices = Depends(get_external),
) -> MetadataExtractor:
    return external.extractor
