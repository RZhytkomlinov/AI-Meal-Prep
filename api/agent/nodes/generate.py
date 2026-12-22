"""
Plan generation.

Three changes from the first version:

* **Structured output.** The plan was the raw text of the model's last message,
  which the guard then fed to ``json.loads`` - broken by a markdown fence and
  with no shape guarantee even when it parsed. The generator is now asked for
  a ``WeekPlan`` and the result is validated.
* **Grounded in the user's own recipes.** The ``search_recipes`` tool is
  supplied, bound to this user, so "use my usual weeknight recipes" works and
  meals can cite the recipe they came from.
* **Retries know what went wrong.** The guard's feedback names the offending
  ingredient lines, and ``origin_node`` is recorded so a failed swap is
  retried as a swap rather than regenerating the whole week.
"""

import json
from collections.abc import Awaitable
from typing import Any, Protocol

from langchain.agents import create_agent
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from agent.graph_schemas import WeekPlan
from agent.state import MealPlanState, Preference
from agent.tools import build_tools, retriever_from_config, safety_from_config, user_id_from
from config.llm import ModelFactory
from config.settings import Settings
from observability.logger import logger

_SYSTEM_PROMPT = """You are a meal-planning assistant. Produce a structured \
week of meals.

HARD CONSTRAINTS - never violate these under any circumstances:
  Allergies: {allergies}
A deterministic checker inspects every ingredient you list and rejects the
whole plan if it finds any of these, including in derived or hidden forms
(butter and ghee are milk; satay is peanut; worcestershire sauce is fish).
Do not list an allergen and note it as optional, and do not suggest removing
it - replace the dish.

Soft preferences - lean towards these, but they never override the above:
  {preferences}

Already in the user's pantry, prefer using these first:
  {pantry}

What you know about this user from past runs:
  {memory}
{feedback_block}
Tools:
- search_recipes: the user's own recipe collection. Call it first and build
  the plan from what it returns where you reasonably can, setting
  source_recipe_id on those meals. If it returns nothing useful, suggest your
  own dishes.
- nutrition_lookup: calories and macros when you are unsure.
- check_stock: whether an ingredient is already in the pantry.

List every ingredient a dish needs, with quantities, as the shopping list is
built from them by code. Give each ingredient a bare name, with the amount in
the quantity and unit fields - write name "chicken thigh", quantity 500, unit
"g", never "500g chicken thigh" as the name."""

_FULL_WEEK_TASK = "Plan all seven days: breakfast, lunch and dinner."
_SWAP_TASK = """Change ONLY the single meal the user asked about. Return the \
complete week with every other meal byte-for-byte identical to the current \
plan below.

Current plan:
{current_plan}"""


def _format_memory(memory: list[dict[str, Any]]) -> str:
    if not memory:
        return "(nothing yet)"
    facts = [str(entry.get("fact") or entry.get("value") or entry) for entry in memory[:10]]
    return "; ".join(facts)


def _format_preferences(preferences: list[Preference]) -> str:
    if not preferences:
        return "(none recorded)"
    return (
        "; ".join(
            f"{entry.get('key')}={entry.get('value')}" for entry in preferences if entry.get("key")
        )
        or "(none recorded)"
    )


def _format_pantry(pantry: dict[str, Any] | None) -> str:
    items = (pantry or {}).get("items") or []
    names = [str(entry.get("name", entry)) for entry in items]
    return ", ".join(names[:40]) or "(empty)"


def build_system_prompt(state: MealPlanState) -> str:
    feedback = state.get("eval_feedback")
    feedback_block = f"\nPREVIOUS ATTEMPT REJECTED: {feedback}\n" if feedback else ""
    return _SYSTEM_PROMPT.format(
        allergies=", ".join(state.get("allergies", [])) or "(none recorded)",
        preferences=_format_preferences(state.get("preferences", [])),
        pantry=_format_pantry(state.get("pantry")),
        memory=_format_memory(state.get("long_term_memory", [])),
        feedback_block=feedback_block,
    )


