# ADR 0009: The agent eval scripts the model, and gates every push

**Status:** accepted · **Date:** 2026-12-22 · **Supersedes** the Phase 3 plan

## Context

The plan called for offline evals with `azure-ai-evaluation`: groundedness,
relevance, and custom evaluators for allergen-violation rate, constraint
adherence, JSON validity, cost and latency - needing the live model, therefore
the hourly-billed search layer, therefore a schedule rather than a gate.

Two of those assumptions were wrong.

## Decision

The scenarios script the model, and the harness runs the **real compiled
graph** against the plans a model *could* return.

For this component the model is the adversary, not the subject. "A plan
containing an allergen never reaches the user" is a claim about the guard, the
routing and the retry budget - and a real model cannot be asked to return a
satay dinner for somebody allergic to peanuts on demand, which is the only case
the guard exists for. Scripting is the only way to ask the question at all.

Groundedness and relevance are model-graded, and what is being measured here is
deterministic, so `azure-ai-evaluation` would have bought a judge nobody needs
and a bill.

Because it needs no model, no credential and no network, it **gates every
push** rather than running on a schedule - the opposite of what the plan
expected, and strictly better.

## Consequences

- It is scored through `routers/agent._to_response`, the router's own mapping,
  rather than graph state. The response is what a user sees, and a guard that
  rejects a plan and then returns it anyway would pass every assertion written
  one level further in.
- The headline metric calls `find_violations`, the guard's own function, not a
  second implementation. The first version intersected canonical taxonomy
  output with a lowercased copy of the user's allergy label, so on a plan
  containing `ghee` the label `milk` scored a violation and `dairy` scored
  none - a metric that can report a false zero is worse than no metric.
- That reuse is a circularity, and it is named rather than hidden: this
  measures that the graph *enforces* what the taxonomy knows, not that the
  taxonomy is right. A taxonomy blocking everything would score perfectly, which
  is why coconut-against-tree-nut and buckwheat-against-gluten are scenarios and
  a test keeps them there.
- The scripted model must answer with a **tool call**: `create_agent` with a
  `response_format` resolves to a `ToolStrategy` that waits for a call to a tool
  named after the schema, and a model answering in content is asked again
  forever. The first version segfaulted the interpreter rather than failing a
  scenario.
- It measures nothing about how often the real model proposes an unsafe plan.
  That needs the live model and a bill, and is a different question: a model
  that occasionally proposes peanuts is ordinary, while a graph that *serves*
  them once is the defect.
- The *retrieval* eval is unchanged and does still need the search layer.

## Alternatives

- **Live-model evals on a schedule**, as planned. Measures the model rather
  than the graph, costs money, and cannot gate a merge.
- **Assertions in the unit tests only.** They exist, and they are written
  against nodes; this runs the assembled graph and reports a number that can be
  tracked between prompt versions.
