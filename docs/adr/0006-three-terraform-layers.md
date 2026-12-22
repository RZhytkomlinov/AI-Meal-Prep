# ADR 0006: Three Terraform layers, each named for its contents

**Status:** accepted · **Date:** 2026-12-20

## Context

The resources here differ in one way that matters more than any other: what it
costs to destroy them. Azure AI Search is the only one that can bill by the
hour. The SQL database and the Cosmos account sit on per-subscription free
offers that are settable **only at creation**, so recreating either means
paying for it forever. The deployment itself is meant to be stood up for a demo
and torn down.

A single state file makes "destroy the expensive thing" a `-target` away from
"destroy the database".

## Decision

Three layers, three state files, one blob container:

- `platform/` - Blob, Cosmos, Azure SQL, the Azure OpenAI account and its
  deployments, Document Intelligence, Content Safety, Log Analytics, App
  Insights, and every data-plane role assignment.
- `search/` - Azure AI Search alone, because it is the only resource that can
  bill by the hour.
- `app/` - the registry, the Container Apps environment, the five apps and the
  Static Web App.

A layer is a state file, and a state file is the unit that can be destroyed
without going near anything else. A shared container is not a shared state
file.

Three resources are *adopted* rather than created, through `imports.tf`: the
resource group, the SQL server and database, and the Azure OpenAI account with
its deployments. Cognitive Services soft-deletes on destroy, and recreating the
OpenAI account re-rolls an abuse guardrail that has already refused a model on
this subscription.

## Consequences

- `name_suffix` is a variable, never a `random_string`. The search layer's
  state is discarded on teardown, so a generated suffix would come back
  different and change `SEARCH_ENDPOINT`.
- The two cross-layer reads (`search` and `app` reading `platform`) use
  `terraform_remote_state`, so the storage account name is written in two
  places - a data source can interpolate where a backend block cannot.
- **Never destroy `platform/`:** it holds the account that holds its own state.
- A new platform output must be read with `try(..., "")`, because a missing
  output is a hard error rather than a null, and adding one otherwise makes the
  app layer un-plannable until somebody applies the platform layer by hand.
- The layer that gets edited and the layer that gets applied are not the same
  one. `search/` is stood up and torn down, so it is also the one nobody thinks
  to re-apply after editing - which is how the app identity went without its
  search data-plane role for a day while `/health/ready` reported `ok`.

## Alternatives

- **One state file with `-target`.** Works until the day somebody mistypes it.
- **Terraform workspaces.** They separate environments, not lifecycles; all
  three of these are one environment.
