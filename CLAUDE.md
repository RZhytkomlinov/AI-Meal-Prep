# AIB2B - working notes for Claude

AI meal-planning API. Python 3.11+, FastAPI, LangGraph, Azure. Portfolio
project aimed at junior/mid AI-engineer roles, so the code is meant to read
like production work, not a tutorial.

## Layout

```
api/                  FastAPI service (flat layout - api/ is the import root)
  config/             settings, logging, SQLAlchemy engine, Azure clients
  models/ cruds/      SQLAlchemy models and data access
  services/           business logic (SQL via cruds, Cosmos via cosmos_service)
  routers/            HTTP layer only - no business logic
  dependencies/       FastAPI DI wiring
  agent/              LangGraph graph, state, nodes and tools
  rags/               index schema, parsing, chunking, extraction,
                      ingestion queue, worker, retrieval, allergen taxonomy
  evals/              retrieval evaluation: corpus, gold questions, metrics
  mcp_client/         MCP client the agent uses
  mcp_servers/        three standalone MCP tool servers
  alembic/            migrations
  tests/              pytest; no Azure needed
simple_ui/            Vite + React + MSAL sign-in
terraform/            persistent/ and ephemeral/ layers; see its README
docs/                 architecture notes, Azure inventory, ADRs
```

## Commands

Run everything from `api/`.

```bash
uv sync                      # install, including the dev group
uv run uvicorn main:app --reload
uv run pytest                # whole suite, no Azure resources required
uv run pytest -m "not integration"
uv run ruff check --fix . && uv run ruff format .
uv run mypy .
uv run alembic upgrade head
uv run alembic revision --autogenerate -m "description"
uv run python -m rags.index_schema      # create/update the search index
uv run python -m rags.worker            # ingestion worker (own process)
uv run pre-commit install               # once per clone

# retrieval evaluation
uv run python -m evals.build_corpus                        # write the corpus files
uv run python -m evals.run_retrieval_eval --ingest         # index it
uv run python -m evals.run_retrieval_eval --modes keyword,vector,hybrid \
  --out evals/results.md
```

Local stack (API + MCP servers + SQL Server + Azurite) from the repo root:
`docker compose up -d`. The Cosmos emulator is behind a profile:
`docker compose up -d cosmos`.

## Conventions

- **Never commit `.env`.** `.gitignore` and a pre-commit hook both block it.
  Add new settings to `.env.example` instead, with a comment.
- **One settings object.** `config/settings.py` composes per-service groups.
  Read it through `get_settings()` or the `get_app_settings` dependency -
  never a module-level `settings = Settings()`.
- **No clients at import time.** Everything long-lived is built in
  `app_lifespan.py` and reached through a dependency. Import-time clients were
  the original sin here: they made tests need live Azure and leaked
  connections.
