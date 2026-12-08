from __future__ import annotations

from pydantic import BaseModel


class HealthOut(BaseModel):
    status: str
    app_env: str


class ReadinessOut(BaseModel):
    """Per-dependency readiness. ``ready`` is false if any required
    dependency is down, so a platform probe can hold traffic back."""

    ready: bool
    checks: dict[str, str]
