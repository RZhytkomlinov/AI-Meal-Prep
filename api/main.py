"""
FastAPI application factory.

The previous ``main.py`` mounted only the auth router, so the agent and recipe
endpoints were unreachable even before their import errors. CORS origins came
from a hardcoded list that did not include Vite's default port.
"""

from __future__ import annotations

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app_lifespan import lifespan
from config.settings import Settings, get_settings
from dependencies.rate_limit_deps import enforce_default_rate_limit
from exceptions.handlers import register_error_handlers
from middleware import RequestMetadataMiddleware
from observability.logger import configure_logging
from observability.telemetry import configure_telemetry
from observability.tracing import configure_tracing
from routers import agent, auth, health, rag, user

DESCRIPTION = """
Meal-planning API.

* **Entra ID** bearer tokens authenticate every route except `/health`.
* **Azure SQL** holds identity and dietary constraints.
* **Cosmos DB** holds per-user plan state and LangGraph checkpoints.
* **Azure AI Search** backs recipe retrieval over files in Blob Storage.
* A **LangGraph** agent plans the week, with a deterministic allergen guard
  and a human review step before any grocery list is finalised.
"""


def create_app(settings: Settings) -> FastAPI:
    """Build the app from explicit settings; nothing here reads the environment."""
    configure_logging(settings)
    # After configure_logging: it creates the namespaces this attaches to. A
    # no-op without a connection string, so tests and local runs are unaffected.
    configure_telemetry(settings)
    # After the Azure distro: it claims the global TracerProvider, and
    # Langfuse deliberately takes one of its own rather than sharing it.
    configure_tracing(settings)
    app = FastAPI(
        title="AI Meal Planner API",
        description=DESCRIPTION,
        version="0.1.0",
        lifespan=lifespan,
        # Interactive docs are useful locally but should not be public in prod.
        docs_url="/docs" if settings.app_env != "prod" else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.app_env != "prod" else None,
    )

    # Reached by every dependency through ``get_app_settings``.
    app.state.settings = settings

    # Outermost, so a request rejected by CORS or by auth still gets an id and
    # still appears in the logs with one.
    app.add_middleware(RequestMetadataMiddleware)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        # Without this a browser on another origin cannot *read* these two,
        # whatever the response carries: fetch exposes only the CORS-safelisted
        # headers, and neither of these is one. Both are set for a client to
        # act on - `Retry-After` on a 429, and `X-Request-Id` on everything, so
        # that "a user can quote the one string that finds every log line for
        # their request" is true from a browser and not only from curl. It
        # cannot be caught locally, where the UI and the API are usually the
        # same origin or not cross-origin at all.
        expose_headers=["X-Request-Id", "Retry-After"],
    )

    # Error bodies carry the request id, so a user can quote the one string
    # that finds every log line for their request.
    register_error_handlers(app)

    # Health is deliberately not limited: it is the readiness probe, it is
    # unauthenticated, and there is no user to key a limit on. Container Apps
    # drops a replica out of the load balancer on a failed probe, so a limited
    # /health/ready would turn a burst of traffic into no traffic at all.
    app.include_router(health.router)

    # Everything else is authenticated, so every one of these has an Entra
    # object id to key an allowance against. This is the whole list, in one
    # place, on purpose.
    limited = [Depends(enforce_default_rate_limit)]
    app.include_router(auth.router, dependencies=limited)
    app.include_router(user.router, dependencies=limited)
    app.include_router(rag.router, dependencies=limited)
    # The agent router gets the general allowance here and declares the small
    # one per route, in routers/agent.py: /run and /stream spend LLM tokens,
    # /resume spends nothing and must stay reachable so a user can collect a
    # plan they have already paid for. The same split applies in routers/rag.py.
    app.include_router(agent.router, dependencies=limited)

    return app


# Composition root: the single place the process resolves its settings.
app = create_app(get_settings())
