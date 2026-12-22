# ADR 0007: LLM tracing is Langfuse, on a TracerProvider of its own

**Status:** accepted · **Date:** 2026-12-21 · **Supersedes** the Phase 3 plan

## Context

The implementation plan said `langchain-azure-ai`'s OpenTelemetry tracer into
Application Insights, visible in Foundry's Traces view. Two things reversed it:
Langfuse is vendor-neutral and self-hostable, and it is what the role this
project was built for names.

Cost does not decide it. Langfuse Cloud is free on Hobby and $29/month on Core,
while self-hosting it needs six services - web, worker, Postgres, Redis, a
mandatory ClickHouse and blob storage - at roughly $737/month on Container
Apps. App Insights is already provisioned and free under 5 GB a month. Both is
possible, because Langfuse speaks OTel.

## Decision

Traces to Langfuse, request telemetry and logs to Application Insights.

The implementation detail that matters: the Langfuse client is constructed with
`tracer_provider=TracerProvider()`, and **that provider is never registered
globally**. `configure_azure_monitor` has already claimed the global one, with
FastAPI, httpx and SQLAlchemy auto-instrumentation hanging off it. Sharing it
fails in both directions at once - every HTTP and database span in the process
reaches Langfuse, where each one is a billable observation, and every Langfuse
span reaches App Insights, where none of them belong.

## Consequences

- `test_langfuse_never_touches_the_global_tracer_provider` is the regression
  test, and it was confirmed against the live SDK rather than only the docs.
- Isolated providers still share OTel *context*, so a span whose parent lives
  in the other provider can appear orphaned. Accepted: the join between the two
  systems is identity on the observation, not the span tree.
- **Do not pin the trace id to the request id.** `CallbackHandler` accepts one
  and it is the obvious thing to reach for, but the SDK already groups a run
  with the `interrupt()` resume that finishes it, keyed on `thread_id` - and
  those arrive on two requests with two different request ids, so seeding from
  the request id splits them and breaks the human-in-the-loop view.
- The join therefore runs the other way: Langfuse's own `last_trace_id` is
  written into the request's log line, so App Insights hands over a trace id to
  open rather than something to search for. It has to, because Langfuse v4's
  public API returns no observation metadata at all - the request id attached
  there is readable in the UI and not queryable.
- Reading `last_trace_id` is only safe because the handler is built per run; on
  a shared one it would race between requests.
- The worker traces too, because `rags/extraction.py` asks the model for
  metadata on every ingested document - without it, those were the one set of
  LLM calls with no cost attached to them.

## Alternatives

- **Foundry / App Insights only.** One fewer account, and the traces land in a
  view built for infrastructure rather than for prompts and completions.
- **Share the global provider.** Billable noise in one system and foreign spans
  in the other, which is the failure this ADR exists to prevent.