- **No ambient settings, and no cached clients.** A module-level
  `@lru_cache` over `get_settings()` is the same problem wearing a hat: it
  made the embedding client and the tagging model ambient, so a test could
  only dodge a live endpoint by monkeypatching a module global. `Embedder`
  and `MetadataExtractor` take their client and their settings as constructor
  arguments; `build_embedder` / `build_metadata_extractor` are called once
  from `app_lifespan.py` (or from a `__main__` entry point, which is that
  process's composition root). `get_settings()` belongs in those entry points
  and in the `get_app_settings` dependency - nowhere else.
- **Async SDKs only.** Use `azure.*.aio` clients. A synchronous Azure call in
  an `async def` blocks the whole event loop. Ruff's ASYNC rules are on.
- **Keyless first.** Prefer `DefaultAzureCredential` over keys and connection
  strings. Settings treat every key as optional; `uses_key` picks the path.
- **A library must be told its configuration, never left to find it.**
  `AZURE_OPENAI_*` sat in `.env.example` with no settings group behind it, and
  `langchain-openai` reads those names from the *process* environment - which
  `.env` never populates, since nothing here calls `load_dotenv`. The result
  was "Missing credentials" from a correctly filled `.env`, and no keyless
  path at all. `config/model_auth.py` now passes `azure_endpoint`,
  `api_version` and a token provider explicitly. Anything new that wraps an
  SDK goes the same way: read it from `Settings`, pass it as an argument.
- **Routers stay thin.** Validation and HTTP concerns only; logic goes in
  `services/`.
- **Identity is never a model-supplied argument.** An MCP tool must not take
  `user_id` from the LLM - it travels in a transport header. A model that can
  name a user id can read another user's data.
- **Hard constraints come from the database.** Allergies are loaded from SQL,
  never from a request body, and are enforced by deterministic code rather
  than by a prompt.
- Timestamps use `models.base.utcnow()`, which compiles per dialect, so the
  schema still builds on SQLite in tests.
- Tests must not touch the network. `tests/conftest.py` points
  `API_ENV_FILE` at a nonexistent path so a local `.env` cannot leak in.

## Infrastructure

- **Both layers are applied.** Everything lives in `rg-aib2bsaas`
  (West Europe) and the whole stack costs **nothing**. Regenerate `api/.env`
  with `terraform -chdir=terraform/<layer> output -raw env_file_fragment`;
  never hand-edit the endpoints.
- **Two Terraform layers, split by *potential* idle cost.**
  `terraform/persistent/` holds Blob, Cosmos, Azure SQL, the Azure OpenAI
  account and its deployments, Log Analytics, App Insights and every
  data-plane role assignment. `terraform/ephemeral/` holds Azure AI Search
  alone. On `search_sku = "free"` that layer costs nothing, so it is applied
  once and left up - the apply-before/destroy-after cycle only earns its keep
  on `basic`, which is what the semantic ranker requires.
- **Everything sits on a free allowance, and two of them are fragile.**
  Cosmos `free_tier_enabled` and the Azure SQL free offer are each one per
  subscription and settable **only at creation**. The SQL one cannot be
  expressed in azurerm 4.x at all - `azurerm_mssql_database` has no
  `use_free_limit` argument - so the SQL server and database are **adopted
  through `imports.tf`**, never recreated. Recreating them means paying.
- **Three resources are imported, not created**: the resource group, the SQL
  server + database, and the Azure OpenAI account + its deployments. The
  account is adopted because Cognitive Services soft-deletes on destroy and
  because re-creating it re-rolls an abuse guardrail (error `715-123420`)
  that already refused `gpt-4.1-mini` on this subscription.
- **`storage_account_type` on the SQL database must stay `Local`.**
  Terraform defaults it to `Geo`, which bills for geo-redundant backup
  storage. The first plan against the adopted database tried to flip it.
- **`resource_provider_registrations = "none"`** in both providers.
  Terraform otherwise tries to register ~30 unrelated resource providers on
  every plan; all nine this project needs are registered already.
- **`name_suffix` is a variable, never generated.** Globally-unique names need
  a suffix, but the ephemeral layer's state is discarded on every teardown, so
  a `random_string` would come back different and change `SEARCH_ENDPOINT`.
  The same value must appear in both layers' tfvars.
- **Search needs two roles, not one.** `Search Index Data Contributor` writes
  documents but cannot create an index, so `rags.index_schema` 403s with it
  alone. `Search Service Contributor` covers index management.
- A teardown destroys the index and its documents. Rebuild with
  `python -m rags.index_schema` then `--ingest`; `.env` does not change.

## Retrieval notes

- **Ingestion is asynchronous.** Upload stores the blob, writes a
  `recipe_document` row and enqueues a message; a worker parses, chunks, tags,
  embeds and indexes. Upload returns 202 and the client polls
  `GET /recipes/{id}`. Do not move this work back into the request.
- **Chunk by recipe, not by character count.** `rags/chunking.py` splits a
  file into recipes and each recipe into title / ingredients / method / notes,
  and prefixes every chunk with the recipe title. An ingredient list cut in
  half retrieves badly, and a title-less chunk embeds as anonymous pantry text.
- **Allergens are deterministic.** `rags/allergens.py` is the single source of
  truth, used at index time and (next phase) by the guard node. Never match an
  allergen with `in` on a raw string: that flags coconut as a tree nut and
  misses satay. Add new cases to the taxonomy and to `tests/test_allergens.py`.
- **Filters are access control.** `rags/filters.py` builds every OData filter,
  and every interpolated value goes through `escape_odata`. Scope comes from
  the authenticated user, never from a request body or a model.
- **Search results are collapsed per recipe.** The index holds several chunks
  per recipe, so the retriever over-fetches and keeps the best chunk per
  `document_id`.
- **There is no Azure Search indexer, data source or skillset.** `rags/` is a
  push pipeline: it parses, chunks, tags and embeds in-process, then calls
  `upload_documents`. The pull model cannot do recipe-aware chunking (its
  split skill counts characters) and would move allergen tagging into a
  skillset, so the guard would no longer be deterministic Python. Keep it.
- **The embedder and the extractor are injected**, into `RecipeIndexer`
  (`embedder=`, `extractor=`), `RecipeRetriever` (`embedder=`) and
  `IngestionWorker`. `MetadataExtractor(None, settings)` is the no-model
  state: deterministic allergen tags, no LLM call. A test uses
  `Embedder(FakeEmbeddings(...), settings)` and patches nothing.
- Semantic reranking needs the Basic tier or higher. It is off by default and
  the retriever falls back automatically if the service refuses it.

## Agent notes

- **The guard fails closed.** `route_after_evaluation` has exactly four
  outcomes: `pass`, `retry_generate`, `retry_swap`, `blocked`. There is no
  path from a rejected plan to a returned plan. If you add an outcome, add it
  to `test_there_is_no_path_from_the_guard_straight_to_a_grocery_list` too.
- **`blocked_node` clears the plan.** A client that ignores the status field
  must not be able to render an unsafe plan, so the payload carries a reason
  and no `week_plan`.
- **Hard constraints are read in the router, from SQL.** Never take allergies
  from a request body; a client must not be able to omit one.
- **The model never supplies identity.** MCP tools take no `user_id`
  argument - it arrives as the `X-User-Id` header, set when the API builds its
  client. `test_no_pantry_tool_accepts_a_user_id_argument` is the regression
  test; keep it passing. The servers must stay `stateless_http=True`, or a
  tool call can observe the first request's context in a session and get the
  wrong user.
- **Plans are typed.** `agent/models.py` is the contract. Ingredient
  extraction, allergen checking and grocery aggregation are data operations
  on it, not string handling.
- **The retriever travels in run config, not state.** State is checkpointed
  and a live search client is not serialisable.
- **Nodes take `(state, config)`** where they need the config; the graph is
  compiled by `build_graph(checkpointer, store)` so tests can use in-memory
  persistence.

## State of play

Phases 0 (foundation), 1 (retrieval) and 2 (agent correctness) are done.
Phases 3 (tracing, safety, evals) and 4 (deploy, IaC, CI) are not started.
`docs/implementation-plan.md` has the per-phase detail.

### The one thing to know first

**The suite now runs: 335 passed, `ruff check` and `ruff format` clean.** Up
to this point none of the code had ever been executed - all three phases were
written and checked statically only - so the first real run was the
highest-priority task. It found five things:

- Two dependency problems. `mcp` 2.0 moved `RequestContext` out of
  `mcp.shared.context` and dropped `mcp.server.fastmcp`, which broke both
  `langchain-mcp-adapters` and the three tool servers; `mcp` is now pinned to
  `>=1.24.0,<2.0.0`. Starlette's testclient annotates against the deprecated
  `anyio.abc.BlockingPortal` alias, which `filterwarnings = error` turned into
  a collection failure, so there is now a narrow `default:` filter for that
  one message.
- Three bugs. A negative allergen term only cleared its own word, so
  "buckwheat flour" was flagged as gluten by the bare "flour"; a negative now
  swallows the positive aliases that qualify it. `parse_text` tried `utf-8`
  before `utf-8-sig`, so a BOM survived into the first recipe title. And
  `get_current_user` validated the token in its own body, which meant FastAPI
  opened a database session for every unauthenticated request before
  rejecting it - token validation moved out into `get_token_claims`.

`mypy` is **not** clean: 50 errors, mostly in `tests/`, plus
`user_id_from(state)` being passed a `MealPlanState` where it wants a dict.
Only module resolution was ever verified. Worth a pass of its own.

### Known-uncertain spots, roughly by risk

1. `agent/persistence.py` - `langchain-azure-cosmosdb`'s `CosmosDBSaver`
   signature came from its docs. `AsyncCosmosDBStore`'s constructor could not
   be confirmed, so the code tries `from_conn_info`, then the plain
   constructor, then falls back to in-memory. Check the
   `Graph persistence: ...` line at startup to see which path was taken.
2. ~~`rags/index_schema.py`~~ - **resolved 2026-12-16.** The 12.x spelling
   (upper-case `SearchFieldDataType` members, `retrievable` rather than
   `hidden`) is correct; most documentation online still shows the 11.x
   spelling. `python -m rags.index_schema` was run against the live service
   and Azure stored all 21 fields verbatim, key `id`, `content_vector` at
   1536 dims and not retrievable, the `recipes-hnsw` algorithm, the
   `recipes-semantic` configuration and the `recipes-boost` scoring profile
   including its `FreshnessScoringFunction` - which mypy still flags as an
   overload error locally, so trust the service over the stubs here.
3. `agent/nodes/generate.py` - uses `create_agent(..., response_format=
   WeekPlan)` and reads a `structured_response` key. `extract_week_plan` is
   deliberately forgiving about the envelope for exactly this reason.
4. `mcp_servers/pantry_server/main.py` - reads headers through
   `ctx.request_context.request.headers`. This depends on
   `stateless_http=True`; do not remove it.
5. `filterwarnings = ["error::DeprecationWarning"]` in `pyproject.toml` is
   strict, and it already turned an anyio/pytest version clash into a
   session-killing error once. If the Azure SDKs or langchain emit
   deprecations on import, narrow the filter rather than deleting it.

### Beyond the phases

- **Azure is live and the corpus is indexed.** 23 documents / 107 chunks in
  `recipes-index` on `srch-aib2b-dev-saas1`, with the blobs written to
  `recipe-uploads` so `source_blob` resolves. Rebuild after a teardown with
  `python -m rags.index_schema` then `evals.run_retrieval_eval --ingest`.
- **The chat model is `gpt-4o`, not `gpt-4o-mini`.** Azure stopped accepting
  **new** deployments of `gpt-4o-mini` on 2026-03-31, which the model
  catalogue does not show - it still advertises an inference deprecation of
  2027-04-14. The cheaper alternatives are both unavailable here:
  `gpt-4.1-nano` has 0 quota in East US, and `gpt-4.1-mini` is refused on
  every SKU by abuse guardrail `715-123420`. Everything in the GPT-5 and
  o-series is cheaper still but **rejects a `temperature` argument**, which
  `agent/nodes/{generate,router,clarify}.py` and `rags/extraction.py` all
  pass. So `gpt-4o` is the cheapest model that both deploys and works.
- **Data-plane roles are not implied by Owner.** A subscription Owner can
  list and create search indexes but gets **403** on documents, and cannot
  read or write blobs at all. Terraform assigns them; if you grant one by
  hand, note that `az role assignment create` fails on this subscription with
  `MissingSubscription` whatever the arguments - use `az rest` against
  `Microsoft.Authorization/roleAssignments`.
- **If Azure calls fail at random, suspect IPv6 before anything else.** This
  network drops roughly half of all IPv6 TLS handshakes to
  `management.azure.com` - the connection opens and then dies between Client
  Hello and Server Hello, so Go's Happy Eyeballs never falls back and
  `terraform apply` cannot survive a refresh. It presents as
  `HTTP response was nil; connection may have been reset` on a different
  resource every run, and `-parallelism=1` does not help. Diagnose with
  `curl -4` versus `curl -6` against that host; a 6/6 against 3/6 split is
  the tell. Fix for the session, as administrator:
  `netsh interface ipv6 set prefixpolicy ::ffff:0:0/96 60 4` (restore with
  `35 4`).
- No CI. No tracing. No eval numbers recorded anywhere - `evals/` can now
  produce them against live infrastructure but has not been run.
- Four unmanaged Azure AI Foundry leftovers clutter `rg-aib2bsaas`:
  `rzhytkomlinov-3997-resource` and its `-logs`, `-appinsights` and Smart
  Detection rule. Created because browsing models in the portal demands a
  project, which a classic `kind: OpenAI` account cannot host. Safe to
  delete.
- `origin` points at the GitHub repo; nothing has been pushed yet.
- The MCP internal token is a shared secret, not a per-user credential, so the
  tool servers belong on the API's own network, never the open internet.
- `api/api.zip` is a stale pre-repo snapshot sitting in the working tree. It is
  gitignored; delete it when convenient.
