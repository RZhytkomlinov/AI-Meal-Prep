"""
Graph state.

Additions over the first version, each fixing a specific defect:

* ``origin_node`` - a failed plan used to be retried by ``generate_plan``
  regardless of which node produced it, so asking to swap one meal and failing
  the guard regenerated the entire week.
* ``violations`` - the guard now reports which allergen was found in which
  ingredient line, so the retry prompt can be specific instead of "try again".
* ``blocked`` / ``blocked_reason`` - the guard fails closed, and the API has to
  be able to tell the difference between "here is your plan" and "no safe plan
  could be produced".
* ``clarifications`` - the clarify path asks a real question and resumes, so it
  needs a counter to stop two parties asking each other forever.
* ``pending_ingredients`` - populated by a real node. The grocery node used to
  read a ``_pending_ingredients`` key that nothing ever wrote, so the shopping
  list was always empty.
"""

from __future__ import annotations

from collections.abc import Awaitable
from operator import add
from typing import Annotated, Any, Literal, Protocol

from typing_extensions import TypedDict

Intent = Literal["full_week_plan", "swap_single_meal", "grocery_list", "clarify"]
ReviewStatus = Literal["pending", "approved", "edited"]
OriginNode = Literal["generate_plan", "swap_meal"]


class Preference(TypedDict):
    key: str
    value: str
    weight: float


class MealPlanState(TypedDict, total=False):
    # --- input ---
    user_id: str
    request_text: str
    intent: Intent
    # Whether recipe search may also read other users' public uploads. Set by
    # the router from the request body, never by the model - see
    # agent/tools/recipe_search.py. In state rather than the run config so it
    # survives the checkpoint and a resumed run keeps the same scope.
    include_public_recipes: bool

    # --- loaded once at run start: SQL (identity, constraints) + Cosmos (state) ---
    allergies: list[str]  # hard constraints, from the database
    preferences: list[Preference]  # soft signals
    pantry: dict[str, Any]
    long_term_memory: list[dict[str, Any]]

    # --- working state ---
    # Serialised WeekPlan. Stored as a dict so checkpointing stays plain JSON;
    # nodes parse it back with WeekPlan.model_validate.
    week_plan: dict[str, Any]
    pending_ingredients: list[dict[str, Any]]
    grocery_list: dict[str, Any]
    estimated_cost: float
    citations: list[str]

    # --- guard loop ---
    valid: bool
    eval_feedback: str
    violations: dict[str, list[str]]
    retries: int
    # Which node produced the current plan, so a retry goes back to it.
    origin_node: OriginNode

    # --- terminal failure (the guard failing closed) ---
    blocked: bool
    blocked_reason: str

    # --- human-in-the-loop ---
    grocery_review_status: ReviewStatus

    # --- clarification ---
    clarifying_question: str
    clarifications: int

    # --- misc ---
    messages: Annotated[list[Any], add]


class AsyncNode(Protocol):
    """An async node. LangGraph matches nodes by the parameter name ``state``."""

    def __call__(self, state: MealPlanState) -> Awaitable[MealPlanState]: ...
