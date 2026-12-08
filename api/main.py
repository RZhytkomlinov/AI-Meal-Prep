"""
FastAPI application factory.

The previous ``main.py`` mounted only the auth router, so the agent and recipe
endpoints were unreachable even before their import errors. CORS origins came
from a hardcoded list that did not include Vite's default port.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app_lifespan import lifespan
from config.settings import get_settings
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


def create_app() -> FastAPI:
    settings = get_settings()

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

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.include_router(health.router)
    app.include_router(auth.router)
    app.include_router(user.router)
    app.include_router(rag.router)
    app.include_router(agent.router)

    return app


app = create_app()
