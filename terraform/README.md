# Infrastructure

Two root configurations, each named for what is in it.

```
platform/   the stores, the model, observability, identity - applied once, left alone
search/     Azure AI Search, and nothing else
```

A layer here is one Terraform state file, and a state file is the unit you can
apply and destroy on its own. That is the whole reason to have more than one:
destroying part of a shared state means `terraform destroy -target`, which
HashiCorp's own documentation treats as an escape hatch for exceptional
circumstances - and in this project one wrong `-target` takes out a SQL
database that cannot be recreated on the free offer (see below).

The folders used to be called `persistent/` and `ephemeral/`. Those names
described how often each was applied rather than what it held, so neither one
told you where to find the Cosmos account. Both names are now the contents,
and the lifecycle each one has is explained here instead.

Nothing is shared through modules. Every resource here appears exactly once,
and a module per resource would be indirection without reuse.

## Why `search/` is its own layer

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

So the split is not durable-versus-disposable in general - it is Search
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
cd terraform/platform; cp terraform.tfvars.example terraform.tfvars
```

Fill it in - the file lists the `az` commands for each value - then:

```powershell
terraform -chdir=terraform/platform init
```

```powershell
terraform -chdir=terraform/platform apply
```

Do the same for `search/`, using **the same `name_suffix`**. Then write
`api/.env` from the two fragments:

```powershell
terraform -chdir=terraform/platform output -raw env_file_fragment
```

```powershell
terraform -chdir=terraform/search output -raw env_file_fragment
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
terraform -chdir=terraform/search apply
```

```powershell
terraform -chdir=terraform/search destroy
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
suffix. Generating it would defeat the whole arrangement: the search layer's
state is discarded on every teardown, so a generated suffix would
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
covers index management. Both are in `search/`, scoped to the service, so
they are destroyed and recreated with it.

**Entra ID app registrations are deliberately absent.** Recreating them
changes the client ids, which means editing the SPA's MSAL config every time.
They are stable, they cost nothing, and they are better managed by hand.

**`purge_soft_delete_on_destroy` on Cognitive Services.** Those accounts are
soft-deleted on destroy and the name stays reserved, so a later apply under
the same name fails until the deleted account is purged. The platform layer
is not meant to be destroyed often, but when it is, this is the difference
between a clean re-apply and a manual `az cognitiveservices account purge`.

**The lock files are committed**, so an apply six months from now resolves
the same provider version. They currently carry only the `windows_amd64`
hash. When CI arrives, add the Linux one before the first pipeline run, or
`terraform init` there will fail verification:

```powershell
terraform -chdir=terraform/platform providers lock -platform=linux_amd64 -platform=windows_amd64
```

**Local state.** The platform layer creates a `tfstate` container for when
you want a remote backend; `platform/versions.tf` has the block to uncomment.
The search layer stays local on purpose - its state is short-lived by design,
and only `search/main.tf` reads the platform layer's state, through
`terraform_remote_state` with a relative path.

Because that state is local and gitignored, **renaming a layer folder does not
move the state with it.** Whoever holds `terraform.tfstate` and
`terraform.tfvars` has to move them into the new folder by hand. Terraform in
an empty folder will cheerfully plan to create everything from scratch,
including the three adopted resources it must never recreate.

## `app/` - the deployment

Azure Container Registry, a consumption-only Container Apps environment, five
Container Apps and a Static Web App. This is the layer that exists to be stood
up for a demo and destroyed afterwards, which is why it has a state of its own.

```bash
# first bring-up: the registry has to exist before an app can name an image
terraform -chdir=terraform/app apply -target=azurerm_container_registry.main
az acr login --name cr<project><env><suffix>
docker build -t cr<...>.azurecr.io/mealplanner:latest api/
docker push cr<...>.azurecr.io/mealplanner:latest
terraform -chdir=terraform/app apply

# afterwards
terraform -chdir=terraform/app destroy
```

**One image, five apps.** The API, the worker and the three MCP servers are
the same image with different commands, so there is one build, one push and
one 10 GB registry rather than five of each.

**The tool servers are on internal ingress only.** The MCP internal token is a
shared secret rather than a per-user credential, so a tool server reachable
from the internet would let anyone who learned it read any user's pantry. They
get `*.internal.<env domain>` names that resolve only inside the environment.

**The identity is the platform layer's.** Its data-plane role assignments live
there too, for both reasons the next section gives. `AcrPull` is the one
exception and lives here, because the registry does.

**Costs:** ACR Basic at $0.1666/day is the only standing charge. A
consumption-only environment has no environment fee - that $0.10/hour meter is
for Dedicated workload profiles, which is why this layer declares no
`workload_profile` block at all - and compute is billed only while a replica is
awake. The API scales to zero; the worker does not, for the reason its comment
gives. Static Web Apps Free is free.

### Why the identity is not in here

A system-assigned identity would be destroyed along with the apps, so every
bring-up would re-create five sets of role assignments - and on this
subscription `az role assignment create` fails outright with
`MissingSubscription` whatever the arguments (see `docs/azure-resources.md`),
so doing it by hand is not a fallback. The user-assigned identity therefore
lives in `platform/` beside its role assignments, exactly as
`azurerm_user_assigned_identity.sql` always has, and this layer only consumes
its id.

## Not here yet

The GitHub Actions deploy workflow with OIDC federation. It wants a federated
credential on an app registration and a role assignment for it, neither of
which exists yet, and the deploy job then has the state question to answer:
this layer's state is local, so a workflow cannot `terraform apply` it. Either
the app layer moves to the `azurerm` backend - the `tfstate` container is
already there for it - or the workflow builds, pushes and runs
`az containerapp update`, and Terraform reconciles the tag on the next apply.
The first is cleaner; the second needs nothing to exist first.
