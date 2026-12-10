"""
Nutrition lookups as an MCP server.

Run separately from the API: ``python -m mcp_servers.nutrition_server.main``
(port 8001). Deliberately one file - a small, focused tool server.

The API key is read from settings rather than hardcoded. It used to be a
literal ``REPLACE_ME``, so the server could not work until someone edited the
source, and the placeholder sat in version control looking like a secret.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from mcp.server.fastmcp import FastMCP

from config.logger import configure_logging, get_logger
from config.settings import Settings

logger = get_logger("mcp.nutrition")

USDA_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"
REQUEST_TIMEOUT = 10.0


def create_server(settings: Settings, http_client: httpx.AsyncClient | None = None) -> FastMCP:
    """Build the nutrition tool server from explicit settings.

    One ``httpx.AsyncClient`` is shared by every call, so connections to USDA
    are pooled. Pass ``http_client`` to inject a fake in tests; a client made
    here is closed when the server shuts down.
    """
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=REQUEST_TIMEOUT)

    @asynccontextmanager
    async def lifespan(_server: FastMCP) -> AsyncIterator[None]:
        try:
            yield
        finally:
            if owns_client:
                await client.aclose()

    mcp = FastMCP("nutrition-server", stateless_http=True, lifespan=lifespan)

    @mcp.tool()
    async def nutrition_lookup(food_name: str) -> dict:
        """Look up calories and macros (protein/carbs/fat) for a food item by name."""
        try:
            response = await client.get(
                USDA_SEARCH_URL,
                params={
                    "query": food_name,
                    "pageSize": 1,
                    "api_key": settings.third_party.usda_api_key,
                },
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            # A tool must not raise into the agent loop: the model should be
            # told the lookup failed and carry on without it.
            logger.warning(
                "USDA lookup failed for %r: HTTP %s", food_name, exc.response.status_code
            )
            return {"food_name": food_name, "found": False, "error": "lookup unavailable"}
        except Exception:
            logger.exception("USDA lookup failed for %r", food_name)
            return {"food_name": food_name, "found": False, "error": "lookup unavailable"}

        foods = data.get("foods") or []
        if not foods:
            return {"food_name": food_name, "found": False}

        food = foods[0]
        nutrients = {
            nutrient["nutrientName"]: nutrient["value"]
            for nutrient in food.get("foodNutrients", [])
            if "nutrientName" in nutrient and "value" in nutrient
        }
        return {
            "food_name": food.get("description", food_name),
            "found": True,
            "calories": nutrients.get("Energy"),
            "protein_g": nutrients.get("Protein"),
            "carbs_g": nutrients.get("Carbohydrate, by difference"),
            "fat_g": nutrients.get("Total lipid (fat)"),
        }

    return mcp


if __name__ == "__main__":
    from config.settings import get_settings

    # Composition root: this process resolves its settings exactly once.
    settings = get_settings()
    configure_logging(settings)
    create_server(settings).run(transport="streamable-http")
