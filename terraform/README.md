# Infrastructure

Two root configurations, split by what it costs to leave something running.

```
persistent/   applied once and left alone
ephemeral/    applied and destroyed around a test session
```

Nothing is shared through modules. Every resource here appears exactly once,
and a module per resource would be indirection without reuse.

## Why the split

Only one service here *can* carry a fixed hourly charge. As configured,
nothing does - the whole stack sits on free allowances:

| Service | Billing | Idle cost as configured |
|---|---|---|
| **Azure AI Search** | per replica-hour above `free` | **none on `free`; real on `basic`+** |
| Azure OpenAI | per token | none |
| Cosmos DB | 1000 RU/s provisioned, `free_tier_enabled` | none - inside the free grant |
| Azure SQL | serverless, auto-pauses, free offer | none |
| Blob, Log Analytics, App Insights | per GB | pennies; free under 5 GB/month |

Two of those are one-per-subscription benefits that can only be set when the
resource is created: Cosmos `free_tier_enabled` and the Azure SQL free offer.
The SQL one cannot be expressed in azurerm 4.x at all - there is no
`use_free_limit` argument - which is why the SQL server and database are
adopted through `imports.tf` rather than created here.

So the split is not currently saving money. It exists so that turning the
semantic ranker on - which needs `search_sku = "basic"`, and so an hourly
charge - stays a one-line change plus a destroy, instead of targeted surgery
on a state that also holds the database and the model deployments. On `free`,
apply this layer once and leave it up.

So the split is not persistent-versus-disposable in general - it is Search
versus everything else. Tearing down Cosmos or the model deployments would
save nothing and cost you the data.

Search and the Azure OpenAI account are unrelated resource types with no ARM
dependency between them, and the app reaches Search directly through
`azure-search-documents` in `rags/retriever.py` rather than through a Foundry
connection. So destroying Search leaves nothing dangling.

## First time

Terraform is not in the repo; install it with `winget install
HashiCorp.Terraform`, then `az login`.

```powershell
cd terraform/persistent; cp terraform.tfvars.example terraform.tfvars
```

Fill it in - the file lists the `az` commands for each value - then:

```powershell
terraform -chdir=terraform/persistent init
```

```powershell
terraform -chdir=terraform/persistent apply
```

Do the same for `ephemeral/`, using **the same `name_suffix`**. Then write
`api/.env` from the two fragments:

```powershell
terraform -chdir=terraform/persistent output -raw env_file_fragment
```

```powershell
terraform -chdir=terraform/ephemeral output -raw env_file_fragment
```

Those cover everything except Entra ID, the MCP token and the USDA key; see
`api/.env.example` for the rest. Then create the schema and the index:

```powershell
cd api; uv run alembic upgrade head
```

```powershell
cd api; uv run python -m rags.index_schema
```

Azure SQL needs one manual step that Terraform cannot do, because it is a
database-level grant rather than an ARM role. Connect to the database as the
Entra admin and run the `CREATE USER ... FROM EXTERNAL PROVIDER` block in
`docs/azure-resources.md`.

## The cycle

```powershell
terraform -chdir=terraform/ephemeral apply
```

```powershell
terraform -chdir=terraform/ephemeral destroy
```

`api/.env` does not change between cycles: the service name is derived from
`name_suffix`, so the endpoint is identical every time. What you do lose is
the index and its documents, which come back with:

```powershell
cd api; uv run python -m rags.index_schema
```

```powershell
cd api; uv run python -m evals.run_retrieval_eval --ingest
```

## Design notes

**`name_suffix` is a variable, not a `random_string`.** Storage, Cosmos,
Search and Cognitive Services names are globally unique, so they need a
suffix. Generating it would defeat the whole arrangement: the ephemeral
layer's state is discarded on every teardown, so a generated suffix would
come back different, the search service would get a new name, and
`SEARCH_ENDPOINT` would have to be re-copied every cycle.

**Keyless throughout.** Cosmos, Azure OpenAI and Search all have key auth
disabled, and the app authenticates with `DefaultAzureCredential`. The data-
plane role assignments are therefore load-bearing: without them `az login`
gets you a token every service rejects. Owner on the subscription grants none
of them.

The one exception is the storage account, which keeps control-plane key
access enabled - Terraform creates the container and the queue through the
data plane, and on a first apply the role assignment that would authorise
that does not exist yet. The application still uses RBAC;
`BLOB_CONNECTION_STRING` stays blank.

**Search needs two roles.** `Search Index Data Contributor` writes documents
but cannot create an index, so with it alone `rags.index_schema` fails with
403 while ingestion looks like it ought to work. `Search Service Contributor`
covers index management. Both are in `ephemeral/`, scoped to the service, so
they are destroyed and recreated with it.

**Entra ID app registrations are deliberately absent.** Recreating them
changes the client ids, which means editing the SPA's MSAL config every time.
They are stable, they cost nothing, and they are better managed by hand.

**`purge_soft_delete_on_destroy` on Cognitive Services.** Those accounts are
soft-deleted on destroy and the name stays reserved, so a later apply under
the same name fails until the deleted account is purged. The persistent layer
is not meant to be destroyed often, but when it is, this is the difference
between a clean re-apply and a manual `az cognitiveservices account purge`.

**The lock files are committed**, so an apply six months from now resolves
the same provider version. They currently carry only the `windows_amd64`
hash. When CI arrives, add the Linux one before the first pipeline run, or
`terraform init` there will fail verification:

```powershell
terraform -chdir=terraform/persistent providers lock -platform=linux_amd64 -platform=windows_amd64
```

**Local state.** The persistent layer creates a `tfstate` container for when
you want a remote backend; `persistent/versions.tf` has the block to
uncomment. The ephemeral layer stays local on purpose - its state is
short-lived by design and nothing else reads it.

## Not here yet

Container Apps for the API, the three MCP servers and the ingestion worker,
Static Web Apps for the UI, and the GitHub Actions workflow with OIDC
federation. Those belong in `ephemeral/` when they arrive, since Container
Apps scales to zero but the environment does not.
