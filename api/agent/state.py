from operator import add
from typing import Annotated, Any, Literal

from typing_extensions import TypedDict


class MealPlanState(TypedDict, total=False):
    # --- input ---
    user_id: str
    request_text: str
    intent: Literal["full_week_plan", "swap_single_meal", "grocery_list", "clarify"]

    # --- loaded once at run start from SQL (login) + Cosmos (per-run) ---
    allergies: list[str]  # hard constraints
    preferences: list[dict]  # soft signals
    pantry: dict
    long_term_memory: list[dict]

    # --- working state ---
    week_plan: dict
    grocery_list: dict
    estimated_cost: float

    # --- evaluator loop ---
    valid: bool
    eval_feedback: str
    retries: int

    # --- human-in-the-loop ---
    grocery_review_status: Literal["pending", "approved", "edited"]

    # --- misc ---
    messages: Annotated[list[Any], add]  # accumulates tool/LLM messages if you log them
