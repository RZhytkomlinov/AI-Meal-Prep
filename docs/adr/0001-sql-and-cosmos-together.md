# ADR 0001: Azure SQL and Cosmos DB side by side

**Status:** accepted · **Date:** 2026-12-08

## Context

The app has two kinds of state. Identity and dietary constraints are small,
relational, and must be correct: a user has many allergies, an allergy
belongs to one user, and a plan must never be generated against a stale copy.
Plan state is the opposite: a nested week of meals, a pantry, a grocery list
and a growing pile of learned preferences, all read and written as a whole for
one user at a time.

## Decision

Keep both. Azure SQL holds identity and constraints with real foreign keys and
migrations. Cosmos holds per-user documents, partitioned by `user_id`, so one
agent run loads its whole context from a single partition with no joins.

## Consequences

- Allergies get database-level integrity, which matters because they are a
  safety constraint rather than a preference.
- An agent run costs one single-partition Cosmos read plus one indexed SQL
  read, instead of several joins.
- Two stores to provision, and no transaction spanning them. Acceptable: the
  only cross-store write is "user signed in", which is idempotent.
- LangGraph checkpoints live in Cosmos next to the state they describe.

## Alternatives

- **Everything in SQL.** Week plans become either JSON columns (losing the
  reason to use SQL) or a deep table hierarchy rebuilt on every read.
- **Everything in Cosmos.** Loses foreign keys on the one piece of data where
  correctness matters most, and migrations become application code.
