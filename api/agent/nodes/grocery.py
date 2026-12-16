"""
Grocery list construction and the human review step.

Fixes from the first version:

* It read ``state["_pending_ingredients"]``, which nothing wrote, so the list
  was always empty. It now consumes what ``extract_ingredients_node``
  produced.
* ``check_stock`` was called without the ``user_id`` the tool requires, so
  every call would have failed validation. Pantry subtraction is done
  deterministically upstream now, and the tool is no longer on this path.
* The "edited" branch routed back to ``build_grocery_list``, which rebuilt the
  list from the plan - discarding the user's edits and immediately
  interrupting again. Edits are now trusted and saved.
"""

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt

from agent.graph_schemas import GroceryItem, GroceryList
from agent.nodes.generate import PlanNode
from agent.state import MealPlanState
from agent.tools import get_mcp_tools_for_user, user_id_from
from config.logger import logger
from config.settings import Settings


def make_build_grocery_list_node(settings: Settings) -> PlanNode:
    """The grocery-list node, bound to ``settings`` (for the MCP client)."""

    async def build_grocery_list_node(
        state: MealPlanState, config: RunnableConfig | None = None
    ) -> MealPlanState:
        """Price the ingredients that are not already in the pantry."""
        pending = state.get("pending_ingredients") or []
        already = (state.get("grocery_list") or {}).get("already_in_pantry", [])

        if not pending:
            logger.info("Nothing to buy: every ingredient is already in the pantry")
            return {
                "grocery_list": GroceryList.priced([], already_in_pantry=already).model_dump(),
                "estimated_cost": 0.0,
                "grocery_review_status": "pending",
            }

        prices = await _price_items(
            settings, [str(item.get("name", "")) for item in pending], state, config
        )

        items = [
            GroceryItem(
                name=str(entry.get("name", "")),
                quantity=entry.get("quantity"),
                unit=entry.get("unit"),
                estimated_price=prices.get(str(entry.get("name", ""))),
                used_in=list(entry.get("used_in") or []),
            )
            for entry in pending
            if str(entry.get("name", "")).strip()
        ]

        grocery_list = GroceryList.priced(items, already_in_pantry=already)
        logger.info(
            "Grocery list: %d item(s), estimated %.2f", len(items), grocery_list.estimated_total
        )

        return {
            "grocery_list": grocery_list.model_dump(),
            "estimated_cost": grocery_list.estimated_total,
            "grocery_review_status": "pending",
        }

    return build_grocery_list_node


async def _price_items(
    settings: Settings,
    names: list[str],
    state: MealPlanState,
    config: RunnableConfig | None = None,
) -> dict[str, float]:
    """Look up prices via the grocery MCP server.

    A pricing failure must not fail the run: an unpriced list is still a
    usable shopping list, so missing prices come back as None.
    """
    try:
        tools = await get_mcp_tools_for_user(
            settings, ["grocery"], user_id=user_id_from(state, config)
        )
        price_tool = next((tool for tool in tools if tool.name == "get_price"), None)
    except Exception:
        logger.exception("Could not load the grocery MCP tools; continuing unpriced")
        return {}

    if price_tool is None:
        logger.warning("get_price tool unavailable; continuing unpriced")
        return {}

    prices: dict[str, float] = {}
    for name in names:
        try:
            price = await price_tool.ainvoke({"item": name, "store": "default"})
            prices[name] = float(price)
        except Exception:
            logger.debug("No price for %r", name)
    return prices


def review_grocery_list_node(state: MealPlanState) -> MealPlanState:
    """Suspend and hand the list back for approval.

    Spending money is where an agent should stop and ask. The API returns the
    pending list to the client and resumes the graph with the decision.
    """
    decision = interrupt(
        {
            "type": "grocery_review",
            "grocery_list": state.get("grocery_list", {}),
            "estimated_cost": state.get("estimated_cost", 0.0),
        }
    )

    if not isinstance(decision, dict):
        # An unrecognised resume value is treated as approval of what was
        # shown, which is what the user saw.
        return {"grocery_review_status": "approved"}

    if decision.get("action") == "approve":
        return {"grocery_review_status": "approved"}

    edited = decision.get("edited_list")
    if not edited:
        return {"grocery_review_status": "approved"}

    # Trust the edits and recompute only the total. The first version threw
    # them away by rebuilding the list from the plan.
    try:
        grocery_list = GroceryList.model_validate(edited)
        grocery_list.estimated_total = round(
            sum(item.estimated_price or 0.0 for item in grocery_list.items), 2
        )
    except Exception:
        logger.exception("Edited grocery list did not validate; keeping the original")
        return {"grocery_review_status": "approved"}

    logger.info("User edited the grocery list to %d item(s)", len(grocery_list.items))
    return {
        "grocery_review_status": "edited",
        "grocery_list": grocery_list.model_dump(),
        "estimated_cost": grocery_list.estimated_total,
    }


def finalize_node(state: MealPlanState) -> MealPlanState:
    """Terminal success. Persistence is the API's job, not the graph's."""
    plan = state.get("week_plan") or {}
    grocery = state.get("grocery_list") or {}
    logger.info(
        "Run complete: %d day(s) planned, %d item(s) to buy",
        len(plan.get("days", [])),
        len(grocery.get("items", [])),
    )
    return {"grocery_review_status": state.get("grocery_review_status", "approved")}
