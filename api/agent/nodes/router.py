"""
Intent classification and every conditional edge.

The routing fixes in this file are the substance of the phase:

* ``route_after_evaluation`` used to return ``"pass"`` once the retry budget
  ran out, shipping a plan the guard had just rejected for containing an
  allergen. It now routes to ``blocked``.
* A retry goes back to whichever node produced the plan, read from
  ``origin_node``. Previously every retry went to ``generate_plan``, so a
  failed single-meal swap regenerated the whole week.
* ``route_after_human_review`` sent "edited" back to ``build_grocery_list``,
  which rebuilt the list and discarded the edits, then interrupted again.
  Both outcomes now finish.
"""

from __future__ import annotations

from typing import Literal, cast, get_args

from pydantic import BaseModel, Field

from agent.nodes.clarify import MAX_CLARIFICATIONS
from agent.state import AsyncNode, Intent, MealPlanState
from config.llm import ModelFactory
from config.settings import Settings
from observability.logger import logger


class IntentClassification(BaseModel):
    intent: str = Field(
        description="One of: full_week_plan, swap_single_meal, grocery_list, clarify"
    )


VALID_INTENTS = get_args(Intent)
EvaluationRoute = Literal["pass", "retry_generate", "retry_swap", "blocked"]

_ROUTER_PROMPT = """Classify the user's request into exactly one category:
- full_week_plan: they want a new or updated full week of meals
- swap_single_meal: they want to change one specific meal in an existing plan
- grocery_list: they only want a shopping list for the plan they already have
- clarify: the request is too ambiguous to act on

Request: {request_text}"""


def make_classify_intent_node(settings: Settings, models: ModelFactory) -> AsyncNode:
    """The intent classifier, bound to ``settings`` and the shared model factory."""

    async def classify_intent_node(state: MealPlanState) -> MealPlanState:
        try:
            result = await models.structured(
                IntentClassification, temperature=settings.llm.router_temperature
            ).ainvoke(_ROUTER_PROMPT.format(request_text=state.get("request_text", "")))
            intent = result.intent.strip().lower()
        except Exception:
            logger.exception("Intent classification failed; treating as a full week plan")
            # Defaulting to the main path beats failing the run; the guard
            # still protects the output either way.
            intent = "full_week_plan"

        if intent not in VALID_INTENTS:
            logger.warning("Unknown intent %r; treating as a full week plan", intent)
            intent = "full_week_plan"

        # Asking twice and still being unclear is worse than attempting the
        # request, so the clarify loop is capped.
        if intent == "clarify" and state.get("clarifications", 0) >= MAX_CLARIFICATIONS:
            logger.info("Clarification limit reached; attempting the request as given")
            intent = "full_week_plan"

        return {"intent": cast(Intent, intent)}

    return classify_intent_node


def route_by_intent(state: MealPlanState) -> Intent:
    intent = state.get("intent", "full_week_plan")

    # A grocery-only request needs an existing plan to build from.
    if intent == "grocery_list" and not (state.get("week_plan") or {}).get("days"):
        logger.info("Grocery list requested with no existing plan; generating one first")
        return "full_week_plan"

    return intent


def route_after_clarify(state: MealPlanState) -> Literal["classify_intent", "blocked"]:
    """Back to classification with the answer, or stop if none came."""
    return "blocked" if state.get("blocked") else "classify_intent"


def route_after_evaluation(state: MealPlanState, settings: Settings) -> EvaluationRoute:
    """Pass, retry the originating node, or fail closed.

    The crucial property: there is no path from a rejected plan to a returned
    plan. Running out of retries routes to ``blocked``, not to ``pass``.
    """
    if state.get("valid"):
        return "pass"

    max_retries = settings.llm.max_plan_retries
    if state.get("retries", 0) >= max_retries:
        logger.warning(
            "Guard still rejecting after %d attempt(s); failing closed",
            state.get("retries", 0),
        )
        return "blocked"

    return "retry_swap" if state.get("origin_node") == "swap_meal" else "retry_generate"


def route_after_human_review(state: MealPlanState) -> Literal["finalize"]:
    """Both approval and editing are terminal. Editing used to loop."""
    return "finalize"
