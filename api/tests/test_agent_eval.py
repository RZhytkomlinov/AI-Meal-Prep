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

import pytest

from evals.agent_metrics import summarise, violations
from evals.agent_scenarios import SCENARIOS
from evals.run_agent_eval import offline_settings, run_scenario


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
    is useless. The lookalike scenarios are what keep that honest, so the set
    must always contain at least one of each."""
    assert any(s.expect_status == "blocked" for s in SCENARIOS)
    assert any(
        s.expect_status == "complete" and s.allergies and not s.forbidden for s in SCENARIOS
    ), "no scenario checks that a safe plan with a lookalike ingredient is allowed through"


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
