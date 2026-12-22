# ADR 0005: Rate limiting is a dependency, keyed on the Entra `oid`

**Status:** accepted · **Date:** 2026-12-22

## Context

One signed-in user can spend real money here: a week plan is several model
calls, an upload is OCR pages and embeddings, and the free tiers have monthly
allowances rather than per-request prices. The point of a limit is to cap what
one person can spend, not to meter a product.

## Decision

A sliding window per `(policy, principal)`, checked in a FastAPI dependency,
counted in the process.

Three parts of that are easy to undo by accident.

**Keyed on `oid`, not `sub` and not the IP.** `sub` is pairwise per
application, so the same person arriving through a second client would get a
second allowance. An IP is a corporate NAT at one end and a phone changing
cells at the other.

**A dependency, not middleware.** Middleware runs before FastAPI resolves
anything, so it has no validated principal - only a token it would have to
validate itself, or a forgeable claim, and a limit on a forgeable value is not
a limit. The dependency declares `get_token_claims` rather than
`get_current_user`, so a request about to be refused opens no database session.

**Refused requests are not recorded.** Counting them lets a client hammering
the endpoint hold its own window open indefinitely, and makes every
`Retry-After` it was handed a lie.

`/health/ready` is never limited: Container Apps drops a replica out of the
load balancer on a failed readiness probe, so limiting it would turn a burst
into an outage.

## Consequences

- The counters are per replica and `api_max_replicas` is 2, so the real
  ceiling is twice the configured number. Accepted - see the first paragraph.
- Which routes are expensive is pinned by a test, because a costly route added
  later with no dependency is capped only by the general allowance and nothing
  else would notice.
- `/agent/resume` charges itself, from the body: a grocery decision regenerates
  nothing and must stay reachable, or a user is refused the step that finishes
  work they have already paid for. A clarification answer re-enters the
  generate node and is the same spend as a fresh run.
- `RateLimiter` has one method, so a Redis-backed one can replace it without
  touching a route.

## Alternatives

- **An API gateway or Front Door policy.** Correct for a product, and it keys
  on the IP by default - which is the thing this needed to avoid - and costs
  more than the services it would protect.
- **Redis.** Removes the per-replica multiplier and adds a service to
  provision, for a deployment that scales to zero and whose point is to cost
  nothing.
