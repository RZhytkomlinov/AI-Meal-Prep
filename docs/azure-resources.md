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
| Azure AI Foundry project | Model deployments, tracing, evals | Managed Identity |
| Application Insights | Traces and logs | connection string |

## Data-plane roles for the app's Managed Identity

Control-plane roles such as Owner or Contributor do **not** grant data access
on these services - each needs its own data-plane role.

| Service | Role |
|---|---|
| Azure AI Search | Search Index Data Contributor (write), Search Index Data Reader (query) |
| Blob Storage | Storage Blob Data Contributor |
| Cosmos DB | Cosmos DB Built-in Data Contributor (assigned with `az cosmosdb sql role assignment create`, not the portal IAM blade) |
| Azure OpenAI / Foundry | Cognitive Services OpenAI User |
| Application Insights | Monitoring Metrics Publisher |

Azure SQL is different: the identity needs a database user, not an RBAC role.

```sql
CREATE USER [<managed-identity-name>] FROM EXTERNAL PROVIDER;
ALTER ROLE db_datareader ADD MEMBER [<managed-identity-name>];
ALTER ROLE db_datawriter ADD MEMBER [<managed-identity-name>];
-- migrations also need DDL:
ALTER ROLE db_ddladmin ADD MEMBER [<managed-identity-name>];
```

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
