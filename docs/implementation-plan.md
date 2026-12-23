# Implementation plan

Seven phases from "imports crash" to "deployed, evaluated and on a resume" -
numbered 0 to 6, of which 0 to 5 are the engineering work. "All six phases are
complete", which the README and `CLAUDE.md` both say, means those six; Phase 6
is the write-up and is counted separately, which is why it can be open while
they are closed.
Phases 0 to 2, 4 and 5 are complete - all three Terraform layers are applied,
the deployment has been stood up by its own pipeline and then *used*, CI runs,
the logs are structured, requests are rate-limited per user, and a photo of a
recipe is read by the deployed worker and retrievable with its allergens.
**Phase 3 closed on 2026-12-22** with versioned prompts and the offline agent
eval, so all six engineering phases are complete. The reasoning that outgrew these bullets
now lives in `docs/adr/` - ten records, two of which supersede decisions taken
here (tracing, and how the agent eval works). They interleaved rather than running in
order. Each bullet below says where it stands; `CLAUDE.md`
carries the operational detail, and `docs/progress.md` is the pull-request by
pull-request record a cold session should read first.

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

## Phase 3 - quality, safety, observability (done 2026-12-22)

- ~~Chat and embedding deployments, keyless.~~ **Done**, though not in a
  Foundry project: they are on a classic `kind: OpenAI` account, which cannot
  host one. `DefaultAzureCredential` throughout, no keys anywhere.
