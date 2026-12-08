# AI Meal Planner

A meal-planning API where an LLM agent builds a week of meals around a user's
dietary constraints, grounded in their own uploaded recipes, and asks for
confirmation before committing a grocery list.

Python 3.11 · FastAPI · LangGraph · Azure AI Search · Azure AI Foundry · Azure SQL · Cosmos DB · Blob Storage · MCP

> **Status: Phase 0 of 5 complete.** Foundation, schema, dependency injection
> and the test suite are in place. The agent graph runs but has two known
> safety defects, documented below with failing tests. See
> [docs/implementation-plan.md](docs/implementation-plan.md).

## Why it is built this way

**The allergen check is not a prompt.** A model asked nicely to avoid peanuts
will usually comply, and "usually" is the wrong standard for an allergy. Plans
go through `agent/nodes/evaluate.py`, plain Python that inspects the generated
ingredients and rejects the plan with feedback the generator must act on. The
constraint is a guarantee, not a suggestion.

**Hard constraints come from the database, never the request.** Allergies are
read from Azure SQL inside the request handler. A client cannot talk the
planner out of them.

**The model never supplies identity.** MCP tools originally took `user_id` as
an argument, which means the model chose whose pantry to read. Identity
travels in a transport header instead.

**Grocery lists wait for a human.** Spending money is where an agent should
stop and ask, so the graph suspends on a LangGraph `interrupt()` and resumes
once the user approves or edits the list.

## Architecture

```
React + MSAL  ──token──▶  FastAPI  ──▶  LangGraph agent
                            │               │
                            │               ├─▶ MCP: nutrition · pantry · grocery
                            │               └─▶ AI Search (hybrid) ──▶ Blob (recipe files)
                            ├─▶ Azure SQL    identity, allergies, preferences
                            └─▶ Cosmos DB    plan state, memory, checkpoints
```

The graph: classify intent → generate or swap → **allergen guard** (retry on
failure) → build grocery list → **human review** → finalise.

## Running it

Needs Python 3.11+, [uv](https://docs.astral.sh/uv/), and the Microsoft ODBC
Driver 18 for SQL Server.

```bash
cd api
cp .env.example .env     # fill in Entra ID at minimum
uv sync
uv run pytest            # needs no Azure resources
uv run alembic upgrade head
uv run uvicorn main:app --reload
```

The three MCP servers run separately:

```bash
uv run python -m mcp_servers.nutrition_server.main   # :8001
uv run python -m mcp_servers.pantry_server.main      # :8002
uv run python -m mcp_servers.grocery_server.main     # :8003
```

Or bring up the whole stack, emulators included, with `docker compose up -d`
from the repo root.

API docs at `http://localhost:8000/docs`. Frontend: `cd simple_ui && npm install && npm run dev`.

## Tests

```bash
cd api && uv run pytest
```

The suite runs against in-memory SQLite and a locally generated RSA keypair,
so there is nothing to provision. Token verification is tested against the
real code path, including the cases that matter: expired tokens, a token
minted for a different audience, a different issuer, and an HS256 token
forged with the public key as the secret.

Two tests are `xfail(strict=True)` and describe defects on purpose:

| Defect | Test |
|---|---|
| The allergen guard fails **open** — after the retry limit it ships a plan it rejected | `test_exhausted_retries_must_not_ship_an_unsafe_plan` |
| Allergen matching is substring-based — `nut` flags coconut, `peanut` misses satay | `test_allergen_matching_should_not_be_substring_based` |

They are the acceptance criteria for the next phase.

## Layout

See [CLAUDE.md](CLAUDE.md) for the directory map, conventions and commands,
[docs/azure-resources.md](docs/azure-resources.md) for the resource inventory
and the data-plane roles each service needs, and `docs/adr/` for design
decisions.
