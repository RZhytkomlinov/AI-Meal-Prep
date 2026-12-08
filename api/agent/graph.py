from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from agent.nodes.evaluate import evaluate_plan_node
from agent.nodes.generate import generate_plan_node, swap_meal_node
from agent.nodes.grocery import build_grocery_list_node, finalize_node, review_grocery_list_node
from agent.nodes.router import (
    classify_intent_node,
    route_after_evaluation,
    route_after_human_review,
    route_by_intent,
)
from agent.state import MealPlanState

# Swap for agent.checkpointer.CosmosDBSaver(container) in production;
# MemorySaver is fine for local dev/demo since it just needs the interrupt/resume contract.
_checkpointer = MemorySaver()


def build_graph():
    workflow = StateGraph(MealPlanState)

    workflow.add_node("classify_intent", classify_intent_node)
    workflow.add_node("generate_plan", generate_plan_node)
    workflow.add_node("swap_meal", swap_meal_node)
    workflow.add_node("evaluate_plan", evaluate_plan_node)
    workflow.add_node("build_grocery_list", build_grocery_list_node)
    workflow.add_node("review_grocery_list", review_grocery_list_node)
    workflow.add_node("finalize", finalize_node)

    workflow.set_entry_point("classify_intent")

    # --- routing ---
    workflow.add_conditional_edges(
        "classify_intent",
        route_by_intent,
        {
            "full_week_plan": "generate_plan",
            "swap_single_meal": "swap_meal",
            "grocery_list": "build_grocery_list",
            "clarify": END,
        },
    )

    # --- evaluator-optimizer retry loop ---
    workflow.add_edge("generate_plan", "evaluate_plan")
    workflow.add_edge("swap_meal", "evaluate_plan")
    workflow.add_conditional_edges(
        "evaluate_plan",
        route_after_evaluation,
        {"retry": "generate_plan", "pass": "build_grocery_list"},
    )

    # --- human-in-the-loop ---
    workflow.add_edge("build_grocery_list", "review_grocery_list")
    workflow.add_conditional_edges(
        "review_grocery_list",
        route_after_human_review,
        {"approved": "finalize", "edited": "build_grocery_list"},
    )

    workflow.add_edge("finalize", END)

    return workflow.compile(checkpointer=_checkpointer)


graph = build_graph()
