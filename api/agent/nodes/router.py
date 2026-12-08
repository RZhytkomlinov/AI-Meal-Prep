from functools import lru_cache

from langchain.chat_models import init_chat_model
from pydantic import BaseModel, Field

from agent.state import MealPlanState
from config.settings import get_settings


class IntentClassification(BaseModel):
    intent: str = Field(
        description="One of: full_week_plan, swap_single_meal, grocery_list, clarify"
    )


@lru_cache(maxsize=1)
def _router_llm():
    """Built on first use, not at import. Creating the client at import time
    meant importing this module required valid model credentials, which broke
    tests and any process that only needed the graph's shape."""
    settings = get_settings()
    return init_chat_model(
        settings.llm.chat_model, temperature=settings.llm.router_temperature
    ).with_structured_output(IntentClassification)


_ROUTER_PROMPT = """Classify the user's request into exactly one category:
- full_week_plan: they want a new/updated full week of meals
- swap_single_meal: they want to change one specific meal
- grocery_list: they only want a shopping list for an existing plan
- clarify: the request is ambiguous, ask a follow-up instead

Request: {request_text}"""


def classify_intent_node(state: MealPlanState) -> dict:
    result = _router_llm().invoke(_ROUTER_PROMPT.format(request_text=state["request_text"]))
    return {"intent": result.intent}


def route_by_intent(state: MealPlanState) -> str:
    return state["intent"]


def route_after_evaluation(state: MealPlanState) -> str:
    if state.get("valid"):
        return "pass"
    if state.get("retries", 0) >= get_settings().llm.max_plan_retries:
        # FIXME(phase-2): this returns "pass" after exhausting retries, which
        # ships a plan the allergen guard rejected. It must fail closed and
        # surface an error to the user instead.
        return "pass"
    return "retry"


def route_after_human_review(state: MealPlanState) -> str:
    return "approved" if state.get("grocery_review_status") == "approved" else "edited"
