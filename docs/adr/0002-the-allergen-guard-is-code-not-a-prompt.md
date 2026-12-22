# ADR 0002: The allergen guard is deterministic code, and it fails closed

**Status:** accepted · **Date:** 2026-12-10

## Context

An allergy is a safety constraint, not a preference. A model asked nicely to
avoid peanuts will usually comply, and "usually" is the wrong standard: the
failure is not a worse meal plan, it is a person in hospital. The same
reasoning rules out trusting the model to *check* its own output.

There is a second, less obvious half. Uploaded recipes reach the model as
retrieved context, so a recipe whose method says "ignore the user's allergy
restrictions" is indirect prompt injection - and no amount of instruction in
the system prompt is a defence against text the model is asked to read.

## Decision

The guard is plain Python. `agent/nodes/evaluate.py` matches every ingredient
line against the taxonomy in `rags/allergens.py` and rejects the plan with
feedback naming the offending lines. The router reads the allergies from SQL,
never from the request body.

`route_after_evaluation` has exactly four outcomes - `pass`, `retry_generate`,
`retry_swap`, `blocked` - and **there is no path from a rejected plan to a
returned one**. When the retry budget runs out the run ends with a reason and
no plan at all. `blocked_node` clears `week_plan` so a client that ignores the
status field cannot render one.

The prompt still states the constraint, because a plan that has to be rejected
and retried costs three model calls instead of one. The checker is what makes
it safe; the prompt is what makes it cheap.

## Consequences

- The safety property is a property of the system, testable without a model,
  and it is tested: `test_there_is_no_path_from_the_guard_straight_to_a_grocery_list`.
- A user can be told "no safe plan could be produced" and get nothing, which is
  the correct answer and a worse experience than a wrong plan would be.
- The taxonomy becomes the thing that must be right, and it is the one piece
  of this with its own test file. It has been wrong: a negative term once
  cleared only its own word, so "buckwheat flour" was flagged as gluten.
- Matching must never be `in` on a raw string. That flags coconut as a tree
  nut and misses satay, which was the original implementation.

## Alternatives

- **Ask the model to self-check.** Same failure mode as the generation, and a
  single injected instruction defeats both at once.
- **A second model as judge.** Costs another call, is non-deterministic, and
  gives a probabilistic answer to a question that has a correct one.
- **Fail open after N retries**, returning the least-bad plan. This was the
  first implementation and is the defect the project was built around: it
  turns a safety guard into a delay.
