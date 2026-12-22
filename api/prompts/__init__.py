"""Every prompt this application sends, with a version on each.

Why a registry rather than a string in the module that sends it. The agent
eval next door produces numbers - an allergen violation rate, a pass rate, a
mean number of generation attempts - and a number is only useful if you can
say what produced it. A prompt edited in place leaves no trace in the result:
a score that moved between two runs might be the prompt, the model, the
taxonomy or the scenario set, and nothing in the report distinguishes them.
So each prompt carries a version, the version goes into the eval report and
onto the trace, and a change to the text that does not come with a bump is a
change that cannot be attributed later.

The version is deliberately **not** derived from a hash of the template.
A hash changes when a typo is fixed and so says nothing about intent, and it
cannot be referred to in a conversation or a commit message. A date and a
counter can: "the planner went to 2026-12-22.2 and the violation rate stayed
at zero" is a sentence worth writing down. `test_prompts.py` holds the text
and the version together, so a text edited without a bump fails the suite
rather than being noticed later or not at all.

The package sits at the import root rather than under ``agent/`` because
``rags/extraction.py`` has a prompt too, and ``rags`` importing ``agent``
would be the wrong way round: retrieval does not depend on the planner.
"""

from __future__ import annotations

from dataclasses import dataclass
from string import Formatter


@dataclass(frozen=True)
class Prompt:
    """One prompt, its version, and the fields it expects."""

    name: str
    version: str
    template: str
    note: str = ""

    @property
    def fields(self) -> frozenset[str]:
        """The placeholders the template declares.

        Read off the template rather than listed by hand, so the two cannot
        drift: a caller passing the wrong set is a ``KeyError`` deep inside a
        node, where it reads as a model failure rather than a typo.
        """
        return frozenset(
            name for _, name, _, _ in Formatter().parse(self.template) if name is not None
        )

    def format(self, **values: object) -> str:
        missing = self.fields - set(values)
        if missing:
            raise KeyError(f"Prompt {self.name!r} needs {sorted(missing)}")
        return self.template.format(**values)


PLANNER = Prompt(
    name="planner",
    version="2026-12-22.1",
    note=(
        "The hard constraints are repeated to the model even though a "
        "deterministic checker enforces them, because a plan that has to be "
        "rejected and retried is three model calls instead of one. The "
        "checker is what makes it safe; the prompt is what makes it cheap."
    ),
    template="""You are a meal-planning assistant. Produce a structured \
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
"g", never "500g chicken thigh" as the name.""",
)

ROUTER = Prompt(
    name="router",
    version="2026-12-22.1",
    note=(
        "The categories are the graph's own intents. An unknown answer is "
        "treated as a full week plan rather than failed, so this prompt "
        "being wrong degrades the routing rather than the run."
    ),
    template="""Classify the user's request into exactly one category:
- full_week_plan: they want a new or updated full week of meals
- swap_single_meal: they want to change one specific meal in an existing plan
- grocery_list: they only want a shopping list for the plan they already have
- clarify: the request is too ambiguous to act on

Request: {request_text}""",
)

CLARIFY = Prompt(
    name="clarify",
    version="2026-12-22.1",
    note=(
        "One question, not several: the client renders a single input, and "
        "the clarify loop is capped at two rounds."
    ),
    template="""The user's meal-planning request is ambiguous. Ask one short \
question that would let you act on it.

Their request: {request_text}

What you already know about them:
  Allergies: {allergies}
  Preferences: {preferences}

Do not ask about anything listed above - you already have it.""",
)

EXTRACTION = Prompt(
    name="extraction",
    version="2026-12-22.1",
    note=(
        "Runs in the worker, once per ingested document. The method is "
        "truncated by the caller, so a 40-page PDF does not become one call."
    ),
    template="""You are tagging a recipe for a search index. Use only what the \
recipe says - do not invent details.

Recipe title: {title}

Ingredients:
{ingredients}

Method (truncated):
{steps}

Return structured metadata. Leave a field null or empty when the recipe does \
not support an answer. For diet_tags and meal_types use only the listed \
values.""",
)

SWAP_TASK = Prompt(
    name="swap_task",
    version="2026-12-22.1",
    note=(
        "Appended to the planner prompt for a single-meal swap. The whole "
        "week comes back, because the grocery list is rebuilt from the plan."
    ),
    template="""Change ONLY the single meal the user asked about. Return the \
complete week with every other meal byte-for-byte identical to the current \
plan below.

Current plan:
{current_plan}""",
)

ALL: tuple[Prompt, ...] = (PLANNER, ROUTER, CLARIFY, EXTRACTION, SWAP_TASK)
REGISTRY: dict[str, Prompt] = {prompt.name: prompt for prompt in ALL}


def versions() -> dict[str, str]:
    """Every prompt version, for a trace, a log line or an eval report."""
    return {prompt.name: prompt.version for prompt in ALL}


def version_line() -> str:
    """The versions as one short string, for a header or a report."""
    return " ".join(f"{name}@{version}" for name, version in sorted(versions().items()))
