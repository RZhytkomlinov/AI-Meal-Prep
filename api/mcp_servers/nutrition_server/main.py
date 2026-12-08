"""
Standalone MCP server exposing nutrition lookups. Run separately from the
main API: `python -m mcp_servers.nutrition_server.main` (port 8001).
Deliberately a single file - it's a small, focused tool server, not the
flagship app, so keeping it minimal is appropriate rather than a smell.
"""

import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("nutrition-server", stateless_http=True)

USDA_API_KEY = "REPLACE_ME"
USDA_SEARCH_URL = "https://api.nal.usda.gov/fdc/v1/foods/search"


@mcp.tool()
async def nutrition_lookup(food_name: str) -> dict:
    """Look up calories and macros (protein/carbs/fat) for a food item by name."""
    async with httpx.AsyncClient() as client:
        resp = await client.get(
            USDA_SEARCH_URL,
            params={"query": food_name, "pageSize": 1, "api_key": USDA_API_KEY},
        )
        resp.raise_for_status()
        data = resp.json()

    if not data.get("foods"):
        return {"food_name": food_name, "found": False}

    food = data["foods"][0]
    nutrients = {n["nutrientName"]: n["value"] for n in food.get("foodNutrients", [])}
    return {
        "food_name": food.get("description", food_name),
        "found": True,
        "calories": nutrients.get("Energy"),
        "protein_g": nutrients.get("Protein"),
        "carbs_g": nutrients.get("Carbohydrate, by difference"),
        "fat_g": nutrients.get("Total lipid (fat)"),
    }


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
