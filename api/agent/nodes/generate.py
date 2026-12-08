from functools import lru_cache

from langchain.agents import create_agent
from langchain.chat_models import init_chat_model

from agent.state import MealPlanState
from config.settings import get_settings
from mcp_client.client import get_mcp_tools


@lru_cache(maxsize=1)
def _llm():
    """Lazily built so importing this module needs no model credentials."""
    settings = get_settings()
    return init_chat_model(settings.llm.chat_model, temperature=settings.llm.temperature)


_SYSTEM_PROMPT = """You are a meal-planning assistant. Build a 7-day meal plan.

Hard constraints (never violate): {allergies}
Soft preferences (nudge toward, don't force): {preferences}
Pantry on hand (prefer using these first): {pantry}
{feedback_block}

Use the nutrition_lookup tool to check calories/macros for anything you're
unsure about, and pantry_check to see what's already available before
suggesting new ingredients. Return the plan as structured JSON:
{{"days": [{{"day": "Monday", "breakfast": ..., "lunch": ..., "dinner": ...}}, ...]}}
"""


async def generate_plan_node(state: MealPlanState) -> dict:
    tools = await get_mcp_tools(["nutrition", "pantry"])
    agent = create_agent(_llm(), tools=tools)

    feedback_block = ""
    if state.get("eval_feedback"):
        feedback_block = f"Previous attempt was rejected for: {state['eval_feedback']}. Fix this."

    system = _SYSTEM_PROMPT.format(
        allergies=state.get("allergies", []),
        preferences=state.get("preferences", []),
        pantry=state.get("pantry", {}),
        feedback_block=feedback_block,
    )

    result = await agent.ainvoke(
        {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": state["request_text"]},
            ]
        }
    )

    # last message content is expected to be the structured plan JSON
    plan = result["messages"][-1].content
    return {"week_plan": plan, "retries": state.get("retries", 0) + 1}


async def swap_meal_node(state: MealPlanState) -> dict:
    tools = await get_mcp_tools(["nutrition", "pantry"])
    agent = create_agent(_llm(), tools=tools)

    system = _SYSTEM_PROMPT.format(
        allergies=state.get("allergies", []),
        preferences=state.get("preferences", []),
        pantry=state.get("pantry", {}),
        feedback_block="Only replace the single meal the user asked about; keep the rest of the week_plan unchanged.",
    )

    result = await agent.ainvoke(
        {
            "messages": [
                {"role": "system", "content": f"{system}\nCurrent plan: {state.get('week_plan')}"},
                {"role": "user", "content": state["request_text"]},
            ]
        }
    )
    return {"week_plan": result["messages"][-1].content, "retries": state.get("retries", 0) + 1}