- **Tracing. Langfuse, wired 2026-12-21; decided.** The client, settings,
  callback hook, tests and a verified smoke trace are in. What is left is
  grouping an interrupted run with its resume into one trace, propagating
  context across the MCP hop, and giving the deployed app the secret.
  `CLAUDE.md` carries the reason the TracerProvider is isolated, which is the
  part worth reading. The original plan said this instead: this plan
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
- ~~Content Safety / Prompt Shields on user input **and on retrieved recipe
  chunks**~~ **done 2026-12-22** (#19). The framing this bullet always
  carried - an uploaded recipe is untrusted text reaching the model, which is
  indirect prompt injection - turned out to be the right one, and building it
  settled three things the plan did not anticipate.

  First, the two halves are genuinely different checks, not one feature:
  moderation scores abuse, Prompt Shields detects an attempt to override
  instructions, and a polite, well-spelled injection scores zero on all four
  moderation categories. Both run on user input for that reason.

  Second, **Prompt Shields has no method in `azure-ai-contentsafety` 1.0.0**.
  It arrived in the REST API at api-version `2024-09-01` and the generated
  client stops at `analyze_text`, `analyze_image` and blocklists - so it is
  called through the client's own `send_request`, which keeps the credential,
  retries and user-agent, against a hand-built request whose path and body are
  this repository's code and are tested as such.

  Third, a flagged retrieved chunk is **dropped, not raised**. A retrieval short
  one recipe is a worse answer; one that fails outright is no answer; and the
  guard that actually keeps a plan safe is the deterministic allergen check,
  which is unaffected either way. By the same reasoning the retrieval path is
  the one surface that fails *open* when the service is unreachable, while a
  request fails with 503 and an ingestion retries.

  The cross-user path this bullet called "partly pre-empted" is still shut by
  PR #4, and that matters less than it looked: a user's own uploads reach their
  own model context too, and a file downloaded from a forum is not meaningfully
  "their own" text.

  Still outstanding, and deliberately so: the *structural* half - rendering
  retrieved chunks in a delimited data block rather than inline in the prompt.
  That is a prompt change, and prompts are the next item.
- ~~Offline evals with `azure-ai-evaluation`: groundedness, relevance, and
  custom evaluators for allergen-violation rate (must be zero), constraint
  adherence, JSON validity, cost and latency.~~ **Done 2026-12-22** (#22), and
  built differently from what this bullet described. Two of its assumptions
  were wrong.

  It assumed the eval would need the live model and therefore the `search/`
  layer and a schedule. It does not, because **the model is the adversary
  here, not the subject**. "A plan containing an allergen never reaches the
  user" is a claim about the graph - the guard, the routing, the retry budget -
  and a real model cannot be asked to return a satay dinner for somebody
  allergic to peanuts on demand, which is the only case the guard exists for.
  So the scenarios script the model and the harness runs the real compiled
  graph against the plans a model *could* return. That costs nothing, takes a
  second, needs no Azure and no credential, and therefore **gates every push**
  rather than running on a schedule - which is the opposite of what this plan
  expected and a strictly better outcome.

  It also assumed `azure-ai-evaluation`. Groundedness and relevance are
  model-graded metrics and the thing being measured here is deterministic, so
  the dependency would have bought a judge nobody needs and a bill. The
  headline metric is computed with `rags.allergens` - the same taxonomy the
  guard uses, which is a circularity worth naming: it measures that the graph
  enforces what the taxonomy knows, not that the taxonomy is right. That is
  `tests/test_allergens.py`'s job, and the two lookalike scenarios (coconut
  against tree nut, buckwheat against gluten) are what stop a taxonomy that
  blocks everything from scoring perfectly.

  What it is scored through is the third decision: `routers/agent._to_response`,
  the router's own response mapping, rather than graph state. The question is
  what reached the user, and a guard that rejects a plan and then returns it
  anyway passes every assertion written one level further in.

  The *retrieval* harness remains separate and does need the `search/` layer -
  `api/evals/results.md`.
- ~~Prompts versioned as files under `prompts/` and loaded by name.~~
  **Done 2026-12-22** (#22), as a registry rather than files: a `Prompt` with
  a name, a version and its template, read at the import root so
  `rags/extraction.py` can use it without `rags` importing `agent`. Files were
  the plan, and reading them inside the container would have reintroduced the
  working-directory dependency that `models/schema_version.py` exists to
  avoid. The version is a date and a counter rather than a hash, because a
  hash changes when a typo is fixed and cannot be referred to in a sentence;
  a digest held beside it in the suite is what makes an unversioned edit fail.
  The versions ride on every Langfuse trace and print in the eval report,
  which is the whole point - a score is only useful if you can say what
  produced it.

## Phase 4 - Ship it (done 2026-12-22)

- Azure Container Apps for the API, the three MCP servers and the ingestion
  worker; Static Web Apps for the UI. **Done 2026-12-21.** These get a third
  Terraform layer, `app/`, so the deployment can be destroyed without
  `-target` going near the adopted SQL database. One consumption-only
  environment holds all five apps - the fee people associate with a Container
  Apps environment is the Dedicated workload-profile one - and the MCP servers
  take internal ingress only, because their token is a shared secret.
- ~~Bicep or Terraform for every resource and role assignment.~~ **Done.**
  Two layers, `terraform/platform/` and `terraform/search/`, both applied;
  `terraform/README.md` explains why they are separate and what belongs in
  `app/`.
- ~~Remote state.~~ **Done 2026-12-20.** All three layers keep their state in
  the `tfstate` container on the platform layer's storage account, keyless
  through `use_azuread_auth`, one key each. This was on nobody's list and
  turned out to be the thing blocking the deploy job: a workflow cannot read
  a state file on somebody's laptop. It also ends the single-copy problem -
  losing local state meant re-importing three adopted resources by hand,
  including a free-tier SQL offer that is settable only at creation - and
  gives applies a blob lease, which matters with several git worktrees open.
- Container Apps and Static Web Apps. **Applied 2026-12-21**, by the deploy
  workflow rather than a laptop - the better evidence, and free of the IPv6
  problem. `terraform/app/` holds the registry, a consumption-only Container
  Apps environment, five apps from one image and the UI's Static Web App. The
  API is external and scales to zero, the three MCP servers are internal-only
  because their token is a shared secret, and the worker holds one replica.
  All nine resources now exist and all five apps run.

  **Three things the apply did not and could not do**, none of which the green
  run revealed - they were found by probing the result:

  1. `Microsoft.App` was never registered on this subscription, because
     Container Apps had never been deployed, and
     `resource_provider_registrations = "none"` means Terraform registers
     nothing. The first apply died halfway, after creating the registry.
  2. The managed identity had no database user, so the API authenticated to
     Entra and was then refused by SQL. `/health/live` stayed at 200 and
     nothing crash-looped, but readiness failed, the replica never joined the
     load balancer, and every external request hung. The grant is a data-plane
     operation Terraform cannot perform - the same class as the SPA redirect
     URI.
  3. The adopted database was three migrations behind, holding a pre-Phase-0
     schema, because nothing deploys migrations. `/health/ready` issues
     `SELECT 1`, so it reported `sql: ok` against a schema the app could not
     use.

  All three are fixed and written up in `CLAUDE.md`. The deployment now
  answers `{"ready": true}` on all five checks and 401s an unauthenticated
  request. Still to do: the Static Web App's origin must be registered by hand
  as a SPA redirect URI. The UI itself no longer has to be built - since #20 it
  is static files, and the deploy workflow writes its `config.js` from a
  Terraform output and uploads the folder - but it has never been uploaded.
- GitHub Actions. **Half done:** `.github/workflows/ci.yml` runs lint, types
  and tests on every push to `main` and every pull request, in three parallel
  jobs, with no Azure and no secrets. `.github/workflows/deploy.yml` is now
  written: `workflow_dispatch` with a plan/apply/destroy choice, not on push -
  nothing is meant to stay deployed, so a push-triggered deploy would sit red
  against a torn-down environment. It authenticates by OIDC against the
  user-assigned identity `platform/` creates, so nothing long-lived is stored;
  the three `AZURE_*` values are variables rather than secrets, and
  `MCP_INTERNAL_TOKEN` is the only real secret. The role question is answered
  by making it a choice: `deploy_can_assign_roles` grants `Role Based Access
  Control Administrator` on the resource group so the app layer can create its
  own AcrPull assignment, and setting it false pairs with `manage_acr_pull =
  false` and that one assignment made by hand.

  **Proven, not just written** (2026-12-21): a plan-only dispatch ran green -
  OIDC login against the managed identity, the blob backend configured
  keylessly, both remote states read and nine resources planned - and the
  apply that followed created all nine. The subject
  needed correcting first: GitHub sends an immutable, id-bearing subject by
  default, and a credential written against the documented
  `repo:<owner>/<name>` form fails only at run time, with AADSTS700213.

  The ordering is the part that was not obvious. The deploy identity lives in
  the layer it would have to apply, and `app/` cannot plan at all until
  `platform/` is applied - nine of the seventeen platform outputs it reads are
  absent from the applied state, and a missing output is a hard error, not a
  null. So `platform/` is applied once by a person, and everything after it is
  the pipeline's. Still to add: build as a push-triggered job, and the eval
  gate, which belongs on a schedule because the `search/` layer bills by the
  hour on the tier the semantic ranker needs.
- ~~Per-user rate limiting~~ **done 2026-12-22** (#18), and the "key on the
  Entra `oid`, not the IP" this bullet always carried turned out to be two
  decisions rather than one. The obvious half is that an IP is a corporate NAT
  at one end and a phone changing cells at the other. The half worth writing
  down is why not `sub`: it is *pairwise*, assigned per application, so the
  same person signing in through a second client presents a different one and
  would be handed a second allowance - a limit that a sufficiently curious user
  can double by changing clients. It is enforced as a FastAPI dependency and
  not as middleware, because middleware runs before anything is resolved and
  therefore before the token is validated, leaving only a forgeable claim to
  key on. Two policies: a general allowance per authenticated router, and a
  narrower one on the routes that spend money per call - an agent run and an
  upload. The counters live in the process, which at two replicas means a
  ceiling of 2x; the alternative is Redis on the request path, which is a real
  bill to protect against a hazard a demo API does not have. ~~Structured JSON logs~~ **done**: `observability/logger.py` emits one
  JSON object per line off a laptop, every line carries a request id from a
  `ContextVar`, and `observability/telemetry.py` exports logs, traces and metrics to
  the Application Insights resource Terraform had been creating for a
  connection string nothing read. Uvicorn's access log is included, since it
  is most of the lines. The ingestion worker correlates on the document id
  instead, there being no request to inherit one from. ~~Upload size limits~~ already shipped in Phase 1:
  `ingestion.max_upload_bytes`, enforced in `recipe_service.py`.

## Phase 5 - Photo and scanned-PDF upload, with OCR (done 2026-12-22)

"Take a photo of a recipe" is the upload a phone user actually reaches for, and
nothing here supported it. The pipeline accepted PDF, DOCX, HTML, Markdown and
text, but every one of those paths assumes a text layer; a photo of a cookbook
page and a scanned PDF both have none, so they were refused at upload or
indexed as an empty document. Azure Document Intelligence's `prebuilt-read`
closes that, and it is **built as described below and finished**. The code
landed on 2026-12-22 (#17), the browser-side downscale came with the UI (#20),
and the F0 account was applied the same day - after which the **deployed**
worker read a photographed recipe at 0.993 mean confidence, tagged it
`egg, gluten, milk, tree nut`, indexed it and served it back from a search.
`docs/progress.md` has the run.

One thing the plan did not say and the build settled. The signal that a file
needs OCR is an exception, `NeedsOcr`, raised by the pure parser and caught at
exactly one point in `rags/indexer.py`. That keeps `rags/parsers.py` free of
both the network and a settings object, and it means the fallback for a PDF
with a *thin* text layer - a page number, a running header - can carry that
text upwards, so a deployment with no OCR indexes the little it has rather than
discarding it. The threshold, 50 characters a page, is the caller's to set.

### Where it goes

Called from the **worker**, never from the request - the same rule as the rest
of ingestion.

- `rags/parsers.py` stays synchronous and network-free, because it is pure and
  the test suite depends on that. So `sniff_extension` only learns to
  recognise images - JPEG `FF D8 FF`, PNG `89 50 4E 47`, TIFF `II*\0` and
  `MM\0*`, WebP `RIFF....WEBP`, HEIC/HEIF `ftyp(heic|heix|mif1)` at offset 4 -
  and maps them to a parser that raises "this one needs OCR". It does not make
  the call. Two details the build added: the RIFF prefix is checked as well as
  the `WEBP` tag, four bytes at offset 8 being something any file may hold; and
  a file *named* as an image whose bytes are not one is refused rather than
  sent to OCR, because a page of the monthly allowance is worth more than the
  benefit of the doubt. The reverse - an HEIC shared under a `.jpg` name, which
  iOS does constantly - is accepted on its bytes, both routes ending at OCR
  anyway.
- `rags/ocr.py` holds `DocumentOcr`: async, `azure-ai-documentintelligence`,
  `begin_analyze_document("prebuilt-read", ...)`, returning text plus
  per-page confidence. Built in `ExternalServices.create(settings,
  only={"ocr", ...})` and reached through a dependency, keyless like
  everything else.
- The worker branches on the sniffed type and hands the text back to the
  existing path - chunking, deterministic allergen tagging, LLM metadata
  extraction, embedding, indexing. OCR'd text is text; nothing downstream
  changes, which is the point.
- `recipe_document` gains `ocr_pages` and `ocr_confidence` (one migration) and
  a `status` of `ocr`, so `GET /recipes/{id}` can say "reading your photo"
  instead of sitting on `processing` for twenty seconds.
- Terraform `platform/` gains one `azurerm_cognitive_account`,
  `kind = "FormRecognizer"`, `sku_name = var.document_intelligence_sku`
  defaulting to `F0`, with `custom_subdomain_name` set - **keyless Entra auth
  needs a custom subdomain; the regional endpoint accepts keys only** - plus a
  `Cognitive Services User` role assignment.

### The cheapest version, by how much each lever saves

1. **Do not OCR what already has text.** Most "PDF of a recipe" is
   born-digital. `parse_pdf` runs first and OCR is the fallback, entered only
   when the text layer yields under ~50 characters a page. Free to build, and
   it removes most of the bill.
2. **Stay on F0 while this is a portfolio.** Free, about 500 pages a month.
   Two of its limits have to live in the code rather than in a comment: F0
   returns **only the first two pages** of any request, and caps a file at
   **4 MB** against S0's 500 MB. So the page cap is a setting the worker
   checks, and a 30-page PDF fails its row with a readable reason instead of
   being silently truncated to two pages.
3. ~~**Downscale in the browser.**~~ **Done 2026-12-22** (#20), and it was
   about one function, as predicted - `downscaleImage` in `simple_ui/app.js`,
   2048px on the long edge at JPEG q0.85. Two things the plan did not say. It
   only touches what a canvas can *decode*: re-encoding a PDF as an image
   would throw away its text layer and start costing OCR pages for a file that
   needed none, and a HEIC the browser cannot decode is sent unchanged and may
   still be refused - honest, rather than silently corrupted. And it returns
   the original when re-encoding made the file *bigger*, which happens with an
   already-optimised image.
4. **Persist the OCR text before anything that can fail after it.** The worker
   already retries on `dequeue_count`, and as written every retry would
   re-bill the OCR. Writing the text back to blob as
   `ocr-cache/<sha256-of-content>.txt` makes a retry free, and a re-upload of
   the same photo free as well. Blob storage is about $0.018 per GB-month
   against $1.50 per 1,000 pages; the cache pays for itself on the first
   retry.
5. **One service, not two.** Azure Vision 4.0's Read is the same $1.50 per
   1,000 at the first tier and does not accept PDFs, so a second resource
   would buy nothing but another endpoint, another role assignment and another
   code path.

### What it costs

- Born-digital uploads: **$0** - they never reach the OCR call.
- F0: the first ~500 pages a month free.
- S0 `prebuilt-read`: **$1.50 per 1,000 pages** to 1M a month, $0.60 after
  (West Europe, list, from the retail prices API).
- **Nothing standing.** A Cognitive Services account with no calls bills
  nothing, so unlike Azure AI Search this one can be left applied between
  demos.

At this project's volume - 23 recipes, an eval corpus and a demo video - the
answer is $0, and it stays $0 at any volume a reviewer will generate.

### Considered and rejected

- **gpt-4o vision**, which would need no new resource at all, being already
  deployed. About 1,300 input and 600 output tokens for a recipe photo is
  roughly **$0.009 a photo - six times `prebuilt-read`** - and it is
  generative where this has to be literal. The allergen guard is only as good
  as the ingredient line it reads, and a model that half-sees "peanut oil" can
  return a clean, plausible line that was never on the page; `prebuilt-read`
  returns a confidence number per line instead. Cost and safety agree for
  once.
- **Tesseract inside the worker image.** Free of licence, paid for in
  vCPU-seconds, ~100 MB of image, and weakest exactly where this feature
  lives: an angled phone photo of a curved cookbook page.
- **`prebuilt-layout` or a custom model**, at $10 and $30 per 1,000 pages. A
  recipe is not a form, and `rags/chunking.py` already finds a title, an
  ingredient list and a method in plain text.

### Two notes for whoever builds it

- The 500-pages-a-month figure comes from Microsoft's Q&A rather than the
  service-limits page; the two-page cap and the 4 MB file limit are official.
  Treat the quota as approximate and watch the account's usage metric.
- Phase 3's Content Safety work covers this too. OCR'd text is still
  untrusted text from an upload heading for the model, so a photo is the same
  indirect-injection surface as an uploaded `.txt` - no better, no worse.

## Phase 6 - Resume polish (mostly done 2026-12-23; the recording is left)

- README with an architecture diagram, a demo GIF, evaluation results and cost
  per plan; ADRs for each real decision; a short demo video. **The README and
  the ADRs landed in #23** - ten records, two of which supersede decisions
  taken in this document. The evaluation numbers are in `api/evals/results.md`
  and quoted in the README. What is left is the recording, and the interactive
  sign-in it would open with: both need a person at a browser, which is why
  this phase cannot close itself.
- **No permanently live URL**, deliberately, reversing what this line used to
  say. On the cheapest building blocks a cold start through a scale-to-zero
  Container App in front of an auto-pausing serverless database demos worse
  than a recording does, and an idle deployment bills for nothing anyone sees.
  The evidence is the repository, a green deploy run in the public Actions
  history, and the video - recorded while the stack is up, before teardown.

## After the phases

Nothing below changes a phase, but it is worth recording where the work has gone
since they closed. #24 made the three documents true again. #25 read the routers
and services three times over and fixed eleven defects, four of which the
deployed UI would have hit in its first ten minutes - including a `PUT
/users/me/allergies` that answered 500 whenever the new list shared a label with
the old one, which is the project's central safety feature failing on its most
ordinary edit. `docs/progress.md` has the three passes and what each was looking
for.

## Open decision

The project is named "B2B SaaS" but the domain is consumer meal planning. The
cheapest way to make it genuinely B2B is multi-tenancy: a tenant is an
organisation (a dietitian clinic, a corporate wellness programme), recipe
corpora are shared within it, and `tenant_id` flows into SQL rows, Cosmos
partition keys and AI Search security filters. Roughly a week on top of the
phases above. The nullable `tenant_id` column added in Phase 0 means the
decision stays cheap until Phase 1 fixes the index schema - after that it
costs a reindex.
