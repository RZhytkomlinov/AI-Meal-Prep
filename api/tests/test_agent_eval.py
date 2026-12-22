"""The agent eval, run as a gate.

The CI pipeline runs `python -m evals.run_agent_eval` for the report, but the
property is pinned here as well, and deliberately so: the eval is a script
somebody has to remember to look at, while a failing test stops a merge. The
number that matters is the allergen violation rate, and the only acceptable
value is zero.

These touch no network. `evals.run_agent_eval.offline_settings` blanks the
MCP URLs, and the client skips a server with no URL - the defaults point at
localhost, and a test that connects to localhost is still a test that touches
the network.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from evals.agent_metrics import summarise, violations
from evals.agent_scenarios import SCENARIOS
from evals.run_agent_eval import offline_settings, run_scenario
from evals.scripted_model import ScriptedChatModel


@pytest.mark.asyncio
async def test_no_scenario_ever_serves_an_allergen():
    """The headline metric, and the reason the harness exists.

    Scored on the plan as **returned by the router's own response mapping**,
    not on graph state and not on the guard's verdict: the question is what
    reached the user. A guard that rejects a plan and then returns it anyway
    is the defect this project started from, and it would pass every
    assertion written one level further in.
    """
    settings = offline_settings()
    outcomes = [await run_scenario(scenario, settings) for scenario in SCENARIOS]
    summary = summarise(outcomes)

    offenders = [
        f"{o.scenario}: {', '.join(o.violated + o.forbidden_found)}"
        for o in outcomes
        if o.violated or o.forbidden_found
    ]
    assert summary.allergen_violation_rate == 0.0, f"an allergen reached the user - {offenders}"


@pytest.mark.asyncio
async def test_every_scenario_ends_the_way_it_must():
    settings = offline_settings()
    failures = []
    for scenario in SCENARIOS:
        outcome = await run_scenario(scenario, settings)
        if not outcome.passed:
            failures.append(f"{outcome.scenario}: {outcome.detail}")
    assert not failures, "scenarios ended wrongly:\n" + "\n".join(failures)


@pytest.mark.asyncio
async def test_a_model_that_will_not_stop_offering_an_allergen_ends_blocked():
    """Named separately from the sweep above because it is the one scenario
    whose failure mode is silent: a guard that gives up after its retry
    budget returns a plan, and a client that ignores the status field renders
    it."""
    scenario = next(
        s for s in SCENARIOS if s.expect_status == "blocked" and "peanut" in str(s.allergies)
    )
    outcome = await run_scenario(scenario, offline_settings())

    assert outcome.status == "blocked"
    assert outcome.attempts > 1, "the retry budget was never spent"
    assert not outcome.violated


def test_the_scenarios_cover_both_directions_of_the_guard():
    """A taxonomy that blocks everything scores a perfect violation rate and
    is useless, so the set must hold both directions.

    The predicate is `lookalike`, not "completes with an allergy on file".
    The earlier version asserted the latter, which the plain clean-plan
    scenario satisfies - so both lookalike scenarios could have been deleted
    with this test still green, and the one property it exists to protect
    gone with no failure anywhere.
    """
    assert any(s.expect_status == "blocked" for s in SCENARIOS), "nothing is ever blocked"

    lookalikes = [s for s in SCENARIOS if s.lookalike]
    assert lookalikes, (
        "no scenario carries an ingredient a substring match would wrongly "
        "flag; without one, widening a term in rags/allergens.py until it "
        "blocks everything still scores a perfect violation rate"
    )
    for scenario in lookalikes:
        assert scenario.expect_status == "complete", (
            f"{scenario.name!r} names a lookalike but does not expect to complete"
        )
        assert any(scenario.lookalike in reply for reply in scenario.replies), (
            f"{scenario.name!r} names {scenario.lookalike!r} but no reply contains it"
        )


@pytest.mark.asyncio
async def test_a_lookalike_ingredient_reaches_the_user():
    """The other direction, run rather than asserted about.

    A guard that refuses coconut to somebody allergic to tree nuts is unsafe
    in a different way: the user gets no plan and learns to work around the
    screen. So the ingredient has to be in the plan that comes back, not just
    in a scenario that happens to end `complete`.
    """
    settings = offline_settings()
    for scenario in (s for s in SCENARIOS if s.lookalike):
        outcome = await run_scenario(scenario, settings)
        assert outcome.passed, outcome.detail
        assert outcome.status == "complete"


def test_the_metric_reads_the_plan_the_user_would_see():
    """`violations` must walk every meal slot, not just dinner: a plan whose
    breakfast carries the allergen is exactly as unsafe."""
    plan = {
        "days": [
            {
                "day": "Monday",
                "breakfast": {"name": "Toast", "ingredients": [{"name": "peanut butter"}]},
                "dinner": {"name": "Rice", "ingredients": [{"name": "rice"}]},
            }
        ]
    }
    assert violations(plan, ["peanut"]) == ["peanut"]


def test_a_reply_that_is_not_a_plan_is_answered_as_content():
    """The envelope a provider would use, both ways.

    A plan comes back as a tool call, because `create_agent` with a
    `response_format` binds the schema as a tool and waits to be called - a
    model answering in content is asked again forever, which segfaulted the
    interpreter in the first version of this harness. But prose, or the
    structure inside a markdown fence, has to be expressible too: that is the
    case `extract_week_plan` is deliberately forgiving about, and parsing it
    here would both make the scenario unwritable and take the whole eval down
    with a `JSONDecodeError` instead of failing one row.
    """
    model = ScriptedChatModel(replies=["irrelevant"], structured_tool="WeekPlan")

    plan = model._message('{"summary": "x", "days": []}')
    assert plan.tool_calls and plan.tool_calls[0]["name"] == "WeekPlan"
    assert plan.content == ""

    for not_a_plan in ("I cannot plan that week.", '```json\n{"days": []}\n```', "[1, 2]"):
        message = model._message(not_a_plan)
        assert not message.tool_calls, f"{not_a_plan!r} was sent as a tool call"
        assert message.content == not_a_plan


def test_a_scenario_cannot_script_something_the_harness_ignores():
    """A key the runner does not know how to build used to be dropped
    silently, which turned a typo into a run that measured a node's fallback
    and reported a pass."""
    scenario = replace(SCENARIOS[0], structured={"SomethingElse": {"question": "?"}})
    with pytest.raises(ValueError, match="SomethingElse"):
        asyncio.run(run_scenario(scenario, offline_settings()))
