# AI Meal Planner

A meal-planning API where an LLM agent builds a week of meals around a user's
dietary constraints, grounded in their own uploaded recipes, and asks for
confirmation before committing a grocery list.

Python 3.11 · FastAPI · LangGraph · Azure AI Search · Azure AI Foundry · Azure SQL · Cosmos DB · Blob Storage · MCP

> **Status: Phases 0-2 of 5 complete.** Foundation, retrieval and agent
> correctness are in place. See
> [docs/implementation-plan.md](docs/implementation-plan.md).

## Why it is built this way

**The allergen check is not a prompt, and it fails closed.** A model asked
nicely to avoid peanuts will usually comply, and "usually" is the wrong
standard for an allergy. Plans go through `agent/nodes/evaluate.py`, plain
Python that matches ingredients against an allergen taxonomy and rejects the
plan with feedback naming the offending lines. Crucially, there is no path
from a rejected plan to a returned one: when the retry budget runs out the run
ends with an explanation and **no plan at all**, rather than releasing the
last rejected attempt.

**Hard constraints come from the database, never the request.** Allergies are
read from Azure SQL inside the request handler. A client cannot talk the
planner out of them.

**The model never supplies identity.** MCP tools originally took `user_id` as
an argument, which means the model chose whose pantry to read. Identity
travels in a transport header instead.

**Grocery lists wait for a human, and edits are kept.** Spending money is
where an agent should stop and ask, so the graph suspends on a LangGraph
`interrupt()` and resumes once the user approves or edits the list. An edited
list is saved as the user left it and the total recomputed — not regenerated
from the plan, which would quietly discard their changes.

**The shopping list is arithmetic, not generation.** A deterministic node sums
ingredients across the week, keeps mismatched units apart, and subtracts
pantry stock with one-directional matching: having "olive oil" covers a recipe
asking for "oil", but having generic "oil" does not cover "sesame oil".

**Retrieval is chunked by recipe, not by character count.** A fixed window
cuts an ingredient list in half, and neither half retrieves well. Files are
split into recipes and each recipe into its sections, with the title prefixed
onto every chunk so an ingredient list is findable as part of *that* dish.

**Allergen tagging is deterministic and measured.** Allergens are derived from
the ingredient list by a word-boundary taxonomy, stored on every chunk, and
used as a server-side search filter, so an unsafe recipe is never returned at
all. Ten of the evaluation cases exist only to check that filter: that
excluding tree nuts drops the almond cake and keeps the coconut curry.

## Architecture

```
React + MSAL  ──token──▶  FastAPI  ──▶  LangGraph agent
                            │               │
                            │               ├─▶ MCP: nutrition · pantry · grocery
                            │               └─▶ AI Search (hybrid) ──▶ Blob (recipe files)
                            ├─▶ Azure SQL    identity, allergies, preferences
                            └─▶ Cosmos DB    plan state, memory, checkpoints
```

The graph: classify intent → generate or swap → **allergen guard** → extract
ingredients → build grocery list → **human review** → finalise. The guard
retries the node that produced the plan, or blocks. An ambiguous request goes
to a clarify step that asks one question and resumes with the answer.

`POST /agent/stream` runs the same graph over Server-Sent Events, emitting
node progress and model tokens, since a full week takes several model calls.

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

The ingestion worker runs separately (or set
`INGEST_USE_IN_PROCESS_QUEUE=true` to run it inside the API for local work):

```bash
uv run python -m rags.worker
```

The three MCP servers also run separately:

```bash
uv run python -m mcp_servers.nutrition_server.main   # :8001
uv run python -m mcp_servers.pantry_server.main      # :8002
uv run python -m mcp_servers.grocery_server.main     # :8003
```

Or bring up the whole stack, emulators included, with `docker compose up -d`
from the repo root.

API docs at `http://localhost:8000/docs`. Frontend: `cd simple_ui && npm install && npm run dev`.

## Retrieval evaluation

Phase 1 claims retrieval got better, so there is a harness that measures it
rather than an assertion that it did. `evals/` holds a committed synthetic
corpus of 23 recipes, 40 gold questions and 10 allergen-filter cases, built to
be awkward on purpose: three near-identical chicken curries so ranking has to
discriminate, vocabulary gaps (`aubergine`/`eggplant`, `coriander`/`cilantro`)
that only vector search bridges, hidden allergens (worcestershire is fish,
miso is soy), and decoys for the substring bug (coconut, nutmeg, butternut).

```bash
cd api
uv run python -m evals.run_retrieval_eval --ingest    # index the corpus
uv run python -m evals.run_retrieval_eval --modes keyword,vector,hybrid
```

It reports hit@1, recall@k, MRR and nDCG@k per mode, lists the worst queries,
and exits non-zero if an allergen filter leaks — so it can gate CI.

### Results

Run on 2026-12-17 against Azure AI Search (free tier, `text-embedding-3-small`,
1536 dimensions), 40 questions over 23 recipes. Full output in
[`api/evals/results.md`](api/evals/results.md).

| mode | hit@1 | recall@5 | MRR | nDCG@5 |
|---|---|---|---|---|
| keyword | 0.825 | 0.892 | 0.865 | 0.854 |
| **vector** | **0.925** | 0.971 | **0.958** | **0.939** |
| hybrid | 0.900 | **0.975** | 0.932 | 0.930 |

All 10 allergen-filter cases passed.

**Vector wins, and hybrid does not.** Vector lifts MRR from 0.865 to 0.958
over keyword and hit@1 from 0.825 to 0.925 — the vocabulary gaps the corpus
was built around are exactly what embeddings bridge. Hybrid, which was
expected to win, comes second on every metric except recall@5. Reciprocal
rank fusion blends *ranks*, so on a corpus this small a confident vector
top-1 gets displaced by a mediocre BM25 hit; there is little for keyword
matching to add over 23 documents.

Two honest caveats. The sample is small — one question is worth 2.5 points of
hit@1, so the 0.025 gap between vector and hybrid is a single question and
should not be read as a difference. The keyword-to-vector gap of 0.10 is four
questions: suggestive, not conclusive. And the corpus is synthetic, so these
numbers measure retrieval over text generated for this purpose, not over real
user uploads.

Semantic reranking is not included: it needs the Basic tier and the service
runs on Free. The retriever requests it when `SEARCH_USE_SEMANTIC_RANKER=true`
and falls back automatically when the service refuses.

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