def extract_week_plan(result: Any) -> WeekPlan | None:
    """Pull a WeekPlan out of whatever the agent returned.

    Deliberately forgiving about the envelope - ``structured_response`` is the
    documented key, but a tool-calling loop can also finish with the JSON in
    the last message - and strict about the contents, which are validated.
    Returning None lets the guard reject the attempt rather than the node
    raising and killing the run.
    """
    if isinstance(result, WeekPlan):
        return result

    if isinstance(result, dict):
        structured = result.get("structured_response")
        if structured is not None:
            try:
                return (
                    structured
                    if isinstance(structured, WeekPlan)
                    else WeekPlan.model_validate(structured)
                )
            except Exception:
                logger.warning("structured_response did not validate as a WeekPlan")

        messages = result.get("messages") or []
        if messages:
            content = getattr(messages[-1], "content", None) or ""
            if isinstance(content, list):
                # Some providers return content as a list of blocks.
                content = "".join(
                    block.get("text", "") for block in content if isinstance(block, dict)
                )
            text = str(content).strip()
            # Strip a markdown fence if present - the exact failure that broke
            # json.loads in the first version.
            if text.startswith("```"):
                text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
            if text.startswith("{"):
                try:
                    return WeekPlan.model_validate(json.loads(text))
                except Exception:
                    logger.warning("Last message was not a valid WeekPlan")

    return None


async def _run_agent(
    llm: BaseChatModel, state: MealPlanState, task: str, tools: list[BaseTool]
) -> WeekPlan | None:
    agent = create_agent(llm, tools=tools, response_format=WeekPlan)
    result = await agent.ainvoke(
        {
            "messages": [
                {"role": "system", "content": build_system_prompt(state)},
                {"role": "user", "content": f"{state['request_text']}\n\n{task}"},
            ]
        }
    )
    return extract_week_plan(result)


async def _tools_for(
    settings: Settings, state: MealPlanState, config: RunnableConfig
) -> list[BaseTool]:
    """Recipe search plus the MCP tool servers, all bound to this user."""
    return await build_tools(
        settings,
        user_id=user_id_from(state, config),
        allergies=list(state.get("allergies") or []),
        retriever=retriever_from_config(config),
        safety=safety_from_config(config),
        # Set once by the router from the request body. Read here rather than
        # taken as a tool argument, so the model cannot widen the scope.
        include_public=bool(state.get("include_public_recipes")),
    )


class PlanNode(Protocol):
    def __call__(
        self, state: MealPlanState, config: RunnableConfig
    ) -> Awaitable[MealPlanState]: ...


def make_plan_nodes(settings: Settings, models: ModelFactory) -> tuple[PlanNode, PlanNode]:
    """The generate and swap nodes, bound to ``settings`` and sharing one model."""

    def chat_model() -> BaseChatModel:
        return models.chat(temperature=settings.llm.temperature)

    async def generate_plan_node(state: MealPlanState, config: RunnableConfig) -> MealPlanState:
        tools = await _tools_for(settings, state, config)
        plan = await _run_agent(chat_model(), state, _FULL_WEEK_TASK, tools)
        retries = state.get("retries", 0) + 1

        if plan is None:
            return {
                "week_plan": {},
                "retries": retries,
                "origin_node": "generate_plan",
                "valid": False,
            }

        logger.info("Generated plan with %d meal(s)", len(plan.all_meals()))
        return {
            "week_plan": plan.model_dump(),
            "retries": retries,
            # Recorded so a guard rejection retries *this* node. The first
            # version always retried generate_plan, so a failed single-meal
            # swap regenerated the entire week.
            "origin_node": "generate_plan",
        }

    async def swap_meal_node(state: MealPlanState, config: RunnableConfig) -> MealPlanState:
        tools = await _tools_for(settings, state, config)
        current = state.get("week_plan") or {}
        task = _SWAP_TASK.format(current_plan=json.dumps(current, ensure_ascii=False)[:8000])

        plan = await _run_agent(chat_model(), state, task, tools)
        retries = state.get("retries", 0) + 1

        if plan is None:
            return {
                "retries": retries,
                "origin_node": "swap_meal",
                "valid": False,
            }

        return {
            "week_plan": plan.model_dump(),
            "retries": retries,
            "origin_node": "swap_meal",
        }

    return generate_plan_node, swap_meal_node
