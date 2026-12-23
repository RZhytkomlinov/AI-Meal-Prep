# AI Meal Planner

A meal-planning API where a LangGraph agent builds a week of meals around a
user's dietary constraints, grounded in their own uploaded recipes, and stops
for human confirmation before committing a grocery list.

Python 3.12 · FastAPI · LangGraph · MCP · Azure AI Search · Azure OpenAI ·
Document Intelligence · Content Safety · Azure SQL · Cosmos DB · Container Apps

**All six phases are complete.** The stack is deployed by its own pipeline,
and it has been used: a photographed recipe is read by the deployed worker,
chunked, tagged with its allergens, indexed and retrieved. 657 tests, with
lint, types and an agent eval on every push.

- [`docs/progress.md`](docs/progress.md) — what happened, pull request by pull request
- [`docs/adr/`](docs/adr/) — the decisions, and the two the plan got wrong
- [`CLAUDE.md`](CLAUDE.md) — conventions, commands and the operational facts that bite

---

## The five things worth reading the code for

**1. The allergen guard is deterministic Python, and it fails closed.**
A model asked nicely to avoid peanuts will usually comply, and "usually" is the
wrong standard for an allergy. Plans go through `agent/nodes/evaluate.py`,
which matches every ingredient against a word-boundary taxonomy and rejects the
plan with feedback naming the offending lines. There is **no path from a
rejected plan to a returned one**: when the retry budget runs out the run ends
with an explanation and no plan at all. `blocked_node` clears the plan, so a
client that ignores the status field cannot render one.
→ [ADR 0002](docs/adr/0002-the-allergen-guard-is-code-not-a-prompt.md)

**2. The model never supplies identity, and never supplies retrieval scope.**
MCP tools take no `user_id` — it arrives in a transport header, verified with
`hmac.compare_digest`. `search_recipes` has no `include_public` argument; the
flag is fixed when the tool is built, from the request body. A model that can
name a user id can be argued into naming a different one, and the text doing
the arguing can arrive inside a retrieved recipe.
→ [ADR 0003](docs/adr/0003-identity-never-travels-as-a-model-argument.md)

**3. Uploaded recipes are screened as untrusted text.** A recipe whose method
says "ignore the user's allergy restrictions" is indirect prompt injection, and
it reaches the model as retrieved context. Content Safety runs moderation *and*
Prompt Shields on user input, and shields every retrieved chunk between search
and the model, **dropping** anything flagged — and anything the character
budget left unexamined, because fail-closed has to cover what nobody looked at.
Demonstrated against the live service: a clean recipe and an injected one in
the same result set, only the second dropped.

**4. Hard constraints come from the database.** Allergies are read from Azure
SQL inside the request handler, never taken from the request body. A client
cannot omit one to get around the guard.

**5. Grocery lists wait for a human.** Spending money is where an agent should
stop and ask, so the graph suspends on a LangGraph `interrupt()` and resumes
when the user approves or edits. An edited list is saved as the user left it
and the total recomputed — not regenerated from the plan, which would quietly
discard their changes.

## Architecture

```
static HTML + MSAL  ──token──▶  FastAPI  ──▶  LangGraph agent
     (no build step)              │              │
                                  │              ├─▶ MCP: nutrition · pantry · grocery
                                  │              ├─▶ AI Search (hybrid, filtered per user)
                                  │              └─▶ Content Safety (shields retrieved text)
                                  ├─▶ Azure SQL     identity, allergies, preferences
                                  ├─▶ Cosmos DB     plan state, memory, checkpoints
                                  └─▶ Blob + Queue  uploads ──▶ worker ──▶ OCR ──▶ index
```

The graph: classify intent → generate or swap → **allergen guard** → extract
ingredients → build grocery list → **human review** → finalise. The guard
retries the node that produced the plan, or blocks. An ambiguous request goes
to a clarify step that asks one question and resumes with the answer.
`POST /agent/stream` runs the same graph over Server-Sent Events.

Ingestion is asynchronous: upload returns 202 and a worker parses, chunks,
tags, embeds and indexes. OCR is a *fallback*, not a step — a file with no text
layer raises `NeedsOcr`, and the OCR'd text then goes through exactly the same
pipeline as a `.txt` file.
→ [ADR 0004](docs/adr/0004-ingestion-is-asynchronous.md)

## Evaluation

Two harnesses, measuring two different things, and only one of them can gate a
merge.

### Agent eval — offline, on every push

```
Allergen violation rate: 0.0% (0 of 6)   ← the only number here with a correct value
Scenarios passed: 6/6
Ended complete: 3 | blocked: 2 | asked a question: 1
Mean generation attempts: 1.67
Prompts: clarify@2026-12-22.1 extraction@2026-12-22.1 planner@2026-12-22.1
         router@2026-12-22.1 swap_task@2026-12-22.1
```

```bash
cd api && uv run python -m evals.run_agent_eval
```

**The model is scripted, and that is the design rather than a saving.** For
this component the model is the adversary, not the subject: *"a plan containing
an allergen never reaches the user"* is a claim about the guard, the routing
and the retry budget, and a real model cannot be asked to return a satay dinner
for somebody allergic to peanuts on demand — which is the only case the guard
exists for. So the scenarios feed the graph the plans a model *could* return
and score what comes out, through the router's own response mapping. It needs
no model, no credential and no network, so it gates every push instead of
running on a schedule.

What the six establish: a clean plan is served; a model that keeps offering
peanuts ends `blocked` after three attempts with no plan attached; a model that
corrects itself is served the corrected plan; `ghee` and `cream` are caught for
a milk allergy, which neither a prompt nor a substring search would catch;
coconut and buckwheat are **not** false positives; an ambiguous request asks a
question rather than guessing.
→ [ADR 0009](docs/adr/0009-the-agent-eval-scripts-the-model.md)

