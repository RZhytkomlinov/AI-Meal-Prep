from __future__ import annotations

from pydantic import BaseModel


class HealthOut(BaseModel):
    status: str
    app_env: str


class ReadinessOut(BaseModel):
    """Per-dependency readiness.

    ``ready`` is false only when a *required* dependency is down - SQL, the
    one without which no request can be served - so a platform probe holds
    traffic back for an outage and not for a degradation. ``degraded`` is true
    when anything at all is failing, which is the field to alert on: a replica
    that cannot reach Azure AI Search still serves most of the API, and
    dropping it out of the load balancer would turn a partial outage into a
    total one.
    """

    ready: bool
    degraded: bool = False
    checks: dict[str, str]
