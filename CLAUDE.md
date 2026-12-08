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
- **Async SDKs only.** Use `azure.*.aio` clients. A synchronous Azure call in
  an `async def` blocks the whole event loop. Ruff's ASYNC rules are on.
- **Keyless first.** Prefer `DefaultAzureCredential` over keys and connection
  strings. Settings treat every key as optional; `uses_key` picks the path.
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
- Semantic reranking needs the Basic tier or higher. It is off by default and
  the retriever falls back automatically if the service refuses it.

## State of play

Phase 0 (foundation) and Phase 1 (retrieval) are done.

Known-wrong behaviour, deliberately left with failing tests that describe it
(`tests/test_agent_graph.py`, marked `xfail(strict=True)`):

1. The allergen guard **fails open** - after `LLM_MAX_PLAN_RETRIES` it returns
   `"pass"` and ships a plan it just rejected. It must fail closed.
2. Allergen matching is substring-based: `"nut"` matches coconut and nutmeg,
   and `"peanut"` misses satay. It needs a normalised taxonomy.

Other open items are marked `FIXME(phase-2)` in `agent/`. The grocery node
still reads a `_pending_ingredients` key that nothing populates, the plan is
unstructured LLM text rather than a validated model, and
`agent/checkpointer.py` is a hand-rolled Cosmos saver that should be replaced
by the one in `langchain-azure-ai`.

See `docs/implementation-plan.md` for the phase plan.
