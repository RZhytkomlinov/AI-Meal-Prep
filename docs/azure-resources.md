# Azure resources

> Everything below is provisioned by `terraform/` - see
> [terraform/README.md](../terraform/README.md). This file stays the
> explanation of *why* each resource and role is needed; the Terraform is the
> definition of *what* exists. The one thing Terraform cannot do is the SQL
> `CREATE USER ... FROM EXTERNAL PROVIDER` grant below, which is a
> database-level operation rather than an ARM role.

Inventory and the access each one needs. **No secrets in this file** - values
live in `.env` (local) or Key Vault / Container Apps secrets (deployed).

## Resources

| Service | Purpose | Auth |
|---|---|---|
| Entra ID app registrations (SPA + API) | Sign-in; the SPA gets a token for the API's scope | n/a |
| Azure SQL Database | Users, allergies, preferences, favourites | Managed Identity (`USE_DB_AUTH_MI=true`) |
| Cosmos DB (NoSQL) | Plan state, pantry, grocery lists, memory, LangGraph checkpoints | RBAC data plane, else key |
| Azure AI Search | Recipe retrieval (hybrid + semantic) | RBAC, else admin key |
| Blob Storage | Uploaded recipe files (source of truth) | RBAC on `BLOB_ACCOUNT_URL` |
| Storage Queue | The ingestion queue a worker drains; a separate data plane from Blob, with its own role | RBAC |
| Azure OpenAI | `gpt-4o` and `text-embedding-3-small` | Managed Identity |
| Document Intelligence (F0) | `prebuilt-read` OCR for photos and scanned PDFs | Managed Identity, and it needs the custom subdomain |
| Content Safety (F0) | Moderation on what a user types, Prompt Shields on what they upload | Managed Identity, custom subdomain again |
| Log Analytics + Application Insights | Traces, logs and metrics | connection string to address it, Entra to write |
| Container Registry, Container Apps, Static Web App | The deployment itself, in `terraform/app/` | AcrPull for the apps' identity |

The account holding the models is a **classic `kind: OpenAI` Cognitive
Services account**, adopted rather than created. It is not an Azure AI Foundry
project, which is what this table used to say: the four Foundry resources in
the group are unmanaged leftovers from browsing the model catalogue in the
portal, and `CLAUDE.md` lists them as safe to delete.

## Data-plane roles for the app's Managed Identity

Control-plane roles such as Owner or Contributor do **not** grant data access
on these services - each needs its own data-plane role.

| Service | Role |
|---|---|
| Azure AI Search | Search Index Data Contributor, and **only** that |
| Blob Storage | Storage Blob Data Contributor |
| Storage Queue | Storage Queue Data Contributor - its own assignment; a working blob says nothing about the queue |
| Cosmos DB | Cosmos DB Built-in Data Contributor - Terraform assigns it, as `azurerm_cosmosdb_sql_role_assignment`; by hand it is `az cosmosdb sql role assignment create`, never the portal IAM blade |
| Azure OpenAI | Cognitive Services OpenAI User |
| Document Intelligence, Content Safety | Cognitive Services User, on each account |
| Application Insights | Monitoring Metrics Publisher |

Two of those are narrower than they look, deliberately. The app identity gets
`Search Index Data Contributor` but **not** `Search Service Contributor`:
writing documents is the worker's job, creating an index is not, and index
management is the last right to hand an internet-facing container - the index
filter is what scopes a query to one user. A *person* running
`python -m rags.index_schema` needs both, which is why
`developer_principal_id` has them. And nothing here grants DDL; see below.

Azure SQL is different: the identity needs a database user, not an RBAC role.

```sql
CREATE USER [<managed-identity-name>] FROM EXTERNAL PROVIDER;
ALTER ROLE db_datareader ADD MEMBER [<managed-identity-name>];
ALTER ROLE db_datawriter ADD MEMBER [<managed-identity-name>];
```

**Not `db_ddladmin`**, which this file used to tell you to add on the grounds
that "migrations also need DDL". Nothing runs alembic or any other DDL at
startup: migrations are the admin's job, run from a developer's machine as the
server's Entra admin and *before* the image that needs them. So the deployed
identity has no business altering the schema, and granting it that right is
the same mistake as handing the container index management on Azure AI Search.
The grant covers both the API and the worker, which share one identity.

Until this grant exists the app gets a perfectly valid Entra token and is
refused with `('28000', "Login failed for user '<token-identified
principal>'")` - and it looks healthy while it happens, because `/health/live`
answers 200 and nothing crash-loops. Only `/health/ready` fails, on `sql`
alone, after which Container Apps drops the replica out of the load balancer
and every external request hangs.

## Cosmos containers

Partitioned by `/user_id`, so one agent run reads a single partition.
The exception is `checkpoints`, partitioned by `/partition_key` because
LangGraph's `CosmosDBSaver` requires it.

| Container | Documents |
|---|---|
| `week_plans` | `id="current"` per user |
| `pantry` | `id="current"` per user |
| `grocery_lists` | `id="current"` per user |
| `memory` | one per learned fact |
| `checkpoints` | LangGraph state, keyed `<thread_id>::<checkpoint_id>` |

`agent/persistence.py` also refers to an `agent_memory` container partitioned
on `/prefix`, which **Terraform does not create** and nothing calls yet. A
missing container is not by itself what decides whether the store is durable:
`AsyncCosmosDBStore.setup()` calls `create_database_if_not_exists` and then
`create_container_if_not_exists` on `/prefix`, so where the credential may
create a container it makes `agent_memory` rather than falling back. **The
condition is the credential, not the container.** With key auth - the local
emulator - it is created and the store is real. Deployed keyless it is not:
creating a container is a control-plane operation and
`Cosmos DB Built-in Data Contributor` is a data-plane role, so `setup()` is
refused, `_create_store` catches it and returns an `InMemoryStore`.

**The line that says which you got is `Agent graph compiled with ...`**, from
`external_services.py`, because `Persistence.describe()` prints both class
names: `CosmosDBSaver/AsyncCosmosDBStore` when both are real,
`CosmosDBSaver/InMemoryStore` when only the store fell back. It is an ordinary
INFO line on every startup, and it is the whole answer. Two nearby lines are
not. `Graph persistence: Cosmos DB (database ...)` names the database and is
logged with `durable=True` even when the store has already fallen back - and
when the *checkpointer* is the half that failed, `create_persistence` returns
before reaching it, so it is not logged at all. And the store's own
`Could not open the Cosmos store; using in-memory` is a real signal but only an
exception trace, which is a worse thing to go looking for than a line that is
always there.

## Model deployments

Chat and embeddings must be **separate** deployments. The embedding
dimensions must match `vector_search_dimensions` on the search index:
`text-embedding-3-small` is 1536, matching `LLM_EMBEDDING_DIMENSIONS`.

## Local substitutes

| Azure | Local |
|---|---|
| Azure SQL | `mcr.microsoft.com/mssql/server:2022-latest` |
| Blob Storage | Azurite |
| Cosmos DB | Cosmos emulator (compose profile `cosmos`) |
| Entra ID | no substitute - use a real dev tenant |
