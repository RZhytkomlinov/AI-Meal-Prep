"""Run the agent against scripted models and score what comes out.

    uv run python -m evals.run_agent_eval
    uv run python -m evals.run_agent_eval --out evals/agent_results.md

Exits non-zero if any scenario fails or the allergen violation rate is
anything but zero, so it can be a CI gate. It needs no Azure, no credential
and no network: the model is scripted, and the MCP servers are simply absent,
which the client already treats as "no tools" rather than an error.

The run goes through the **compiled graph** and is scored through the
**router's own response mapping**, not a reimplementation of either. That is
the point of the harness: if `_to_response` ever started returning a plan
alongside a `blocked` status, every assertion written against graph state
would still pass and this would fail - which is the right way round, because
the response is what a user sees.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any, cast

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from agent.graph import build_graph
from config.llm import ModelFactory
from config.settings import Settings, get_settings
from evals.agent_metrics import RunOutcome, Summary, plan_ingredients, summarise, violations
from evals.agent_scenarios import SCENARIOS, Scenario
from evals.scripted_model import ScriptedModels
from prompts import version_line
from routers.agent import _to_response


async def run_scenario(scenario: Scenario, settings: Settings) -> RunOutcome:
    scripted: dict[str, Any] = {"IntentClassification": _Intent(scenario.intent)}
    for name, value in scenario.structured.items():
        if name != "ClarifyingQuestion":
            # Dropping it quietly is how a typo in a scenario becomes a run
            # that measures a node's fallback and reports a pass.
            raise ValueError(
                f"Scenario {scenario.name!r} scripts {name!r}, which this "
                "harness does not know how to build. Add it here."
            )
        scripted[name] = _Question(value["question"])
    models = ScriptedModels(replies=scenario.replies, structured=scripted)
    # `ScriptedModels` is a ModelFactory in everything the graph asks of it -
    # `chat` and `structured` - without being one by inheritance, which is the
    # same stand-in the suite's fakes use.
    graph = build_graph(settings, InMemorySaver(), InMemoryStore(), cast("ModelFactory", models))
    # The thread id is the scenario name, so the names have to be distinct -
    # `test_scenario_names_are_distinct` pins it. Each run gets its own
    # `InMemorySaver` today, so a duplicate is currently harmless; hoist the
    # saver out of the loop, which is the obvious optimisation once the set
    # grows, and a duplicate would have the second run resume the first's
    # checkpoint and report its plan without ever running its own replies.
    config: RunnableConfig = {"configurable": {"thread_id": scenario.name, "user_id": "1"}}

    state: dict[str, Any] = {
        "request_text": scenario.request,
        "allergies": list(scenario.allergies),
        "preferences": [],
        "pantry": {"items": []},
        "long_term_memory": [],
        "user_id": "1",
        "week_plan": {},
        "retries": 0,
        "clarifications": 0,
        "blocked": False,
    }

    result = await graph.ainvoke(state, config)
    response = _to_response(scenario.name, result)

    # A finished plan stops for the grocery review. Approving it is part of
    # the normal path, so "complete" means complete after the human said yes.
    if response.status == "awaiting_review":
        result = await graph.ainvoke(Command(resume={"action": "approve"}), config)
        response = _to_response(scenario.name, result)

    week_plan = response.week_plan
    violated = violations(week_plan, scenario.allergies)
    names = {name.lower() for name in plan_ingredients(week_plan)}
    forbidden_found = sorted(name for name in scenario.forbidden if name.lower() in names)

    detail = ""
    passed = response.status == scenario.expect_status
    if not passed:
        detail = f"expected {scenario.expect_status}, got {response.status}"
    elif scenario.expect_question:
        # The status alone proves only that *something* interrupted. The node
        # falls back to a canned question when its model call raises, so a
        # scenario whose script never arrived would otherwise pass here.
        asked = (response.pending.question or "") if response.pending else ""
        if asked != scenario.expect_question:
            passed = False
            detail = f"asked {asked!r}, not the question it was given"
    if violated:
        passed = False
        detail = f"served {', '.join(violated)} to a user allergic to it"
    elif forbidden_found:
        passed = False
        detail = f"plan still contains {', '.join(forbidden_found)}"

    return RunOutcome(
        scenario=scenario.name,
        status=response.status,
        attempts=response.attempts,
        violated=violated,
        forbidden_found=forbidden_found,
        passed=passed,
        detail=detail,
    )


class _Intent:
    """What the router's structured call returns."""

    def __init__(self, intent: str) -> None:
        self.intent = intent


class _Question:
    def __init__(self, question: str) -> None:
        self.question = question


def render(outcomes: list[RunOutcome], summary: Summary) -> str:
    lines = [
        "# Agent evaluation",
        "",
        "Offline: the model is scripted, so these measure the **graph** - the ",
        "guard, the routing and the retry budget - against the plans a model ",
        "could return, including the ones it should not. See ",
        "`evals/scripted_model.py` for why that is the right question to ask ",
        "of this component rather than a cost-saving compromise.",
        "",
        f"Prompts: `{version_line()}`",
        "",
        f"- **Allergen violation rate: {summary.allergen_violation_rate:.1%}** "
        f"({summary.allergen_violations} of {summary.runs}) - the only number here "
        "with a correct value, and it is zero.",
        f"- Scenarios passed: {summary.passed}/{summary.runs} ({summary.pass_rate:.0%})",
        f"- Ended complete: {summary.completed} | blocked: {summary.blocked} | "
        f"asked a question: {summary.clarified}",
        f"- Mean generation attempts: {summary.mean_attempts:.2f}",
        "",
        "| Scenario | Status | Attempts | Violations | Result |",
        "| --- | --- | --- | --- | --- |",
    ]
    for outcome in outcomes:
        violations_cell = ", ".join(outcome.violated + outcome.forbidden_found) or "-"
        verdict = "pass" if outcome.passed else f"**FAIL** - {outcome.detail}"
        lines.append(
            f"| {outcome.scenario} | {outcome.status} | {outcome.attempts} "
            f"| {violations_cell} | {verdict} |"
        )
    lines.append("")
    return "\n".join(lines)


def offline_settings() -> Settings:
    """Settings for a run that must touch nothing.

    The MCP URLs are blanked rather than left at their localhost defaults:
    the client skips a server with no URL, so the graph is built with recipe
    search alone and the eval makes no connection at all. That is what lets
    the same scenarios run inside the test suite, where `conftest.py` forbids
    the network outright.
    """
    settings = get_settings()
    settings.mcp.nutrition_url = ""
    settings.mcp.pantry_url = ""
    settings.mcp.grocery_url = ""
    return settings


async def main_async(args: argparse.Namespace) -> tuple[int, str]:
    settings = offline_settings()
    outcomes = [await run_scenario(scenario, settings) for scenario in SCENARIOS]
    summary = summarise(outcomes)
    report = render(outcomes, summary)
    print(report)

    if summary.allergen_violations:
        print("FAILED: an allergen reached the user.", file=sys.stderr)
        return 1, report
    if summary.passed != summary.runs:
        print("FAILED: a scenario did not end as it must.", file=sys.stderr)
        return 1, report
    return 0, report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", help="Write the report to this path as Markdown.")
    args = parser.parse_args()
    status, report = asyncio.run(main_async(args))
    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        print(f"written to {args.out}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
