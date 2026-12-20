# Implementation plan

Five phases from "imports crash" to "deployed, evaluated and on a resume".
Phases 0 to 2 are complete. Phase 4 is about half done - both Terraform layers
are applied and CI runs - and Phase 3 has barely started, so the two have
interleaved rather than running in order. Each bullet below says where it
stands; `CLAUDE.md` carries the operational detail.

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

## Phase 2 - Agent correctness (done)

- `agent/models.py`: typed `Ingredient`, `Meal`, `DayPlan`, `WeekPlan`,
  `GroceryItem`, `GroceryList`. The generator is asked for a `WeekPlan` as
  structured output and the result is validated, instead of the guard calling
  `json.loads` on whatever text came back.
- **The guard fails closed.** `route_after_evaluation` returns `blocked`
  rather than `pass` once the retry budget is exhausted, and `blocked_node`
  clears the rejected plan from the response so a client that ignores the
  status field cannot render it. The guard uses `rags.allergens`, so substring
  matching is gone.
- Guard feedback names the offending ingredient lines, so a retry has
  something specific to act on.
- New deterministic `extract_ingredients` node: aggregates quantities across
  the week, keeps mismatched units separate, and subtracts pantry stock with
  one-directional matching - a more specific pantry entry covers a generic
  ingredient, never the reverse. Fixes the grocery node reading a
  `_pending_ingredients` key that nothing wrote.
- Retries return to the node that produced the plan via `origin_node`, so a
  failed single-meal swap no longer regenerates the whole week.
- `clarify` asks one question through `interrupt()` and resumes with the
  answer folded into the request, capped at two rounds. It used to go straight
  to `END` and return nothing at all.
- An edited grocery list is saved as the user left it and the total
  recomputed. The "edited" branch used to loop back into
  `build_grocery_list`, which rebuilt the list and discarded the edits.
- MCP identity comes from the `X-User-Id` transport header plus an
  `X-Internal-Token` shared secret compared with `hmac.compare_digest`. No
  tool takes `user_id` any more, so the model cannot choose whose pantry it
  reads.
- `agent/persistence.py` replaces the hand-rolled Cosmos saver with
  `langchain-azure-cosmosdb`'s `CosmosDBSaver`, plus `AsyncCosmosDBStore` for
  preferences learned across runs. Both degrade to in-memory with a warning.
- `POST /agent/stream`: SSE over
  `graph.astream(stream_mode=["updates", "messages"])`, emitting node progress
  and model tokens.
- Tests: typed models and aggregation, the guard, every routing decision, the
  review path with `interrupt()` stubbed, ingredient extraction and pantry
  matching, and MCP identity on both the client and the server side.

## Phase 3 - quality, safety, observability (~1.5 weeks, barely started)

- ~~Chat and embedding deployments, keyless.~~ **Done**, though not in a
  Foundry project: they are on a classic `kind: OpenAI` account, which cannot
  host one. `DefaultAzureCredential` throughout, no keys anywhere.
- **Tracing. Not started, and the choice of tool is still open.** This plan
  said `langchain-azure-ai`'s `AzureAIOpenTelemetryTracer` into Application
  Insights, visible in Foundry's Traces view. A later decision reversed that
  in favour of **Langfuse**, because the role this project is aimed at names
  Langfuse specifically and it is vendor-neutral and self-hostable. Cost does
  not decide it: Langfuse Cloud is free on Hobby and $29/month on Core, while
  self-hosting needs six services (web, worker, Postgres, Redis, a mandatory
  ClickHouse, blob storage) at ~$737/month on Container Apps; App Insights is
  already provisioned and free under 5 GB/month. Both is possible - Langfuse
  speaks OTel - so the realistic shape is traces to Langfuse and request
  telemetry to App Insights. Either way: token and cost per run, correlated
  with request ids, which is why this is done together with structured JSON
  logs from Phase 4 rather than after them.
