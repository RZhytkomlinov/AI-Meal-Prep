# ADR 0008: Readiness makes real calls, and only SQL gates traffic

**Status:** accepted · **Date:** 2026-12-22

## Context

`/health/ready` reported `ok` for Cosmos, Search, Blob and the queue whenever a
*client object* existed - which happens at startup from configuration alone and
says nothing about whether the service answers or the identity may call it -
and ran `SELECT 1` for SQL, which any schema answers.

Both halves were then demonstrated on one afternoon, with the endpoint
returning 200 and every check green: the managed identity had no
`Search Index Data Contributor` assignment, so every data-plane call 403'd and
the worker abandoned each document after four attempts; and the database was a
migration behind - `b2c3d4e5f6a7` against a head of `c3d4e5f6a7b8` - so every
query naming `recipe_document.ocr_pages` failed with "Invalid column name". A readiness check that cannot fail is worse
than none, because the platform believes it.

## Decision

Each dependency makes one real metadata call with the credential it would use
for work - a document count, a container HEAD, a Cosmos read,
`get_queue_properties` - and SQL compares `alembic_version` against
`models/schema_version.py`. The queue gets its own call: blob and queue are
separate data planes with separate role assignments, so a working blob says
nothing about it. The checks run concurrently, because five sequential round
trips time out on a cold serverless database.

Making a cheap endpoint expensive is most of the risk, so four things about
*how* are as deliberate as the checks themselves.

**Only SQL gates traffic.** These are shared dependencies: one blip in Search
would otherwise fail the probe on every replica at once, and the API would serve
nothing - including the half that was working. The rest are reported, and
`degraded` in the body is the field to alert on.

**The result is cached for five seconds.** The endpoint is unauthenticated,
public and deliberately unlimited, which was free at one `SELECT 1` and is not
at five data-plane calls against quota-metered free tiers. Five seconds is
under the platform's ten-second interval, so a probe never sees a cached
answer.

**A schema *ahead* of the image is not a failure.** Migrations are the admin's
job and run before the image that needs them, so between the two every replica
is older than the database - and a rollback is that state indefinitely.
Equality would make a routine additive migration an outage. `KNOWN_REVISIONS`
tells them apart: a revision this image has a migration file for is *behind* it
and holds traffic back; anything else is ahead, and serves.

**A check that hangs is a check that failed.** No client here sets a timeout,
so azure-core's default read timeout of 300 seconds applies, and a connection
accepted and never answered would hold the whole round past the probe's own
five seconds - dropping the replica exactly as a required dependency would,
with no error to attribute it to. Each check gets three seconds.

## Consequences

- `EXPECTED_REVISION` is a constant rather than a runtime lookup, because
  finding alembic's head inside the container means reading `alembic.ini` and
  `versions/` and depending on the working directory. Two tests read that
  directory in CI instead, so the fragile half fails a build rather than a
  deployment. **Add a migration, update both.**
- The failure message is logged and not returned: the endpoint is public, so the
  body carries only the exception type.
- Tracebacks are logged on the transition into failure, not on every probe. At
  one probe per ten seconds a weekend of failure is 35,000 identical stack
  traces in a workspace whose free allowance is 5 GB a month.

## Alternatives

- **Keep it cheap.** It was cheap, and it reported a replica as ready that
  could not serve a request.
- **Require every check.** One shared-dependency blip empties the load
  balancer, which is a worse outage than the degradation it was reporting.
