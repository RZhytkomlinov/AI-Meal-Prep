"""ASGI middleware. HTTP-layer concerns only; nothing here holds logic."""

from middleware.request_metadata import RequestMetadataMiddleware

__all__ = ["RequestMetadataMiddleware"]