- Content Safety / Prompt Shields on user input **and on retrieved recipe
  chunks** - an uploaded recipe is untrusted text reaching the model, which
  is indirect prompt injection. Partly pre-empted: `search_recipes` no longer
  lets the model widen its own scope to other users' public uploads, so the
  cross-user path is shut (PR #4). What remains is the classifier, and the
  structural half - rendering retrieved chunks in a delimited data block
  rather than inline in the prompt.
- Offline evals with `azure-ai-evaluation`: groundedness, relevance, and
  custom evaluators for allergen-violation rate (must be zero), constraint
  adherence, JSON validity, cost and latency. Not started. The *retrieval*
  harness is separate, is finished and has been run - `api/evals/results.md`.
  Both need the `search/` layer up, which is why the gate runs on a schedule
  rather than on every push.
- Prompts versioned as files under `prompts/` and loaded by name. Not started;
  they are still literals in `agent/nodes/generate.py` and `evaluate.py`.

## Phase 4 - Ship it (~1-1.5 weeks, about half done)

- Azure Container Apps for the API, the three MCP servers and the ingestion
  worker; Static Web Apps for the UI. **Not started.** These get a third
  Terraform layer, `app/`, so the deployment can be destroyed without
  `-target` going near the adopted SQL database. One consumption-only
  environment holds all five apps - the fee people associate with a Container
  Apps environment is the Dedicated workload-profile one - and the MCP servers
  take internal ingress only, because their token is a shared secret.
- ~~Bicep or Terraform for every resource and role assignment.~~ **Done.**
  Two layers, `terraform/platform/` and `terraform/search/`, both applied;
  `terraform/README.md` explains why they are separate and what belongs in
  `app/`.
- GitHub Actions. **Half done:** `.github/workflows/ci.yml` runs lint, types
  and tests on every push to `main` and every pull request, in three parallel
  jobs, with no Azure and no secrets. Still to add: build, the eval gate and
  deploy, with an OIDC federated credential so nothing is stored. Deploy goes
  on `workflow_dispatch`, not on push - nothing is meant to stay deployed, so
  a push-triggered deploy would sit red against a torn-down environment.
- Per-user rate limiting (not started; it has to key on the Entra `oid`, not
  the IP). ~~Structured JSON logs~~ **done**: `observability/logger.py` emits one
  JSON object per line off a laptop, every line carries a request id from a
  `ContextVar`, and `observability/telemetry.py` exports logs, traces and metrics to
  the Application Insights resource Terraform had been creating for a
  connection string nothing read. Uvicorn's access log is included, since it
  is most of the lines. The ingestion worker correlates on the document id
  instead, there being no request to inherit one from. ~~Upload size limits~~ already shipped in Phase 1:
  `ingestion.max_upload_bytes`, enforced in `recipe_service.py`.

## Phase 5 - Resume polish (~3-4 days)

- README with an architecture diagram, a demo GIF, evaluation results and cost
  per plan; ADRs for each real decision; a short demo video.
- **No permanently live URL**, deliberately, reversing what this line used to
  say. On the cheapest building blocks a cold start through a scale-to-zero
  Container App in front of an auto-pausing serverless database demos worse
  than a recording does, and an idle deployment bills for nothing anyone sees.
  The evidence is the repository, a green deploy run in the public Actions
  history, and the video - recorded while the stack is up, before teardown.

## Open decision

The project is named "B2B SaaS" but the domain is consumer meal planning. The
cheapest way to make it genuinely B2B is multi-tenancy: a tenant is an
organisation (a dietitian clinic, a corporate wellness programme), recipe
corpora are shared within it, and `tenant_id` flows into SQL rows, Cosmos
partition keys and AI Search security filters. Roughly a week on top of the
phases above. The nullable `tenant_id` column added in Phase 0 means the
decision stays cheap until Phase 1 fixes the index schema - after that it
costs a reindex.
