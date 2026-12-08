from langgraph.types import interrupt

from agent.state import MealPlanState
from mcp_client.client import get_mcp_tools


async def build_grocery_list_node(state: MealPlanState) -> dict:
    tools = await get_mcp_tools(["grocery", "pantry"])
    price_tool = next(t for t in tools if t.name == "get_price")
    stock_tool = next(t for t in tools if t.name == "check_stock")

    ingredients = state.get("_pending_ingredients") or []  # populated upstream from week_plan
    items, total = [], 0.0
    for ing in ingredients:
        in_stock = await stock_tool.ainvoke({"item": ing})
        if in_stock:
            continue
        price = await price_tool.ainvoke({"item": ing, "store": "default"})
        items.append({"item": ing, "price": price})
        total += price

    return {
        "grocery_list": {"items": items},
        "estimated_cost": round(total, 2),
        "grocery_review_status": "pending",
    }


def review_grocery_list_node(state: MealPlanState) -> dict:
    """Pauses the graph and hands control back to the API layer. The API returns
    the pending list to the frontend; when the user responds, the API resumes
    the graph with Command(resume=decision)."""
    decision = interrupt(
        {
            "grocery_list": state["grocery_list"],
            "estimated_cost": state["estimated_cost"],
        }
    )

    if decision.get("action") == "approve":
        return {"grocery_review_status": "approved"}

    # user edited the list themselves - trust their edits, re-price on next pass
    return {
        "grocery_review_status": "edited",
        "grocery_list": decision.get("edited_list", state["grocery_list"]),
    }


def finalize_node(state: MealPlanState) -> dict:
    return {"grocery_review_status": "approved"}
