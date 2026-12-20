/**
 * Search layer: Azure AI Search, and nothing else.
 *
 * Search is the only resource in this project that CAN carry a fixed hourly
 * charge. On the free SKU it does not, so on `search_sku = "free"` this
 * layer costs nothing and should simply be applied once and left up - the
 * apply/destroy cycle below is noise at that tier.
 *
 * The split still earns its keep, because the free SKU is capped at three
 * indexes and 50 MB and has no semantic ranker. Raising search_sku to
 * "basic" to turn the reranker on starts an hourly charge, and at that point
 * this is the cycle:
 *
 *   terraform -chdir=terraform/search apply     # before a test session
 *   terraform -chdir=terraform/search destroy   # after
 *
 * Keeping Search in its own layer and state is what makes that a one-line
 * SKU change rather than targeted surgery on a state that also holds the
 * SQL database and the Azure OpenAI account.
 *
 * Destroying this takes the index and its documents with it. That is fine:
 * rebuilding is two commands and a few minutes, and both are already
 * automated.
 *
 *   uv run python -m rags.index_schema
 *   uv run python -m evals.run_retrieval_eval --ingest
 *
 * There is no dependency from the Azure OpenAI account to this service - they
 * are unrelated resource types - so the model deployments are untouched by a
 * destroy here. The app reaches Search directly through the SDK in
 * rags/retriever.py, not through a Foundry connection, so nothing in the
 * platform layer is left pointing at a service that no longer exists.
 */

data "terraform_remote_state" "platform" {
  backend = "azurerm"

  config = {
    resource_group_name  = var.state_resource_group_name
    storage_account_name = var.state_storage_account_name
    container_name       = "tfstate"
    key                  = "platform.tfstate"
    use_azuread_auth     = true
  }
}

locals {
  platform = data.terraform_remote_state.platform.outputs

  # Built the same way as the platform layer's names, from the same
  # name_suffix, so the endpoint is reproducible across teardowns.
  name = "srch-${local.platform.naming.project}-${local.platform.naming.environment}-${var.name_suffix}"

  tags = merge({
    project     = local.platform.naming.project
    environment = local.platform.naming.environment
    managed_by  = "terraform"
    layer       = "search"
  }, var.tags)
}

resource "azurerm_search_service" "main" {
  name                = local.name
  resource_group_name = local.platform.resource_group_name
  location            = local.platform.location
  sku                 = var.search_sku

  # The free tier rejects both counts, so they are only set on a paid tier.
  replica_count   = var.search_sku == "free" ? null : 1
  partition_count = var.search_sku == "free" ? null : 1

  # Also rejected on the free tier; null leaves the semantic ranker off.
  semantic_search_sku = var.search_sku == "free" ? null : var.semantic_search_sku

  local_authentication_enabled = var.local_authentication_enabled

  tags = local.tags
}

# --- Data-plane access ------------------------------------------------------
#
# Two roles, and both are needed. This catches people out: Index Data
# Contributor lets you write documents but NOT create or update an index, so
# with it alone `python -m rags.index_schema` fails with 403 while ingestion
# looks like it should work. Service Contributor covers index management.
#
# Both are scoped to the search service, so they are deleted along with it and
# recreated by the next apply. The principal comes from the platform layer.

resource "azurerm_role_assignment" "index_data_contributor" {
  scope                = azurerm_search_service.main.id
  role_definition_name = "Search Index Data Contributor"
  principal_id         = local.platform.developer_principal_id
}

resource "azurerm_role_assignment" "service_contributor" {
  scope                = azurerm_search_service.main.id
  role_definition_name = "Search Service Contributor"
  principal_id         = local.platform.developer_principal_id
}

# The deployed apps query and write documents as the user-assigned identity.
#
# This role and no more. `Search Service Contributor` would additionally let
# the holder create and delete indexes, and nothing running as this identity
# needs that: the API only queries, the worker only writes documents, and
# `rags/index_schema.py` is a `python -m` CLI run by a person, whose
# `developer_principal_id` already holds both roles above. Granting it so that
# an operator could rebuild the index from inside the deployed image would put
# destructive rights over the index on every internet-facing API replica - and
# the index filter is what scopes a query to one user and enforces the allergen
# taxonomy, so it is the last thing to hand to a compromised container.
#
# `try` rather than a bare reference: this output does not exist in a platform
# state written before it was added, and reading a missing key off
# `terraform_remote_state.outputs` is a hard error rather than null, which
# would fail this layer's plan outright instead of skipping the assignment.
resource "azurerm_role_assignment" "app_index_data_contributor" {
  count = try(local.platform.managed_identity_principal_id, null) != null ? 1 : 0

  scope                = azurerm_search_service.main.id
  role_definition_name = "Search Index Data Contributor"
  principal_id         = local.platform.managed_identity_principal_id
}
