# Implementation plan

Five phases from "imports crash" to "deployed, evaluated and on a resume".
Phase 0 is complete; everything below it is the queue.

## Phase 0 - Foundation (done)

- git repository, `.gitignore` that blocks `.env`/`logs`/`.venv`/`*.zip`,
  `.env.example`, pre-commit hook that refuses a staged `.env`.
- One `Settings` object composed of per-service groups. The old code had two
  competing settings classes and crashed at import because `Settings`
  required values absent from `.env`.
- `app_lifespan.py` builds the SQL engine and Azure clients once and closes
  them; everything is reached through FastAPI dependencies. Async
  (`azure.*.aio`) clients throughout.
- Keyless by default via `DefaultAzureCredential`; keys optional.
- Schema fixed: allergies 1:N with a foreign key and cascade (was
  `unique=True` on `user_id`, one allergy per user), preferences as rows,
  `created_at` a real `DATETIME` (was a stringified token `iat`), Pydantic v2
  schemas, nullable `tenant_id` reserved for the organisation model.
- Routers mounted and import-clean; `/health/live` and `/health/ready`.
- ruff + mypy + pytest configured; 40-odd tests that need no Azure.
- Dockerfile (with the ODBC driver), docker-compose with SQL Server, Azurite
  and the Cosmos emulator, `CLAUDE.md`, `docs/azure-resources.md`, first ADR.

## Phase 1 - Retrieval done properly (done)

- Index schema rewritten: `id` as the key (documents were being written with
  `recipe_id`, so every upload was rejected), `source_blob` and `document_id`
  filterable for server-side stale-chunk deletion, plus `title`, `cuisine`,
  `allergens`, `diet_tags`, `meal_types`, `section`, `chunk_index`,
  `prep_minutes`, a semantic configuration and a scoring profile that boosts
  title matches and recent uploads.
- Parsing per format (`rags/parsers.py`): PDF via pypdf, DOCX via python-docx
  including table cells, HTML, markdown and text, chosen by magic bytes rather
  than the client's declared type. The previous code decoded every file as
  UTF-8, so a PDF became binary noise that was then embedded. Scanned PDFs are
  reported as needing OCR instead of indexed empty. Azure AI Document
  Intelligence is the documented upgrade path.
- Recipe-aware chunking (`rags/chunking.py`): a file splits into recipes, each
  recipe into title/ingredients/method/notes, the ingredient list is kept whole
  and every chunk is prefixed with the recipe title.
- Allergen taxonomy (`rags/allergens.py`): word-boundary matching with negative
  terms and "free-from" handling. Shared with the Phase 2 guard node.
- Metadata extraction (`rags/extraction.py`): deterministic allergens unioned
  with LLM-inferred cuisine, diet tags and meal types, with invented facet
  values discarded and a model failure degrading to the deterministic tags.
- Async ingestion: Blob -> Storage Queue -> worker, with a `recipe_document`
  row for status. Permanent failures (unsupported type, scanned PDF) are not
  retried; transient ones are, up to `INGEST_MAX_ATTEMPTS`. An in-process
  queue backend exists for local development.
- Batched embeddings with exponential backoff and jitter, and a dimension
  check that fails with a readable message rather than an opaque Search error.
- Retrieval: hybrid plus optional semantic reranking with automatic fallback,
  security-trimmed filters, facets, allergen exclusion, and collapsing to one
  hit per recipe with citations.
- Endpoints: upload (202), list, status, retry, delete (chunks + blob + row),
  search with filters and facets, public browse.
- `search_recipes` exposed as a LangChain tool bound to one user, so the model
  chooses the query but never the identity or the allergen filter. Wiring it
  into the graph is Phase 2.
- Evaluation harness: 23-recipe committed corpus, 40 gold questions, 10
  allergen-filter cases, and hit@1/recall@k/MRR/nDCG@k across keyword, vector,
  hybrid and semantic modes. Exits non-zero on an allergen leak.

## Phase 2 - Agent correctness (~2 weeks)

- Pydantic models for `Ingredient`, `Meal`, `DayPlan`, `WeekPlan`,
  `GroceryItem`; structured output instead of parsing free text.
- New deterministic `extract_ingredients` node; aggregate quantities, subtract
  pantry. Fixes the grocery node reading a `_pending_ingredients` key that
  nothing populates.
- Allergen guard: normalise ingredients, map through a taxonomy
  (peanut → satay, groundnut, peanut butter), optional LLM second opinion,
  and **fail closed** after the retry limit. Makes the two `xfail` tests pass.
- Route retries back to the node that produced the plan; the "edited" review
  path saves the user's edits instead of regenerating over them; `clarify`
  asks a question instead of ending silently.
- MCP: per-server tool loading (done), identity injected server-side from the
  transport header, async Cosmos client, real auth between API and servers.
- Durable checkpointer from `langchain-azure-ai`, replacing the hand-rolled
  `agent/checkpointer.py`, plus a LangGraph Store for learned preferences.
- SSE streaming endpoint over `graph.astream` so the UI shows node progress.
- Node unit tests with a fake chat model; graph routing tests; property tests
  on the guard.

## Phase 3 - Foundry: quality, safety, observability (~1.5 weeks)

- Chat and embedding deployments in a Foundry project, keyless.
- Tracing with `langchain-azure-ai`'s `AzureAIOpenTelemetryTracer` into
  Application Insights, visible in Foundry's Traces view; token and cost per
  run; correlated with request ids.
- Content Safety / Prompt Shields on user input **and on retrieved recipe
  chunks** - an uploaded recipe is untrusted text reaching the model, which
  is indirect prompt injection.
- Offline evals with `azure-ai-evaluation`: groundedness, relevance, and
  custom evaluators for allergen-violation rate (must be zero), constraint
  adherence, JSON validity, cost and latency. Golden dataset in the repo, run
  in CI as a gate.
- Prompts versioned as files under `prompts/` and loaded by name.

## Phase 4 - Ship it (~1-1.5 weeks)

- Azure Container Apps for the API, the three MCP servers and the ingestion
  worker; Static Web Apps for the UI.
- Bicep or Terraform for every resource and role assignment.
- GitHub Actions: lint → types → tests → eval gate → build → deploy, using an
  OIDC federated credential so no secrets are stored.
- Per-user rate limiting, upload size limits, structured JSON logs.

## Phase 5 - Resume polish (~3-4 days)

- README with an architecture diagram, a demo GIF, evaluation results and cost
  per plan; ADRs for each real decision; a short demo video; a live URL behind
  Entra sign-in.

## Open decision

The project is named "B2B SaaS" but the domain is consumer meal planning. The
cheapest way to make it genuinely B2B is multi-tenancy: a tenant is an
organisation (a dietitian clinic, a corporate wellness programme), recipe
corpora are shared within it, and `tenant_id` flows into SQL rows, Cosmos
partition keys and AI Search security filters. Roughly a week on top of the
phases above. The nullable `tenant_id` column added in Phase 0 means the
decision stays cheap until Phase 1 fixes the index schema - after that it
costs a reindex.
