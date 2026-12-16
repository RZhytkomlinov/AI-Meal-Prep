"""
The planning graph.

Shape::

    classify_intent ──┬─ full_week_plan ──▶ generate_plan ─┐
                      ├─ swap_single_meal ─▶ swap_meal ────┤
                      ├─ grocery_list ─────────────────────┼──▶ evaluate_plan
                      └─ clarify ─▶ clarify ─▶ (re-classify or blocked)
                                                               │
                        ┌──────────────────────────────────────┤
                        │  retry_generate / retry_swap         │
                        ▼                                      ▼
                   (origin node)                        pass ──▶ extract_ingredients
                                                     blocked ──▶ blocked ──▶ END
                                                                 │
                                   build_grocery_list ◀──────────┘
                                             │
                                    review_grocery_list (interrupt)
                                             │
                                          finalize ──▶ END

What changed
------------
* **There is no edge from a rejected plan to a returned plan.** Exhausting the
  retry budget routes to ``blocked``, not to ``pass``. The old graph shipped a
  plan the guard had rejected.
* **Retries return to the node that produced the plan**, via ``origin_node``,
  so a failed single-meal swap is retried as a swap.
* **``extract_ingredients`` exists.** The grocery node previously read a
  state key nothing wrote.
* **``clarify`` asks a question and resumes.** It used to go straight to END.
* **Editing the grocery list is terminal.** It used to loop back into
  ``build_grocery_list``, which rebuilt the list and discarded the edits.

The graph is built by a factory taking its persistence, so tests can compile
it with in-memory savers and the app with Cosmos. Compiling at import time
with a module-level ``MemorySaver`` is what made the first version untestable.
"""

from __future__ import annotations

from functools import partial

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore

from agent.nodes.clarify import make_clarify_node
from agent.nodes.evaluate import blocked_node, evaluate_plan_node
from agent.nodes.generate import make_plan_nodes
from agent.nodes.grocery import (
    finalize_node,
    make_build_grocery_list_node,
    review_grocery_list_node,
)
from agent.nodes.ingredients import extract_ingredients_node
from agent.nodes.router import (
    make_classify_intent_node,
    route_after_clarify,
    route_after_evaluation,
    route_after_human_review,
    route_by_intent,
)
from agent.state import MealPlanState
from config.llm import ModelFactory
from config.settings import Settings


def build_workflow(settings: Settings, models: ModelFactory | None = None) -> StateGraph:
    """The uncompiled graph, so tests can inspect its shape.

    ``settings`` is injected into every node that needs it, so nothing in the
    graph reaches for global configuration.
    """
    models = models or ModelFactory(settings)
    workflow = StateGraph(MealPlanState)
    generate_plan_node, swap_meal_node = make_plan_nodes(settings, models)

    workflow.add_node("classify_intent", make_classify_intent_node(settings, models))
    workflow.add_node("clarify", make_clarify_node(settings, models))
    workflow.add_node("generate_plan", generate_plan_node)
    workflow.add_node("swap_meal", swap_meal_node)
    workflow.add_node("evaluate_plan", evaluate_plan_node)
    workflow.add_node("blocked", blocked_node)
    workflow.add_node("extract_ingredients", extract_ingredients_node)
    workflow.add_node("build_grocery_list", make_build_grocery_list_node(settings))
    workflow.add_node("review_grocery_list", review_grocery_list_node)
    workflow.add_node("finalize", finalize_node)

    workflow.set_entry_point("classify_intent")

    # --- intent routing ---
    workflow.add_conditional_edges(
        "classify_intent",
        route_by_intent,
        {
            "full_week_plan": "generate_plan",
            "swap_single_meal": "swap_meal",
            # A grocery-only request reuses the existing plan, so it skips
            # generation but still goes through the guard - the plan it is
            # shopping for must be safe even if it was made earlier.
            "grocery_list": "evaluate_plan",
            "clarify": "clarify",
        },
    )

    # --- clarification loops back to classification with the answer ---
    workflow.add_conditional_edges(
        "clarify",
        route_after_clarify,
        {"classify_intent": "classify_intent", "blocked": "blocked"},
    )

    # --- the guard, and its only three outcomes ---
    workflow.add_edge("generate_plan", "evaluate_plan")
    workflow.add_edge("swap_meal", "evaluate_plan")
    workflow.add_conditional_edges(
        "evaluate_plan",
        partial(route_after_evaluation, settings=settings),
        {
            "retry_generate": "generate_plan",
            "retry_swap": "swap_meal",
            "pass": "extract_ingredients",
            # The fix that matters: running out of retries ends the run,
            # it does not release the plan.
            "blocked": "blocked",
        },
    )
    workflow.add_edge("blocked", END)

    # --- shopping list, then human review ---
    workflow.add_edge("extract_ingredients", "build_grocery_list")
    workflow.add_edge("build_grocery_list", "review_grocery_list")
    workflow.add_conditional_edges(
        "review_grocery_list",
        route_after_human_review,
        {"finalize": "finalize"},
    )
    workflow.add_edge("finalize", END)

    return workflow


def build_graph(
    settings: Settings,
    checkpointer: BaseCheckpointSaver | None = None,
    store: BaseStore | None = None,
    models: ModelFactory | None = None,
) -> CompiledStateGraph:
    """Compile the graph with the persistence it should use.

    A checkpointer is not optional in practice: without one, the
    ``interrupt()`` in the review step cannot be resumed, because there is no
    saved state to resume from.
    """
    if checkpointer is None:
        checkpointer = InMemorySaver()

    return build_workflow(settings, models).compile(checkpointer=checkpointer, store=store)