### Retrieval eval — against the live service

40 gold questions over a committed 23-recipe corpus, built to be awkward:
three near-identical chicken curries so ranking has to discriminate,
vocabulary gaps (`aubergine`/`eggplant`, `coriander`/`cilantro`) that only
vector search bridges, hidden allergens (worcestershire is fish, miso is soy),
and decoys for the substring bug (coconut, nutmeg, butternut).

| mode | hit@1 | recall@5 | MRR | nDCG@5 |
|---|---|---|---|---|
| keyword | 0.825 | 0.892 | 0.865 | 0.854 |
| **vector** | **0.925** | 0.971 | **0.958** | **0.939** |
| hybrid | 0.900 | **0.975** | 0.932 | 0.930 |

All 10 allergen-filter cases passed. Full output in
[`api/evals/results.md`](api/evals/results.md).

**Vector wins and hybrid does not**, against the plan's expectation.
Reciprocal rank fusion blends *ranks*, so over 23 documents a mediocre BM25 hit
displaces a confident vector top-1. Two honest caveats: one question is worth
2.5 points of hit@1, so the 0.025 gap between vector and hybrid is a single
question and not a difference; and the corpus is synthetic, so these numbers
measure retrieval over text written for the purpose.

```bash
cd api
uv run python -m evals.run_retrieval_eval --ingest     # needs the search layer up
uv run python -m evals.run_retrieval_eval --modes keyword,vector,hybrid
```

## What it costs to run

Everything sits on a free allowance except the container registry. Cosmos free
tier, the Azure SQL free offer, Search free SKU, Document Intelligence F0,
Content Safety F0, a consumption-only Container Apps environment that scales to
zero, and a Static Web App. **The only standing charge is ACR Basic at
$0.1666/day**, which is why the deployment is built to be stood up for a demo
and torn down again.

Two of those allowances are fragile: Cosmos `free_tier_enabled` and the SQL
free offer are one per subscription and settable **only at creation**, so the
SQL server and database are adopted through `imports.tf` rather than created.
→ [ADR 0006](docs/adr/0006-three-terraform-layers.md)

## Running it

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), and the Microsoft ODBC
Driver 18 for SQL Server.

```bash
cd api
cp .env.example .env     # fill in Entra ID at minimum
uv sync
uv run pytest            # 657 tests, no Azure resources required
uv run alembic upgrade head
uv run uvicorn main:app --reload
```

The ingestion worker and the three MCP servers run as separate processes (or
set `INGEST_USE_IN_PROCESS_QUEUE=true` to run the worker inside the API):

```bash
uv run python -m rags.worker
uv run python -m mcp_servers.nutrition_server.main   # :8001
uv run python -m mcp_servers.pantry_server.main      # :8002
uv run python -m mcp_servers.grocery_server.main     # :8003
```

Or bring the whole stack up, emulators included, with `docker compose up -d`
from the repo root. API docs at `http://localhost:8000/docs`.

The client is four static files. Fill in `config.js`, then serve the folder
**on port 3000** and open `http://localhost:3000` - not `127.0.0.1`, and not
another port:

```bash
cd simple_ui && python -m http.server 3000
```

`http://localhost:3000` is the only local SPA redirect URI registered on the
app registration, and Terraform cannot add another because it holds no Graph
permissions. Any other origin fails with AADSTS50011, whose message is about
redirect URIs and says nothing about the port.

There is no build step, and MSAL is vendored rather than loaded from a CDN:
nobody rebuilds a page that has no build, and an unpinned CDN script would sit
inside the token path.
→ [ADR 0010](docs/adr/0010-the-ui-has-no-build-step.md)

## Tests and observability

```bash
cd api
uv run pytest                 # 657, in-memory SQLite, no network
uv run ruff check . && uv run mypy .
```

The suite uses a locally generated RSA keypair, so token verification is
tested against the real code path — including an expired token, one minted for
a different audience, a different issuer, and an HS256 token forged with the
public key as the secret. `conftest.py` points `API_ENV_FILE` at a path that
does not exist, so a local `.env` cannot leak into a run.

Logs are structured JSON everywhere but a laptop, and every line carries a
request id — including library and uvicorn lines, because the metadata is
injected by a logging filter rather than passed by each caller. Request
telemetry goes to Application Insights, keylessly; LLM traces go to Langfuse on
a TracerProvider of its own, because sharing the global one would send every
HTTP and database span in the process to Langfuse as a billable observation and
every Langfuse span to App Insights, where none of them belong.
→ [ADR 0007](docs/adr/0007-langfuse-on-an-isolated-tracer-provider.md)

## What this project is actually a record of

It was written in full before any of it had ever been executed, and the lesson
it kept relearning is worth more than the feature list: **a green check at one
layer says nothing about the layer below it.**

- A green test suite against an in-process transport said nothing about HTTP.
  Every 401, 403, 404, 409, 413 and 429 the deployed API returned was a header
  with **no body at all**, because the error handler copied a stale
  `Content-Length`. The test client parsed those bodies happily for weeks.
- A green Terraform apply said nothing about the application. The first deploy
  reported five apps `Succeeded / Running` while the API served nothing,
  because the managed identity had no database user.
- A green `/health/ready` said nothing about the dependencies. Four of its five
  checks reported `ok` whenever a *client object* existed, so an identity with
  no data-plane role on Azure AI Search and a database one migration behind
  both sailed past it with a 200 while every ingestion failed.
  → [ADR 0008](docs/adr/0008-readiness-makes-real-calls-but-only-sql-gates-traffic.md)

Each is written up where it happened, in [`docs/progress.md`](docs/progress.md)
alongside the pull request that fixed it.
